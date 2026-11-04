"""Support for the live-report page: spending caps, running one report in an isolated subprocess, and emailing it.

The page's process may be the read-only demo (DEMO_MODE=true), so nothing here touches `storage`. A report runs as
`python -m jobs.live_report` with DEMO_MODE blank and DATA_DIR set to a fresh scratch folder, and the result comes
back as a JSON file. Caps live in this process only (they reset on restart), which is acceptable for a demo; the
real ceiling is a spending limit at the API providers.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import brief_email
import config

ROOT = Path(__file__).resolve().parent
NEEDED_KEYS = ("ANTHROPIC_API_KEY", "SERPER_API_KEY", "APIFY_TOKEN", "EIA_API_KEY")  # no Voyage: no vector store here
SECRET_ENV = NEEDED_KEYS + ("LIVE_REPORT_PASSWORD", "SMTP_PASSWORD", "DASHBOARD_PASSWORD", "REFRESH_PASSWORD",
                            "ANTHROPIC_WORKSPACE_ID", "SLACK_WEBHOOK_URL")


class DailyCap:
    """At most `max_per_day` claims per UTC day and `cooldown_s` seconds apart; thread-safe, shared by all sessions."""

    def __init__(self, max_per_day, cooldown_s=0, clock=time.monotonic, today=lambda: datetime.now(timezone.utc).date()):
        """Create a cap with injectable clocks (tests pass fake ones)."""
        self.max_per_day, self.cooldown_s, self.clock, self.today = max_per_day, cooldown_s, clock, today
        self.lock = threading.Lock()
        self.day, self.count, self.last = None, 0, None

    def claim(self):
        """Try to use one slot. Returns (True, "") or (False, reason)."""
        with self.lock:
            day, now = self.today(), self.clock()
            if day != self.day:
                self.day, self.count = day, 0
            if self.count >= self.max_per_day:
                return False, f"The daily limit of {self.max_per_day} has been reached. Try again tomorrow."
            if self.last is not None and now - self.last < self.cooldown_s:
                return False, f"Please wait {int((self.cooldown_s - (now - self.last)) // 60) + 1} more minute(s)."
            self.count, self.last = self.count + 1, now
            return True, ""


_RUN_CAP = DailyCap(config.LIVE_MAX_PER_DAY, config.LIVE_COOLDOWN_MIN * 60)
_EMAIL_CAP = DailyCap(config.LIVE_EMAIL_MAX_PER_DAY, 0)


def reset_caps():
    """Fresh caps (used by tests)."""
    global _RUN_CAP, _EMAIL_CAP
    _RUN_CAP = DailyCap(config.LIVE_MAX_PER_DAY, config.LIVE_COOLDOWN_MIN * 60)
    _EMAIL_CAP = DailyCap(config.LIVE_EMAIL_MAX_PER_DAY, 0)


def enabled():
    """The page is available only when LIVE_REPORT_PASSWORD is set."""
    return bool(config.get("LIVE_REPORT_PASSWORD"))


HIDE_NAV_CSS = ("<style>[data-testid=\"stSidebarNavLink\"][href$=\"Live_report\"],"
                "[data-testid=\"stSidebarNavLinkContainer\"]:has([href$=\"Live_report\"]){display:none}</style>")


def hide_nav_link_if_disabled():
    """Call on every page: while LIVE_REPORT_PASSWORD is unset, hide the Live report entry in the sidebar menu.
    Cosmetic only (CSS): the page itself still refuses to do anything when disabled."""
    if not enabled():
        import streamlit as st

        st.markdown(HIDE_NAV_CSS, unsafe_allow_html=True)


def missing_keys():
    """Names of the API settings a report needs that are empty."""
    return [k for k in NEEDED_KEYS if not config.get(k)]


def email_available():
    """Email is offered only when EMAIL_ENABLED is true and SMTP_HOST and EMAIL_FROM are set."""
    return bool(config.email_enabled() and config.get("SMTP_HOST") and brief_email.sender_address())


def _scrub(text):
    """Remove any secret value from text that is about to be shown."""
    for name in SECRET_ENV:
        value = config.get(name)
        if value and len(value) >= 4:
            text = text.replace(value, "***")
    return text


def _fail(error):
    """The result dict for a report that did not produce a brief."""
    return {"ok": False, "status": None, "brief": None, "error": error}


def run_report(timeout=None):
    """Claim a slot, then run one report in a subprocess. Returns
    {"ok": bool, "status": str|None, "brief": dict|None, "error": str}. A refused claim spends nothing."""
    ok, reason = _RUN_CAP.claim()
    if not ok:
        return _fail(reason)
    missing = missing_keys()
    if missing:
        return _fail("Missing settings: " + ", ".join(missing))
    timeout = timeout or config.LIVE_TIMEOUT_S
    with tempfile.TemporaryDirectory(prefix="oilgas_live_") as scratch:
        out = Path(scratch) / "result.json"
        env = dict(os.environ, DEMO_MODE="", DATA_DIR=scratch, DATABASE_URL="", PYTHONPATH=str(ROOT))
        try:
            proc = subprocess.run([sys.executable, "-m", "jobs.live_report", "--out", str(out)], cwd=ROOT, env=env,
                                  capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return _fail(f"The report took longer than {timeout} s and was stopped.")
        if proc.returncode != 0 or not out.exists():
            tail = _scrub((proc.stderr or proc.stdout or "").strip()[-600:])
            return _fail(f"The report run failed. {tail}")
        result = json.loads(out.read_text(encoding="utf-8"))
    if not result.get("brief"):
        return _fail("No verified articles were found, so there is nothing to brief.")
    return {"ok": True, "status": result["status"], "brief": result["brief"], "error": ""}


def check_recipient(raw):
    """(address, "") for one acceptable recipient, else (None, reason). Optional LIVE_EMAIL_ALLOWED_DOMAINS restricts
    the domain (comma-separated); more than one address is refused."""
    raw = str(raw or "").strip()
    if re.search(r"\s", raw):  # spaces or line breaks have no place in one address (and would hide a second header)
        return None, "Enter exactly one valid email address."
    found = brief_email.parse_addresses(raw)
    if len(found) != 1 or len([p for p in str(raw).replace(";", ",").split(",") if p.strip()]) != 1:
        return None, "Enter exactly one valid email address."
    allowed = [d.strip().lower().lstrip("@") for d in config.get("LIVE_EMAIL_ALLOWED_DOMAINS").split(",") if d.strip()]
    if allowed and found[0].rsplit("@", 1)[1].lower() not in allowed:
        return None, "That address's domain is not on the allowed list."
    return found[0], ""


def send_report(brief, status, raw_address):
    """Email a PUBLISHED brief to one typed address. Returns (True, message) or (False, reason)."""
    if status != "published":
        return False, "Only a published brief can be emailed; this one was held for review."
    if not email_available():
        return False, "Email is not configured on this deployment."
    to, reason = check_recipient(raw_address)
    if not to:
        return False, reason
    ok, reason = _EMAIL_CAP.claim()
    if not ok:
        return False, reason
    try:
        brief_email.smtp_send(brief_email.build_brief_message(brief, [to]), [to])
    except brief_email.EmailError as exc:
        return False, f"Could not send: {exc}"
    return True, f"Sent to {to}."

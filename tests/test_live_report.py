"""The live-report page: password gate, spending caps, the subprocess runner, and the email form's limits."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

import auth
import brief_email
import config
import live_mode

ROOT = Path(__file__).resolve().parent.parent
PAGE = str(ROOT / "pages" / "2_Live_report.py")
SECRET = "live-pass-123"
BRIEF = {"date": "2026-11-05", "created_at": "2026-11-05T05:00:00+00:00", "status": "published", "groundedness": 0.95,
         "text": "## Headline view\n\nCrude rose [1].", "key_points_json": None,
         "sources_json": json.dumps([{"n": 1, "title": "Crude rises", "source": "reuters.com", "url": "https://x.test/a"}])}


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    """Fresh limiters and caps for every test, and no real delay after a wrong guess."""
    auth.reset_limiter()
    live_mode.reset_caps()
    monkeypatch.setattr(auth, "_sleep", lambda s: None)
    yield
    auth.reset_limiter()
    live_mode.reset_caps()


def keys(monkeypatch):
    """Set the API settings a report needs."""
    for name in live_mode.NEEDED_KEYS:
        monkeypatch.setenv(name, "k-" + name.lower())


def unlock(at):
    """Enter the live password."""
    at.text_input[0].input(SECRET)
    [b for b in at.button if b.label == "Unlock"][0].click()
    return at.run()


def generate(at):
    """Press the generate button and re-run."""
    [b for b in at.button if b.label == "Generate live report"][0].click()
    return at.run()


def test_page_is_disabled_without_a_password():
    """No LIVE_REPORT_PASSWORD: the page says so and offers nothing."""
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception and any("not enabled" in i.value for i in at.info) and not at.button


def test_page_needs_the_password_then_the_keys(monkeypatch):
    """A wrong password reveals nothing, the right one reaches the key check, and with keys it shows the button."""
    monkeypatch.setenv("LIVE_REPORT_PASSWORD", SECRET)
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not [b for b in at.button if b.label == "Generate live report"]
    at.text_input[0].input("wrong")
    [b for b in at.button if b.label == "Unlock"][0].click()
    at = at.run()
    assert any("Wrong password" in e.value for e in at.error)
    at = unlock(at)
    assert any("missing API settings" in e.value for e in at.error)
    keys(monkeypatch)
    at = unlock(AppTest.from_file(PAGE, default_timeout=60).run())
    assert [b for b in at.button if b.label == "Generate live report"]


def test_generate_shows_a_published_brief_and_a_failure_message(monkeypatch):
    """The button runs live_mode.run_report and shows the brief, or the error."""
    monkeypatch.setenv("LIVE_REPORT_PASSWORD", SECRET)
    keys(monkeypatch)
    monkeypatch.setattr(live_mode, "run_report", lambda: {"ok": True, "status": "published", "brief": BRIEF, "error": ""})
    at = generate(unlock(AppTest.from_file(PAGE, default_timeout=60).run()))
    assert any("Crude rose" in m.value for m in at.markdown) and any("Published" in s.value for s in at.success)
    monkeypatch.setattr(live_mode, "run_report", lambda: {"ok": False, "status": None, "brief": None, "error": "boom"})
    at = generate(at)
    assert any("boom" in e.value for e in at.error)


def test_daily_cap_and_cooldown():
    """Claims stop at the daily maximum and during the cooldown, and a new day resets the count."""
    now = {"t": 0.0, "day": 1}
    cap = live_mode.DailyCap(2, 60, clock=lambda: now["t"], today=lambda: now["day"])
    assert cap.claim() == (True, "")
    assert cap.claim()[0] is False                        # cooldown
    now["t"] = 61
    assert cap.claim()[0] is True
    now["t"] = 200
    assert cap.claim()[0] is False                        # daily limit
    now["day"] = 2
    assert cap.claim()[0] is True


def run_with(monkeypatch, returncode=0, write=None, stderr=""):
    """Run run_report with a fake subprocess that optionally writes the result file."""
    keys(monkeypatch)
    seen = {}

    def fake_run(cmd, cwd, env, capture_output, text, timeout):
        """Stand-in for subprocess.run: records the environment and writes the result file."""
        seen.update(cmd=cmd, env=env)
        if write is not None:
            Path(cmd[-1]).write_text(json.dumps(write), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, returncode, "", stderr)

    monkeypatch.setattr(live_mode.subprocess, "run", fake_run)
    return live_mode.run_report(), seen


def test_run_report_isolates_the_subprocess_and_returns_the_brief(monkeypatch):
    """The child gets DEMO_MODE blank and its own scratch DATA_DIR, and the brief comes back from the JSON file."""
    monkeypatch.setenv("DEMO_MODE", "true")
    result, seen = run_with(monkeypatch, write={"status": "published", "brief": BRIEF})
    assert result["ok"] and result["status"] == "published" and result["brief"]["groundedness"] == 0.95
    assert seen["env"]["DEMO_MODE"] == "" and seen["env"]["DATABASE_URL"] == ""
    assert seen["env"]["DATA_DIR"] != str(config.DATA_DIR) and seen["cmd"][1:3] == ["-m", "jobs.live_report"]


def test_run_report_failures_never_leak_secrets(monkeypatch):
    """A failed child shows a scrubbed tail; no brief is reported plainly."""
    result, _ = run_with(monkeypatch, returncode=1, stderr="Traceback ... k-anthropic_api_key rejected")
    assert not result["ok"] and "k-anthropic_api_key" not in result["error"] and "***" in result["error"]
    live_mode.reset_caps()
    result, _ = run_with(monkeypatch, write={"status": None, "brief": None})
    assert not result["ok"] and "nothing to brief" in result["error"]


def test_run_report_refuses_without_keys_and_over_the_cap(monkeypatch):
    """Missing keys are named; the second press inside the cooldown is refused before anything runs."""
    for name in live_mode.NEEDED_KEYS:
        monkeypatch.setenv(name, "")
    assert "Missing settings" in live_mode.run_report()["error"]
    assert "wait" in live_mode.run_report()["error"]


def test_recipient_must_be_one_valid_address_on_the_allowed_domains(monkeypatch):
    """One address only, no header tricks, and an optional domain allow-list."""
    assert live_mode.check_recipient("a@b.com") == ("a@b.com", "")
    for bad in ("", "nope", "a@b.com,c@d.com", "a@b.com, c@d.com", "a@b.com\nBcc: x@y.com", "a@b.com;c@d.com"):
        assert live_mode.check_recipient(bad)[0] is None
    monkeypatch.setenv("LIVE_EMAIL_ALLOWED_DOMAINS", "corp.com, @partner.org")
    assert live_mode.check_recipient("x@corp.com")[0] == "x@corp.com"
    assert live_mode.check_recipient("x@other.com")[0] is None


def email_setup(monkeypatch):
    """Configure email and capture what would be sent."""
    monkeypatch.setenv("EMAIL_ENABLED", "true")
    monkeypatch.setenv("SMTP_HOST", "smtp.example.test")
    monkeypatch.setenv("EMAIL_FROM", "desk@example.test")
    sent = []
    monkeypatch.setattr(brief_email, "smtp_send", lambda msg, to: sent.append((msg, to)))
    return sent


def test_send_report_sends_only_published_briefs_to_the_typed_address(monkeypatch):
    """A published brief goes to exactly the typed address; a flagged one, a bad address and the cap are refused."""
    sent = email_setup(monkeypatch)
    ok, _ = live_mode.send_report(BRIEF, "published", "me@corp.com")
    assert ok and sent[0][1] == ["me@corp.com"] and "Crude rose" in sent[0][0].get_body(("plain",)).get_content()
    assert live_mode.send_report(BRIEF, "flagged_for_review", "me@corp.com")[0] is False
    assert live_mode.send_report(BRIEF, "published", "not-an-address")[0] is False
    assert len(sent) == 1
    for _ in range(config.LIVE_EMAIL_MAX_PER_DAY):
        live_mode.send_report(BRIEF, "published", "me@corp.com")
    assert "daily limit" in live_mode.send_report(BRIEF, "published", "me@corp.com")[1]


def test_email_is_unavailable_when_not_configured():
    """Without EMAIL_ENABLED and SMTP settings the page offers no email form and sending is refused."""
    assert not live_mode.email_available()
    assert "not configured" in live_mode.send_report(BRIEF, "published", "me@corp.com")[1]


def test_email_form_appears_after_a_report_and_sends(monkeypatch):
    """With email configured, the form shows under a published report and reports the send."""
    sent = email_setup(monkeypatch)
    monkeypatch.setenv("LIVE_REPORT_PASSWORD", SECRET)
    keys(monkeypatch)
    monkeypatch.setattr(live_mode, "run_report", lambda: {"ok": True, "status": "published", "brief": BRIEF, "error": ""})
    at = generate(unlock(AppTest.from_file(PAGE, default_timeout=60).run()))
    at.text_input[0].input("me@corp.com")
    [b for b in at.button if b.label == "Send"][0].click()
    at = at.run()
    assert not at.exception and sent and any("Sent to me@corp.com" in s.value for s in at.success)


def test_pipeline_imports_without_the_vector_store_packages():
    """chromadb and voyageai are imported lazily so the live deployment does not need them."""
    code = ("import sys; sys.modules['chromadb']=None; sys.modules['voyageai']=None; "
            "import rag_pipeline, jobs.run_evaluation, jobs.live_report; print('ok')")
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True,
                         env={**os.environ, "DEMO_MODE": "", "DATA_DIR": str(ROOT / "tests")})
    assert out.stdout.strip() == "ok", out.stderr[-400:]


def test_menu_entry_is_hidden_until_the_live_report_is_enabled(monkeypatch, db):
    """Every page hides the Live report link in the sidebar menu while LIVE_REPORT_PASSWORD is unset, and not after."""
    app = str(ROOT / "app.py")
    research = str(ROOT / "pages" / "1_Research.py")
    for page in (app, research, PAGE):
        at = AppTest.from_file(page, default_timeout=60).run()
        assert not at.exception and any("Live_report" in m.value and "display:none" in m.value for m in at.markdown)
    monkeypatch.setenv("LIVE_REPORT_PASSWORD", SECRET)
    for page in (app, research, PAGE):
        at = AppTest.from_file(page, default_timeout=60).run()
        assert not at.exception and not any("display:none" in m.value for m in at.markdown)


def test_disabled_page_shows_only_the_how_to_enable_message():
    """With no password the page shows a title and how to enable it, not the feature description."""
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert any("Set LIVE_REPORT_PASSWORD" in i.value for i in at.info)
    assert not any("Collects today's news" in c.value for c in at.caption)

# ruff: noqa: E501
"""Health rules for the finance refresh job: the same streak rule as jobs/source_health.py (alert after 2 consecutive bad runs, through alerts.send_alert) and a
stale-run check, kept in a NEW file so the original source_health.py stays untouched. Light module: standard library, storage, alerts and deal_finance.settings only
(no pandas). SYNTHETIC DATA ONLY."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import alerts
import storage

JOB = "finance_refresh"
STREAK = 2
BAD = ("failed", "degraded")


def streak(rows) -> int:
    """Consecutive bad statuses at the head of `rows` (newest first). Success ends the streak; 'skipped' and the daily 'stale' rows are neutral."""
    n = 0
    for r in rows:
        if r["status"] == "skipped" or str(r.get("detail", "")).startswith("stale"):
            continue
        if r["status"] in BAD:
            n += 1
        else:
            break
    return n


def after_run(status: str, detail: str, send=None, recent=None) -> bool:
    """Call after the run's job_runs row was written. Returns True when an alert was sent."""
    if status not in BAD:
        return False
    rows = (recent or storage.recent_job_runs)(JOB, 10)
    if streak(rows) >= STREAK:
        (send or alerts.send_alert)(f"finance refresh: {streak(rows)} bad runs in a row; last: {status}: {str(detail)[:300]}", source=JOB)
        return True
    return False


def latest_published(out_dir) -> dict | None:
    """{'run_id', 'desk_day', 'finished_at'} of the run the `latest` pointer names (read straight from the files), or None."""
    out = Path(out_dir)
    try:
        run_id = json.loads((out / "latest.json").read_text(encoding="utf-8"))["run_id"]
        m = json.loads((out / "runs" / run_id / "manifest.json").read_text(encoding="utf-8"))
        return {"run_id": run_id, "desk_day": m.get("desk_day"), "finished_at": m.get("finished_at")}
    except (OSError, ValueError, KeyError):
        return None


def check_stale(out_dir, stale_hours: int, now=None, recent=None, log=None) -> bool:
    """When the newest published run is older than `stale_hours` (or there is none), log one 'degraded' row with detail 'stale' per UTC day. True when logged."""
    now = now or datetime.now(timezone.utc)
    info = latest_published(out_dir)
    if info and info.get("finished_at"):
        try:
            age = now - datetime.fromisoformat(info["finished_at"])
            if age <= timedelta(hours=stale_hours):
                return False
        except ValueError:
            pass
    today = now.date().isoformat()
    for r in (recent or storage.recent_job_runs)(JOB, 10):
        if r["detail"].startswith("stale") and str(r["created_at"]).startswith(today):
            return False
    (log or storage.log_job)(JOB, "degraded", "stale: no published finance run in the last %d hours" % stale_hours)
    return True

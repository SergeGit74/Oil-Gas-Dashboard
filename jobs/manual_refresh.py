"""On-demand news update, started from the dashboard's password-protected "Update news now" control.

Collects and ingests new articles, then regenerates and re-evaluates today's brief (replacing today's row). It runs
inside one cost_run("manual_refresh"), and `storage.claim_daily_run` caps it at REFRESH_MAX_PER_DAY presses a day,
REFRESH_COOLDOWN_MIN apart, shared by every session. Nothing is emailed: the morning run owns the email."""
import logging

import config
import cost_tracker
import demo_mode
import storage
from jobs.check_eval_trend import check_eval_trend
from jobs.run_collection import run_collection
from jobs.run_evaluation import run_evaluation
from jobs.run_ingestion import run_ingestion

log = logging.getLogger("manual_refresh")


def _step(name, fn):
    """Run one step; a failure is logged and does not stop the rest. Returns (result, error text or None)."""
    try:
        return fn(), None
    except Exception as exc:
        log.exception("%s failed", name)
        storage.log_job(name, "failed", str(exc))
        return None, f"{name} failed: {exc}"


@demo_mode.block_in_demo("jobs.manual_refresh.manual_refresh")
def manual_refresh():
    """Run one update. Returns {"ran": bool, "errors": [str], "brief_status": str | None}; ran is False when the
    daily cap or the cooldown refused the claim (nothing was spent)."""
    day = storage.utcnow()[:10]
    if not storage.claim_daily_run("manual_refresh", day, config.REFRESH_MAX_PER_DAY, config.REFRESH_COOLDOWN_MIN):
        return {"ran": False, "errors": [], "brief_status": None}
    errors = []
    with cost_tracker.cost_run("manual_refresh"):
        for name, fn in (("run_collection", run_collection), ("run_ingestion", run_ingestion)):
            errors.extend(e for e in [_step(name, fn)[1]] if e)
        status, err = _step("run_evaluation", run_evaluation)
        if err:
            errors.append(err)
        else:
            errors.extend(e for e in [_step("check_eval_trend", check_eval_trend)[1]] if e)
    return {"ran": True, "errors": errors, "brief_status": status}

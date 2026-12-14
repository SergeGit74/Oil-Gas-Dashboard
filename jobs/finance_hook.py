# ruff: noqa: E501
"""The scheduler side of the finance refresh: ONE extra job that runs jobs/run_finance_refresh.py as a SUBPROCESS with a timeout.

Design rules (docs/FINANCE_SCHEDULER.md): the job is separate from collection_cycle, daily_brief_cycle and deployment_cycle, so a failed, hung or slow finance run can
never block news collection or the brief; it is gated by FINANCE_ENABLED (default off: nothing is registered and the scheduler is identical to before); the parent
never raises into the scheduler; heavy libraries are never imported here (only the child loads them). SYNTHETIC DATA ONLY; cost 0 (no paid call).

No cost_run: no paid call is made, and a run_costs row would show in the dashboard's run list and move latest_marker() (hiding it needs a storage.py edit).

Light module on purpose: standard library, config, storage, demo_mode, finance_config, jobs.finance_health."""
from __future__ import annotations

import logging
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import config
import demo_mode
import finance_config
import storage
from jobs import finance_health

log = logging.getLogger("finance_hook")
JOB = "finance_refresh"
TAIL = 800


class ChildResult:
    def __init__(self, returncode=None, timed_out=False, output="", seconds=0.0):
        self.returncode, self.timed_out, self.output, self.seconds = returncode, timed_out, output, seconds


def free_memory_mb():
    """Free physical memory in MB on Windows (GlobalMemoryStatusEx through ctypes, no psutil); None elsewhere, where the check is skipped."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes

        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong), ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong), ("ullTotalVirtual", ctypes.c_ulonglong),
                        ("ullAvailVirtual", ctypes.c_ulonglong), ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

        st = MEMORYSTATUSEX()
        st.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st))
        return int(st.ullAvailPhys / 1e6)
    except Exception:
        return None


def desk_day(now=None):
    return (now or datetime.now(ZoneInfo(config.DESK_TIMEZONE))).date()


def child_command(day, force=False):
    cmd = [sys.executable, "-m", "jobs.run_finance_refresh", "--day", day.isoformat()]
    return cmd + ["--force"] if force else cmd


def _kill_tree(proc):
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, timeout=30)
        else:
            import signal

            os.killpg(proc.pid, signal.SIGKILL)
    except Exception:
        proc.kill()


def run_child(cmd, timeout_s, popen=subprocess.Popen) -> ChildResult:
    """Run `cmd` with a time limit. The child gets its own process group, runs at BELOW_NORMAL priority on Windows, and on timeout its whole tree is killed. Never raises."""
    t0 = time.time()
    kwargs = {"stdout": subprocess.PIPE, "stderr": subprocess.STDOUT, "text": True, "cwd": str(Path(__file__).resolve().parents[1])}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.BELOW_NORMAL_PRIORITY_CLASS
    else:
        kwargs["start_new_session"] = True
    try:
        proc = popen(cmd, **kwargs)
    except Exception as exc:
        return ChildResult(None, False, f"could not start: {type(exc).__name__}: {exc}", time.time() - t0)
    try:
        out, _ = proc.communicate(timeout=timeout_s)
        return ChildResult(proc.returncode, False, out or "", time.time() - t0)
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        try:
            out, _ = proc.communicate(timeout=30)
        except Exception:
            out = ""
        return ChildResult(None, True, out or "", time.time() - t0)
    except Exception as exc:
        _kill_tree(proc)
        return ChildResult(None, False, f"{type(exc).__name__}: {exc}", time.time() - t0)


def _last_json(text):
    import json

    for line in reversed((text or "").strip().splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                return json.loads(line)
            except ValueError:
                continue
    return {}


def _classify(res: ChildResult, timeout_min: int):
    """(status, detail) for job_runs: success, degraded (the gate failed), or failed (error, timeout, crash)."""
    if res.timed_out:
        return "failed", f"timeout after {timeout_min} minutes"
    info = _last_json(res.output)
    if res.returncode == 0 and info.get("status") == "published":
        return "success", f"run {info.get('run_id')} published in {res.seconds:.0f}s"
    if res.returncode == 0 and info.get("status") == "gate_failed":
        return "degraded", f"run {info.get('run_id')}: gate failed: {'; '.join(info.get('reasons', []))[:500]}"
    tail = (info.get("detail") or (res.output or "")[-TAIL:] or "no output").strip()
    return "failed", f"exit {res.returncode}: {tail}"[:TAIL]


@demo_mode.block_in_demo("jobs.finance_hook.finance_refresh_cycle")
def finance_refresh_cycle(now=None, runner=None, settings=None, free_mb=None, out_dir=None, force=False):
    """The job. Returns a short status string; never raises (a failure is a job_runs row and, after two in a row, an alert). `runner(cmd, timeout_s)` is injectable (tests)."""
    try:
        s = settings or finance_config.load()
        if not s.enabled:
            return "disabled"
        day = desk_day(now)
        if out_dir is None:
            from deal_finance.settings import output_dir

            out_dir = output_dir()
        finance_health.check_stale(out_dir, s.stale_hours)
        info = finance_health.latest_published(out_dir)
        if info and info.get("desk_day") == day.isoformat() and not force:
            return "done today"
        if not storage.claim_daily_run(JOB, day.isoformat(), 2, 30):
            return "not claimed"
        if s.min_free_mb:
            free = free_memory_mb() if free_mb is None else free_mb
            if free is not None and free < s.min_free_mb:
                storage.log_job(JOB, "skipped", f"free memory {free} MB below the floor {s.min_free_mb} MB")
                return "skipped: low memory"
        res = (runner or run_child)(child_command(day, force), s.timeout_min * 60)
        status, detail = _classify(res, s.timeout_min)
        storage.log_job(JOB, status, detail)
        finance_health.after_run(status, detail)
        return status
    except Exception as exc:                      # the scheduler must never see a finance error
        log.exception("finance_refresh_cycle failed")
        try:
            storage.log_job(JOB, "failed", f"{type(exc).__name__}: {exc}")
            finance_health.after_run("failed", str(exc))
        except Exception:
            pass
        return "failed"


def register(scheduler, mode="local", tz=None, hours=None):
    """The ONE registration hook (called from jobs.scheduler.register_jobs). Adds nothing unless FINANCE_ENABLED is true, the settings are valid and demo mode is off."""
    if config.DEMO_MODE:
        return
    try:
        s = finance_config.load()
    except ValueError as exc:
        log.warning("Finance refresh not registered: %s", exc)
        return
    if not s.enabled:
        return
    if mode == "deployment":
        hrs = hours if hours is not None else config.DEPLOY_RUN_HOURS
        scheduler.add_job(finance_refresh_cycle, "cron", hour=",".join(str(h) for h in hrs), minute=5, timezone=tz or config.SCHEDULER_TZ, id=JOB, max_instances=1,
                          coalesce=True, misfire_grace_time=900)
        return
    scheduler.add_job(finance_refresh_cycle, "interval", minutes=config.COLLECTION_INTERVAL_MINUTES, id=JOB, max_instances=1, coalesce=True)
    scheduler.add_job(finance_refresh_cycle, "cron", hour=5, minute=20, id=JOB + "_0520", max_instances=1, coalesce=True)

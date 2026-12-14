# ruff: noqa: E501
"""One finance refresh, run as a SUBPROCESS of the scheduler (jobs/finance_hook.py) or by hand:  python -m jobs.run_finance_refresh [--day YYYY-MM-DD] [--force]

Prints one JSON line (status, run id, gate result) as its last output line. Exit 0 when the run finished (published or gate failed), 1 when the gate could not
even be evaluated or a stage raised. Never calls a paid or network service. The heavy imports (pandas, DuckDB, scikit-learn, statsmodels) live in
deal_finance.pipeline and are loaded here, in the child, only. SYNTHETIC DATA ONLY."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo

import config
import demo_mode
import finance_config

LOCK = "refresh.lock"


def desk_today(now=None) -> dt.date:
    return (now or dt.datetime.now(ZoneInfo(config.DESK_TIMEZONE))).date()


def take_lock(folder: Path, stale_seconds: float, now=time.time) -> bool:
    """An exclusive lock file in the finance output folder; a lock older than `stale_seconds` (a hung child) is removed. False when another run holds it."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / LOCK
    for _ in range(2):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode())
            os.close(fd)
            return True
        except FileExistsError:
            try:
                if now() - path.stat().st_mtime > stale_seconds:
                    path.unlink()
                    continue
            except OSError:
                pass
            return False
    return False


def release_lock(folder: Path) -> None:
    try:
        (folder / LOCK).unlink()
    except OSError:
        pass


@demo_mode.block_in_demo("jobs.run_finance_refresh.main")
def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--day", help="desk day (default: today in DESK_TIMEZONE)")
    ap.add_argument("--force", action="store_true", help="rebuild the cleaned state with a full run")
    ap.add_argument("--out", help="output folder (default: the configured finance output folder)")
    a = ap.parse_args(argv)
    settings = finance_config.load()
    from deal_finance.settings import output_dir

    out = Path(a.out) if a.out else output_dir()
    day = dt.date.fromisoformat(a.day) if a.day else desk_today()
    if not take_lock(out, stale_seconds=(settings.timeout_min + 5) * 60):
        print(json.dumps({"status": "locked", "detail": "another finance refresh holds the lock"}))
        return 1
    try:
        from deal_finance.pipeline.refresh import refresh

        m = refresh(day, out, retrain_weekday=settings.retrain_weekday, force_full=a.force, seed=settings.seed)
        print(json.dumps({"status": m["status"], "run_id": m["run_id"], "desk_day": m["desk_day"], "gate_passed": m["gate"]["passed"], "reasons": m["gate"]["reasons"],
                          "seconds": m["seconds_total"]}))
        return 0
    except Exception as exc:
        print(json.dumps({"status": "failed", "detail": f"{type(exc).__name__}: {exc}"[:500]}))
        return 1
    finally:
        release_lock(out)


if __name__ == "__main__":
    sys.exit(main())

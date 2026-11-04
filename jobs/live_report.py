"""One on-demand report for the live-report page: collect news, generate and evaluate a brief, write it to JSON.

The page starts this as a SUBPROCESS with DEMO_MODE blank and DATA_DIR pointing at a fresh scratch folder, so the
page's own process (which may be the read-only demo) never touches a writable store. Vector-store ingestion is
skipped: the brief does not need it. Usage: python -m jobs.live_report --out <file.json>"""
import argparse
import json
import logging
import sys

import cost_tracker
import demo_mode
import storage
from jobs.run_collection import run_collection
from jobs.run_evaluation import run_evaluation


@demo_mode.block_in_demo("jobs.live_report.run_live_report")
def run_live_report(out_path):
    """Run collection and the brief, write {"status", "brief"} to out_path and return the status
    ("published", "flagged_for_review" or None when there was nothing to brief)."""
    storage.init_db()
    with cost_tracker.cost_run("live_report"):
        run_collection()
        status = run_evaluation()
    brief = storage.brief_for_date(storage.utcnow()[:10]) if status else None
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump({"status": status, "brief": brief}, fh)
    return status


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", required=True, help="where to write the result JSON")
    print(run_live_report(parser.parse_args().out), file=sys.stderr)

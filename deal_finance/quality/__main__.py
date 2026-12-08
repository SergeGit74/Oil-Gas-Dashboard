"""python -m deal_finance.quality --synth <folder> --out <folder>

A local tool: it refuses in DEMO_MODE and makes no network call."""
from __future__ import annotations

import argparse
import datetime as dt
import json

import demo_mode
from deal_finance.quality.run import run_quality
from deal_finance.settings import output_dir, synth_dir


@demo_mode.block_in_demo("deal_finance.quality")
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Run the data-quality stages on the raw synthetic drops")
    ap.add_argument("--synth", default=None, help="synth folder (default: the configured data_synth folder)")
    ap.add_argument("--out", default=None, help="output folder (default: outputs/finance/quality)")
    ap.add_argument("--run-id", default="q0001")
    ap.add_argument("--daily", default=None, metavar="YYYY-MM-DD",
                    help="a daily run: that day's rows plus the bounded history window (config `daily`)")
    ap.add_argument("--window-days", type=int, default=None, help="override the derived history window (daily run)")
    ap.add_argument("--state", default=None, help="per-deal state table (Parquet) used and updated by a daily run")
    args = ap.parse_args(argv)
    extra = {}
    if args.daily:
        extra = {"mode": "daily", "day": dt.date.fromisoformat(args.daily), "window_days": args.window_days,
                 "state_path": args.state}
    result = run_quality(args.synth or synth_dir(), args.out or output_dir() / "quality", run_id=args.run_id, **extra)
    print(json.dumps(result["summary"], indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

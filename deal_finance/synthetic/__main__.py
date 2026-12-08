"""Build the synthetic raw files from the command line (a local developer tool; the scheduler job is Phase 6).

    python -m deal_finance.synthetic --through 2026-09-24
    python -m deal_finance.synthetic --through today --profile-samples

It refuses to run in DEMO_MODE, like every other job. No network and no paid call is made unless --real-prices is given,
which reads the dashboard store (read-only) for real Brent closes.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json

import demo_mode
from deal_finance.synthetic.profiler import write_profile
from deal_finance.synthetic.runner import Engine, dashboard_price_provider
from deal_finance.synthetic.spec import load_spec


@demo_mode.block_in_demo("deal_finance.synthetic")
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--through", default="baseline", help="last day to build: YYYY-MM-DD, 'today' or 'baseline' (default)")
    ap.add_argument("--desk-date", default=None, help="desk date used when the baseline is anchored on its first run")
    ap.add_argument("--real-prices", action="store_true", help="use real dashboard Brent closes for days after the baseline")
    ap.add_argument("--profile-samples", action="store_true", help="also write the aggregate profile of the sample files")
    args = ap.parse_args(argv)
    desk = dt.date.fromisoformat(args.desk_date) if args.desk_date else None
    engine = Engine(load_spec(), real_price_provider=dashboard_price_provider() if args.real_prices else None)
    base = engine.ensure_baseline(desk)
    through = {"baseline": base["end"], "today": dt.date.today()}.get(args.through) or dt.date.fromisoformat(args.through)
    infos = engine.build_through(through, desk)
    print(json.dumps({"baseline": {k: str(v) for k, v in base.items()}, "days_built": len(infos),
                      "new": sum(not i.reused for i in infos), "rows": sum(i.n_rows for i in infos),
                      "documents": sum(i.n_documents for i in infos), "events_only_days": sum(i.events_only for i in infos),
                      "folder": str(engine.root)}, indent=2))
    if args.profile_samples:
        write_profile(None, engine.root / "profile_samples.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

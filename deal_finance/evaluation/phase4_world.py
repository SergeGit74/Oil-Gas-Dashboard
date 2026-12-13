"""Phase 4: build ONE longer world and its cleaned state (one full run, the v3 pipeline) and keep it on disk for the forecasting study.
Evaluation-side helper (the world generator and the truth live here, nothing that forecasts imports it).
Usage: python -m deal_finance.evaluation.phase4_world --profile realistic_rates --seed 11 --out DIR [--baseline-days 70] [--daily-rows N]"""

# ruff: noqa: E501  (long docstring and report lines)

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from deal_finance.evaluation.link_report import build_world
from deal_finance.evaluation.phase3c_report import _derive_line_key, _write_state
from deal_finance.evaluation.phase3d_report import restore_clean
from deal_finance.quality.run import run_quality

STAGES = ("names", "ids", "deals", "links", "link_deals", "lines")        # the v3 pipeline: lines = deal ids, scale slips, re-link (config defaults)


def build(profile: str, seed: int, out: Path, baseline_days: int = 70, daily_rows: int | None = None) -> dict:
    t0 = time.time()
    work = out / f"w_{profile}_{seed}"
    eng, d_base, d_last, gen, indep = build_world(profile, seed, work, daily_rows=daily_rows, baseline_days=baseline_days)
    t1 = time.time()
    res = run_quality(eng.root, work / "state", run_id="p4", stages=STAGES, fx_table=indep)
    t2 = time.time()
    # the CLEAN reference state (evaluation side): every damaged cell of the standardised raw state restored from the mess truth; duplicates stay excluded
    raw = run_quality(eng.root, None, run_id="raw", stages=(), fx_table=indep)
    restore_clean(raw["std"], eng.root)
    _derive_line_key(raw["std"]["ctrm_etrm_trades"])
    _write_state(raw["std"], raw["ledger"], raw["queue"], None, work / "state_clean")
    del raw
    t3 = time.time()
    info = {
        "profile": profile, "seed": seed, "baseline_days": baseline_days, "daily_rows": daily_rows, "baseline_end": str(d_base), "last_built_day": str(d_last),
        "rows": {t: int(len(df)) for t, df in res["std"].items()}, "seconds_build_world": round(t1 - t0, 1), "seconds_full_quality_run": round(t2 - t1, 1),
        "seconds_clean_reference": round(t3 - t2, 1), "seconds_total": round(t3 - t0, 1),
    }
    (work / "world_info.json").write_text(json.dumps(info, indent=1), encoding="utf-8")
    return info


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", required=True)
    ap.add_argument("--seed", required=True, type=int)
    ap.add_argument("--out", required=True)
    ap.add_argument("--baseline-days", type=int, default=70)
    ap.add_argument("--daily-rows", type=int, default=None)
    a = ap.parse_args(argv)
    print(json.dumps(build(a.profile, a.seed, Path(a.out), a.baseline_days, a.daily_rows)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

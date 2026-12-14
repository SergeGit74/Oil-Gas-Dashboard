"""Phase 5 diagnostic for the 4a decision (evaluation code): on a standard world built by phase4a_world (state_clean, state_v3, synth), does withholding the ERP postings flagged by R1 bring the deal-level MEAN margin
error with 4a ON back to the level with 4a OFF? Four views: 4a off / 4a on, each with and without the flagged postings withheld. Reported; 4a is NOT switched on.
Usage: python -m deal_finance.evaluation.phase5_diag4a --world DIR --out DIR"""

# ruff: noqa: E501
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

import pandas as pd

from deal_finance.anomaly.run import detect
from deal_finance.anomaly.view import withhold_erp
from deal_finance.assumptions import market_assumptions as ma
from deal_finance.evaluation.link_report import build_world
from deal_finance.evaluation.phase3d_report import deal_level, deal_table
from deal_finance.pnl import erp_pairing
from deal_finance.pnl.canonical import Canonical, load_clean
from deal_finance.settings import load_yaml


def run_world(world: Path, out: Path) -> dict:
    m = re.match(r"p3e_(.+)_(\d+)$", world.name)
    profile, seed = m.group(1), int(m.group(2))
    eng, d_base, d_last, gen, _ = build_world(profile, seed, world)
    fx = ma.fx_table(gen["valid_date"].min(), gen["valid_date"].max(), gen["valid_date"].min(), 7)
    tol = float(load_yaml("pnl.yaml")["bridge"]["residual_tolerance_usd_mt"])
    f, fc = load_clean(world / "state_v3"), load_clean(world / "state_clean")
    prices = pd.read_parquet(world / "state_v3" / "std_price_feeds.parquet")
    res = {"profile": profile, "seed": seed, "days": {}}
    try:
        for label, day in (("baseline_end", d_base), ("last_built_day", d_last)):
            erp_pairing.OVERRIDE = False
            ref = deal_table(Canonical(fc), day, fx)
            flags = detect(f, prices, day, fx, run_id="diag", only=("r1", "stat"))
            g = withhold_erp(f, flags)
            nflag = int((flags["anomaly_type"] == "scale_slip_x1000").sum()) if len(flags) else 0
            d = {"r1_erp_flags": int((flags[flags["table"] == "erp_accounting"]["anomaly_type"] == "scale_slip_x1000").sum()) if len(flags) else 0, "r1_flags_all": nflag}
            for sw in (False, True):
                erp_pairing.OVERRIDE = sw
                for tag, frames in (("", f), ("_withheld", g)):
                    dl = deal_level(deal_table(Canonical(frames), day, fx), ref, tol)
                    d[f"switch_{'on' if sw else 'off'}{tag}"] = {"share_within": dl["share_within_tolerance"], "margin_err_mean": dl["margin_abs_error_mean"], "margin_err_median": dl["margin_abs_error_median"], "lost": dl["lost"]}
            res["days"][label] = d
    finally:
        erp_pairing.OVERRIDE = None
    out.mkdir(parents=True, exist_ok=True)
    (out / f"phase5_diag4a_{profile}_{seed}.json").write_text(json.dumps(res, indent=1, default=str), encoding="utf-8")
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--world", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    r = run_world(Path(a.world), Path(a.out))
    print("done", r["profile"], r["seed"], json.dumps({k: {x: round(v[x]["margin_err_mean"], 1) for x in ("switch_off", "switch_on", "switch_on_withheld")} for k, v in r["days"].items()}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

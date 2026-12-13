"""Phase 4 item 4a scored: the ERP pairing/identity switch ON against OFF on one KEPT standard world (phase3e_report --keep: state_clean and state_v3 directories). Evaluation code
(reads the clean state as the truth of pairs and of the deal table).
Per world: the clean control (clean state, switch on vs off: the walk and the whole deal table must not change), the cleaned state with the switch off and on (walk on the true deal, deal-level
share within tolerance, lost deals, ERP rows kept by the as-of view), and the pairs (content pairs in the cleaned state against the pairs of the clean document numbers).
Usage: python -m deal_finance.evaluation.phase4a_report --world DIR --out DIR   (DIR = a kept p3e_<profile>_<seed> directory)"""

# ruff: noqa: E501  (report text lines)
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

import numpy as np
import pandas as pd

from deal_finance.assumptions import market_assumptions as ma
from deal_finance.evaluation.link_report import build_world
from deal_finance.evaluation.phase3_report import _bridge
from deal_finance.evaluation.phase3d_report import COMPONENTS, _true_deal, deal_level, deal_table
from deal_finance.pnl import erp_pairing
from deal_finance.pnl.canonical import Canonical, load_clean
from deal_finance.settings import load_yaml


def _state(f, queue, day, fx, want, bcfg, true_deal):
    can = Canonical(f)
    b = _bridge(can, f, queue, day, fx, want, bcfg, deal_id=true_deal)
    comps = b.get("components")
    return {"gate_pass": bool(b.get("gate_pass")), "components": {k: round(float(comps[k]), 3) for k in COMPONENTS} if comps else None, "tab": deal_table(can, day, fx),
            "erp_rows": int(len(can.as_of(day)["erp"])), "erp_sids": set(can.as_of(day)["erp"]["source_id"])}


def damaged_among(world: Path, sids: set) -> dict:
    """Of the ERP postings the switch brings back into the view: how many have a damaged amount cell (any operator on the amount column), how many are x1000 slips (evaluation side)."""
    from deal_finance.evaluation.quality_eval_ids import _damaged_cells

    c = _damaged_cells(world / "synth")
    c = c[(c["table"] == "erp_accounting") & (c["column"] == "amount") & c["source_id"].isin(sids)]
    return {"added_with_a_damaged_amount": int(len(c)), "added_with_a_x1000_amount": int((c["operator"] == "scale_1000").sum())}


def run_world(world: Path, out: Path) -> dict:
    m = re.match(r"p3e_(.+)_(\d+)$", world.name)
    profile, seed = m.group(1), int(m.group(2))
    eng, d_base, d_last, gen, _ = build_world(profile, seed, world)
    fx = ma.fx_table(gen["valid_date"].min(), gen["valid_date"].max(), gen["valid_date"].min(), 7)
    bcfg = load_yaml("pnl.yaml")["bridge"]
    tol = float(bcfg["residual_tolerance_usd_mt"])
    planted = load_yaml("synth_spec.yaml")["scenarios"]["TERM-0001"]["planted_margin_impact_usd_mt"]
    want = {"price": planted["price_pricing_period"], "fx": planted["fx"], "freight": planted["freight_provisional_to_actual"], "demurrage": planted["late_demurrage"],
            "reallocation": planted["cost_reallocation"], "other": 0.0}
    td = _true_deal(eng.root)
    days = (("baseline_end", d_base), ("last_built_day", d_last))
    f_clean, f_v3 = load_clean(world / "state_clean"), load_clean(world / "state_v3")
    q_clean, q_v3 = pd.read_parquet(world / "state_clean" / "review_queue.parquet"), pd.read_parquet(world / "state_v3" / "review_queue.parquet")
    res = {"profile": profile, "seed": seed, "true_deal": td, "days": {}}
    try:
        for label, day in days:
            r = {}
            for name, f, q in (("clean", f_clean, q_clean), ("v3", f_v3, q_v3)):
                for sw in (False, True):
                    erp_pairing.OVERRIDE = sw
                    r[(name, sw)] = _state(f, q, day, fx, want, bcfg, td)
            erp_pairing.OVERRIDE = False
            ref = r[("clean", False)]["tab"]
            ctl = r[("clean", True)]["tab"]
            same = ref.shape == ctl.shape and bool(np.allclose(ref.fillna(-1).to_numpy(float), ctl.fillna(-1).to_numpy(float), atol=1e-6))
            d = {"clean_control": {"deal_table_identical": same, "gate_off": r[("clean", False)]["gate_pass"], "gate_on": r[("clean", True)]["gate_pass"],
                                   "components_off": r[("clean", False)]["components"], "components_on": r[("clean", True)]["components"]}}
            for sw in (False, True):
                s = r[("v3", sw)]
                dl = deal_level(s["tab"], ref, tol)
                d["v3_on" if sw else "v3_off"] = {"gate_pass": s["gate_pass"], "components": s["components"], "share_within": dl["share_within_tolerance"], "lost": dl["lost"], "spurious": dl["spurious"],
                                                  "margin_err_median": dl["margin_abs_error_median"], "margin_err_mean": dl["margin_abs_error_mean"], "erp_rows_in_view": s["erp_rows"]}
            added = r[("v3", True)]["erp_sids"] - r[("v3", False)]["erp_sids"]
            removed = r[("v3", False)]["erp_sids"] - r[("v3", True)]["erp_sids"]
            d["uncovered"] = {"rows_added_to_the_view": len(added), "rows_removed_from_the_view": len(removed), **damaged_among(world, added)}
            res["days"][label] = d
        # pairs: content pairs found in the cleaned state against the pairs of the clean document numbers
        erp_pairing.OVERRIDE = True
        e = f_v3["erp"]
        e = e[e["dq_use"] & (e["recorded_at"] <= d_last)]
        _, by_content = erp_pairing.pairs(e)
        ec = f_clean["erp"]
        ec = ec[ec["dq_use"] & (ec["recorded_at"] <= d_last)]
        clean_by_number, _ = erp_pairing.pairs(ec)
        truth = set(clean_by_number.items())
        n = len(by_content)
        false = [(r_, a) for r_, a in by_content.items() if (r_, a) not in truth]
        res["pairs"] = {"content_pairs": n, "false_pairs": len(false), "false_share": (len(false) / n) if n else 0.0, "clean_pairs": len(truth),
                        "clean_pairs_found_by_number_or_content": None}
        by_number, _ = erp_pairing.pairs(e)
        found = set(by_number.items()) | set(by_content.items())
        res["pairs"]["clean_pairs_found_by_number_or_content"] = len(truth & found)
        res["pairs"]["clean_pairs_found_by_number_only"] = len(truth & set(by_number.items()))
    finally:
        erp_pairing.OVERRIDE = None
    out.mkdir(parents=True, exist_ok=True)
    (out / f"phase4a_{profile}_{seed}.json").write_text(json.dumps(res, indent=1, default=str), encoding="utf-8")
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--world", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    r = run_world(Path(a.world), Path(a.out))
    print("done", r["profile"], r["seed"], json.dumps({k: {x: v[x]["gate_pass"] for x in ("v3_off", "v3_on")} for k, v in r["days"].items()}), json.dumps(r["pairs"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

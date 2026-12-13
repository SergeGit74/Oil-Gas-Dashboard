"""Aggregate the Phase 4 world files (phase4_report) into the text the results file quotes.
Usage: python -m deal_finance.evaluation.phase4_summary --dir DIR [--text FILE]"""

# ruff: noqa: E501  (report text lines)
from __future__ import annotations

import json
from pathlib import Path

import numpy as np

SCORED = ("inv_count", "inv_amount", "bank_count", "bank_net_usd", "erp_count", "erp_amount_usd")


def load(d) -> list:
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(Path(d).glob("phase4_*_*.json"))]


def _w(board, model):
    r = [x for x in board if x["model"] == model]
    return r[0]["sum7_wape"] if r else None


def render(worlds: list) -> list:
    out = []
    for prof in ("realistic_rates", "sample_rates"):
        ws = [w for w in worlds if w["world"]["profile"] == prof]
        if not ws:
            continue
        out.append(f"=== {prof}: worlds {[w['world']['seed'] for w in ws]}, {ws[0]['days']} days each, first-release series from the cleaned state ===")
        out.append("  R3 weekday indices of the cleaned series within 0.10 of the clean world (weekdays of 7): " + "; ".join(f"{w['world']['seed']}: " + ", ".join(f"{c} {v['weekdays_within_of_clean']}/7" for c, v in w["pattern"].items()) for w in ws))
        out.append("  max |index - spec multiplier| (cleaned / clean world): " + "; ".join(f"{w['world']['seed']}: " + ", ".join(f"{c} {v['max_abs_diff_spec_cleaned']:.2f}/{v['max_abs_diff_spec_clean_world']:.2f}" for c, v in w["pattern"].items()) for w in ws))
        out.append("  selected-model 80% interval coverage (pooled over the selected model of each series): " + ", ".join(f"{w['world']['seed']} {w['selected_coverage80']['pooled']:.2f}" for w in ws))
        out.append("  7-day-sum WAPE (%), per world, cleaned series | the same on the clean world:  [selected model]; seasonal naive; best model")
        for s in SCORED + ("inv_paid_amount", "inv_paid_count"):
            cells = []
            for w in ws:
                per = w["series"][s]
                c, k = per["cleaned"], per["clean_world"]
                sel = c["selection"]["selected"]
                cells.append(f"{w['world']['seed']}: [{sel} {_w(c['leaderboard'], sel):.1f}] sn {_w(c['leaderboard'], 'seasonal_naive'):.1f} best {c['selection']['best']} {c['selection']['best_sum7_wape']:.1f} | clean world best {k['selection']['best']} {k['selection']['best_sum7_wape']:.1f}")
            out.append(f"    {s:16s} " + " || ".join(cells))
        # improvement of the selected model over seasonal naive (the R6 quantity), pooled over the worlds, count series and amount series separately
        for label, group in (("count series", ("inv_count", "bank_count", "erp_count", "inv_paid_count")), ("amount series", ("inv_amount", "erp_amount_usd", "inv_paid_amount")), ("bank_net_usd", ("bank_net_usd",))):
            imp = []
            for w in ws:
                for s in group:
                    c = w["series"][s]["cleaned"]
                    sel, sn = c["selection"]["selected"], _w(c["leaderboard"], "seasonal_naive")
                    imp.append(1 - _w(c["leaderboard"], sel) / sn)
            out.append(f"  selected vs seasonal naive, 7-day-sum WAPE, {label}: mean improvement {100 * np.mean(imp):.1f}% (min {100 * min(imp):.1f}%, max {100 * max(imp):.1f}%, n={len(imp)})")
        cs = []
        for w in ws:
            for s in ("inv_paid_amount", "inv_paid_count"):
                b = w["series"][s]["cleaned"]["leaderboard"]
                cs.append((w["world"]["seed"], s, _w(b, "cash_timing"), w["series"][s]["cleaned"]["selection"]["best"], w["series"][s]["cleaned"]["selection"]["best_sum7_wape"]))
        out.append("  cash timing (B) 7-day-sum WAPE vs the best model of the same series: " + "; ".join(f"{a} {b} {c:.1f} vs {d} {e:.1f}" for a, b, c, d, e in cs))
        out.append("  cleaned-vs-clean-world WAPE of the best model: " + "; ".join(f"{w['world']['seed']}: " + ", ".join(f"{s} {w['series'][s]['cleaned']['selection']['best_sum7_wape']:.0f}/{w['series'][s]['clean_world']['selection']['best_sum7_wape']:.0f}" for s in SCORED) for w in ws))
    return out


def main(argv=None) -> int:
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    ap.add_argument("--text", default=None)
    a = ap.parse_args(argv)
    text = "\n".join(render(load(a.dir)))
    if a.text:
        Path(a.text).write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

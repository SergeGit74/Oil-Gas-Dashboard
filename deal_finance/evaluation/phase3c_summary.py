"""Aggregate the Phase 3C world files (phase3c_report) into the text the results file quotes.
Usage: python -m deal_finance.evaluation.phase3c_summary --dir DIR [--text FILE]
Groups: clean seeds 11-14, NEW fresh seeds 31-33 (the acceptance rules are evaluated here), exploration 20260101.
Seeds 21-23 were scored once in Phase 3B and are USED; they are not part of this file."""

# ruff: noqa: E501  (report text lines)
from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from deal_finance.settings import load_yaml

CLEAN, FRESH, EXPL = (11, 12, 13, 14), (31, 32, 33), (20260101,)
STATES = ("raw", "v1", "v2", "q", "v2q")
DAYS = ("baseline_end", "last_built_day")
COMPONENTS = ("price", "fx", "freight", "demurrage", "reallocation", "other")


def load(d) -> dict:
    return {
        (r["profile"], int(r["seed"])): r
        for r in (json.loads(p.read_text(encoding="utf-8")) for p in sorted(Path(d).glob("phase3c_*.json")))
    }


def _rng(xs):
    xs = [x for x in xs if x is not None]
    return "n/a" if not xs else f"{min(xs):.2f} to {max(xs):.2f} (median {float(np.median(xs)):.2f}, n={len(xs)})"


def pooled(ws: list, variant: str, group: str, key: str):
    return sum(w["lines_scores"][variant]["score"][group].get(key, 0) or 0 for w in ws)


def acceptance(worlds: dict, seeds, label: str) -> list:
    cfg = load_yaml("quality.yaml")["lines"]
    a2 = cfg["deal_id"]["line_consistency"]["acceptance"]
    aq = cfg["scale"]["linked_quantity_second_source"]["acceptance"]
    out = []
    for scope, profiles in (
        ("both profiles pooled", ("realistic_rates", "sample_rates")),
        ("realistic", ("realistic_rates",)),
        ("stress", ("sample_rates",)),
    ):
        ws = [w for (p, s), w in worlds.items() if p in profiles and s in seeds]
        if not ws:
            continue
        c1, c2 = (pooled(ws, v, "trade_deal_id", "stage_changes_total") for v in ("v1", "v2"))
        f1, f2 = (pooled(ws, v, "trade_deal_id", "false_repairs_on_undamaged_cells") for v in ("v1", "v2"))
        r1, r2 = (pooled(ws, v, "trade_deal_id", "stage_repaired_right") for v in ("v1", "v2"))
        w1, w2 = (pooled(ws, v, "trade_deal_id", "stage_repaired_wrong") for v in ("v1", "v2"))
        share = f2 / c2 if c2 else 0.0
        ok = bool(share <= a2["max_false_share_of_changes"] and r1 and r2 >= a2["min_right_repairs_share_of_v1"] * r1)
        out.append(
            f"  [{label}, {scope}] v2 deal ids: changes v1 {c1} -> v2 {c2}; false on undamaged cells v1 {f1} ({f1 / c1 if c1 else 0:.3f}) -> v2 {f2} ({share:.3f}, limit "
            f"{a2['max_false_share_of_changes']}); right repairs on damaged cells v1 {r1} -> v2 {r2} ({r2 / r1 if r1 else 0:.2f} of v1, needs {a2['min_right_repairs_share_of_v1']}); "
            f"wrong repairs on damaged cells v1 {w1} -> v2 {w2}.  ACCEPTANCE {'MET' if ok else 'NOT MET'}"
        )
        rr1, rr2 = (pooled(ws, v, "scale_all_tables", "stage_repaired_right") for v in ("v1", "q"))
        ww1, ww2 = (pooled(ws, v, "scale_all_tables", "stage_repaired_wrong") for v in ("v1", "q"))
        ff1, ff2 = (sum(w["lines_scores"][v]["score"]["scale_false_repairs_on_clean_cells"] for w in ws) for v in ("v1", "q"))
        added_bad = (ww2 - ww1) + (ff2 - ff1)
        added_right = rr2 - rr1
        okq = bool(added_bad <= aq["max_added_false_or_wrong_repairs"] and added_right >= aq["min_added_right_repairs"])
        out.append(
            f"  [{label}, {scope}] q quantity: right scale repairs v1 {rr1} -> q {rr2} (+{added_right}); wrong {ww1} -> {ww2}; false on clean cells {ff1} -> {ff2} "
            f"(added bad {added_bad}).  ACCEPTANCE {'MET' if okq else 'NOT MET (dropped)'}"
        )
    return out


def render(worlds: dict) -> list:
    out = []
    for label, seeds in (
        ("NEW fresh seeds 31-33 (acceptance rules evaluated here)", FRESH),
        ("clean seeds 11-14", CLEAN),
        ("exploration 20260101", EXPL),
    ):
        out += ["", f"======== {label} ========"] + acceptance(worlds, seeds, label.split(" (")[0])
    for profile in ("realistic_rates", "sample_rates"):
        out += ["", f"##### {profile}{' (stress)' if profile == 'sample_rates' else ''}"]
        for gname, seeds in (("clean 11-14", CLEAN), ("NEW fresh 31-33", FRESH), ("exploration 20260101", EXPL)):
            ws = {s: w for (p, s), w in worlds.items() if p == profile and s in seeds}
            if not ws:
                continue
            out.append(f"  --- {gname}: seeds {sorted(ws)} ---")
            for day in DAYS:
                out.append(f"    as-of {day}")
                for st in STATES:
                    bs = [w["states"][st][day] for w in ws.values()]
                    passes = sum(1 for b in bs if b.get("gate_pass"))
                    found = [b for b in bs if "mae" in b]
                    fail = [b for b in bs if not b.get("gate_pass")]
                    sb = sum(1 for b in fail if b.get("silent_failure_broad"))
                    sn = sum(1 for b in fail if b.get("silent_failure_narrow"))
                    out.append(
                        f"      {st:4s} gate {passes}/{len(bs)}; walks found {len(found)}/{len(bs)}; MAE (mean of 6 components, USD/t) {_rng([b['mae'] for b in found])}; "
                        f"failing {len(fail)}: SILENT broad {sb} ({(sb / len(fail)) if fail else 0:.2f}), SILENT narrow {sn} ({(sn / len(fail)) if fail else 0:.2f})"
                    )
                for st in ("raw", "v1", "v2"):
                    found = [w["states"][st][day] for w in ws.values() if "abs_error" in w["states"][st][day]]
                    parts = []
                    for c in COMPONENTS:
                        xs = [b["abs_error"][c] for b in found]
                        parts.append(f"{c} {min(xs):.2f}-{max(xs):.2f}" if xs else f"{c} n/a")
                    out.append(f"      per-component abs error, {st}: " + "; ".join(parts))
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

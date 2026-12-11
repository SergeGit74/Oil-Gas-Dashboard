"""Aggregate the Phase 3D world files (phase3d_report) into the text the results file quotes.
Usage: python -m deal_finance.evaluation.phase3d_summary --dir DIR [--text FILE]
Sections: (1) the clean-world control, (2) walk classification per state (deal not found / wrong deal / walk wrong / pass) and the walk on the
TRUE deal, (3) deal-level error against the clean world, (4) persistent component errors."""

# ruff: noqa: E501  (report text lines)
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import numpy as np

STATES = ("clean", "raw", "v1", "v2", "q", "v2q")
DAYS = ("baseline_end", "last_built_day")
COMPONENTS = ("price", "fx", "freight", "demurrage", "reallocation", "other")
PROFILES = ("realistic_rates", "sample_rates")
TOL = 0.15


def load(d) -> dict:
    return {
        (r["profile"], int(r["seed"])): r
        for r in (json.loads(p.read_text(encoding="utf-8")) for p in sorted(Path(d).glob("phase3d_*.json")))
    }


def _rng(xs, nd=2):
    xs = [x for x in xs if x is not None]
    return "n/a" if not xs else f"{min(xs):.{nd}f} to {max(xs):.{nd}f} (median {float(np.median(xs)):.{nd}f}, n={len(xs)})"


def control(worlds: dict) -> list:
    out = ["", "==== 1. CLEAN-WORLD CONTROL (same bridge, generator's clean rows) ===="]
    fid = [sum(t["differ"] for t in w["clean_fidelity"].values()) for w in worlds.values()]
    cells = [sum(t["cells"] for t in w["clean_fidelity"].values()) for w in worlds.values()]
    nf = [sum(t["rows_not_found"] for t in w["clean_fidelity"].values()) for w in worlds.values()]
    out.append(
        f"  clean state vs the generator's clean rows: {sum(fid)} of {sum(cells)} compared cells differ, {sum(nf)} clean rows not found (worlds {len(worlds)})"
    )
    for prof in PROFILES:
        ws = {s: w for (p, s), w in worlds.items() if p == prof}
        n = sum(1 for w in ws.values() for d in DAYS)
        ok = sum(1 for w in ws.values() for d in DAYS if w["states"]["clean"][d].get("gate_pass"))
        out.append(f"  {prof}: gate passes on the clean world in {ok} of {n} walks (seeds {sorted(ws)} x 2 as-of days)")
        for s, w in sorted(ws.items()):
            for d in DAYS:
                b = w["states"]["clean"][d]
                if b.get("gate_pass"):
                    continue
                comps = b.get("components") or {}
                err = {k: round(comps[k] - b["planted"][k], 3) for k in comps}
                out.append(
                    f"     FAIL seed {s} {d}: deal {b.get('deal_id')} (true {w['true_deal']}); quantity_conflict {b.get('quantity_conflict')}; residual {b.get('residual'):.3f}; component error (value - planted) {err}"
                    if comps
                    else f"     FAIL seed {s} {d}: deal {b.get('deal_id')} (true {w['true_deal']}); no walk"
                )
        # clean components, all passing and failing worlds
        for c in COMPONENTS:
            xs = [
                w["states"]["clean"][d]["components"][c]
                for w in ws.values()
                for d in DAYS
                if w["states"]["clean"][d].get("components")
            ]
            ws_want = [
                w["states"]["clean"][d]["planted"][c]
                for w in ws.values()
                for d in DAYS
                if w["states"]["clean"][d].get("components")
            ]
            if xs:
                out.append(f"     clean component {c:12s} planted {ws_want[0]:6.2f}: walk gives {_rng(xs)}")
        res = [
            abs(w["states"]["clean"][d]["residual"])
            for w in ws.values()
            for d in DAYS
            if w["states"]["clean"][d].get("residual") is not None
        ]
        out.append(f"     clean |residual| {_rng(res, 3)} (limit 0.25)")
    return out


def classification(worlds: dict) -> list:
    out = [
        "",
        "==== 2. WALK CLASSIFICATION: deal not found / wrong deal identified / walk wrong / pass; and the walk on the TRUE deal ====",
    ]
    for prof in PROFILES:
        ws = {s: w for (p, s), w in worlds.items() if p == prof}
        out.append(f"  {prof} ({len(ws) * 2} walks per state)")
        for st in STATES:
            c = Counter(w["classification"][st][d] for w in ws.values() for d in DAYS)
            tp = sum(1 for w in ws.values() for d in DAYS if w["true_walks"][st][d].get("gate_pass"))
            tn = sum(1 for w in ws.values() for d in DAYS if not w["true_walks"][st][d].get("components"))
            mae = [w["true_walks"][st][d]["mae"] for w in ws.values() for d in DAYS if "mae" in w["true_walks"][st][d]]
            out.append(
                f"    {st:5s} pass {c['pass']}; walk wrong {c['walk_wrong']}; wrong deal identified {c['wrong_deal_identified']}; deal not found {c['deal_not_found']} | on the TRUE deal: gate passes {tp}, no walk {tn}, MAE {_rng(mae)}"
            )
    return out


def deal_level(worlds: dict) -> list:
    out = [
        "",
        "==== 3. DEAL-LEVEL ERROR vs the clean world (all deals; frozen in pnl.yaml phase3d; tolerance 0.25 USD/t on margin per tonne) ====",
    ]
    for prof in PROFILES:
        ws = {s: w for (p, s), w in worlds.items() if p == prof}
        for d in DAYS:
            out.append(f"  {prof}, as-of {d} (seeds {sorted(ws)})")
            for st in STATES[1:]:
                x = [w["deal_level"][st][d] for w in ws.values()]
                tot = sum(a["clean_deals"] for a in x)
                out.append(
                    f"    {st:4s} margin/t abs error median {_rng([a['margin_abs_error_median'] for a in x])}; mean {_rng([a['margin_abs_error_mean'] for a in x], 1)} | "
                    f"P&L abs error median USD {_rng([a['pnl_abs_error_median_usd'] for a in x], 0)}; mean {_rng([a['pnl_abs_error_mean_usd'] for a in x], 0)} | "
                    f"within tolerance {sum(a['within_tolerance'] for a in x)}/{tot} = {sum(a['within_tolerance'] for a in x) / tot:.3f} (per world {_rng([a['share_within_tolerance'] for a in x], 3)}) | "
                    f"lost {sum(a['lost'] for a in x)}, spurious {sum(a['spurious'] for a in x)}, total P&L USD m state {sum(a['total_pnl_state_usd'] for a in x) / 1e6:.0f} vs clean {sum(a['total_pnl_clean_usd'] for a in x) / 1e6:.0f}"
                )
    # cleaned vs raw, world by world
    out.append("  cleaned (v2q, the default) better than raw, per world: share within tolerance, last built day")
    for prof in PROFILES:
        ws = {s: w for (p, s), w in worlds.items() if p == prof}
        better = sum(
            1
            for w in ws.values()
            if w["deal_level"]["v2q"]["last_built_day"]["share_within_tolerance"]
            > w["deal_level"]["raw"]["last_built_day"]["share_within_tolerance"]
        )
        worse = sum(
            1
            for w in ws.values()
            if w["deal_level"]["v2q"]["last_built_day"]["share_within_tolerance"]
            < w["deal_level"]["raw"]["last_built_day"]["share_within_tolerance"]
        )
        out.append(f"    {prof}: better in {better} of {len(ws)} worlds, worse in {worse}")
    return out


def persistent(worlds: dict) -> list:
    out = [
        "",
        f"==== 4. PERSISTENT COMPONENT ERRORS (|walk - planted| > {TOL} with the same value (to 0.01) in raw, v1 and v2; the clean control is exact in every one) ====",
    ]
    rows = Counter()
    where = {}
    for (prof, seed), w in sorted(worlds.items()):
        for d in DAYS:
            bs = {st: w["true_walks"][st][d] for st in ("raw", "v1", "v2")}
            if not all(b.get("components") for b in bs.values()):
                continue
            for c in COMPONENTS:
                vals = [round(bs[st]["components"][c], 2) for st in bs]
                if len(set(vals)) == 1 and abs(vals[0] - bs["raw"]["planted"][c]) > TOL:
                    k = (c, vals[0], bs["raw"]["planted"][c])
                    rows[k] += 1
                    where.setdefault(k, []).append(f"{prof[:4]}-{seed}-{d[:4]}")
    if not rows:
        out.append("  none")
    for (c, v, want), n in sorted(rows.items(), key=lambda kv: (kv[0][0], -kv[1])):
        ratio = f"{v / want:.2f}" if want else "n/a"
        out.append(f"  {c}: walk {v:.2f} vs planted {want:.2f} (ratio {ratio}) in {n} walks: {where[(c, v, want)][:6]}")
    out.append("  walks (of all, identified deal) with |walk - planted| > 0.15, by component and state:")
    for st in STATES:
        parts = []
        for c in COMPONENTS:
            n = tot = 0
            for w in worlds.values():
                for d in DAYS:
                    b = w["states"][st][d]
                    if b.get("components"):
                        tot += 1
                        n += abs(b["components"][c] - b["planted"][c]) > TOL
            parts.append(f"{c} {n}/{tot}")
        out.append(f"    {st:5s} " + "; ".join(parts))
    return out


def orphans(worlds: dict) -> list:
    out = [
        "",
        "==== 5. LINE IDENTITY: orphan versions joined to a deal (a blank or corrupted trade id never re-linked to its line) ====",
    ]
    for prof in PROFILES:
        ws = {s: w for (p, s), w in worlds.items() if p == prof and "orphans" in w}
        out.append(f"  {prof}")
        for st in STATES[1:]:
            o = [w["orphans"][st] for w in ws.values()]
            jd = sum(a["deals_with_a_joined_orphan"] for a in o)
            cd = sum(a["clean_deals"] for a in o) or 1
            on_true = [sum(a.get("true_deal_joined_orphans_by_type", {}).values()) for a in o]
            out.append(
                f"    {st:4s} rows with a changed line key {sum(a['orphans'] for a in o)} of {sum(a['rows'] for a in o)}; joined to their true deal {sum(a['orphans_joined_to_true_deal_of_row'] for a in o)} "
                f"(an extra copy of an existing line: {sum(a['joined_orphans_extra_to_a_line_that_exists'] for a in o)}); deals with one {jd} of {cd} ({jd / cd:.3f}); on the scenario deal per world {on_true}"
            )
    out.append("  failing walks (identified deal, v2q) by whether the scenario deal carries a joined orphan:")
    for prof in PROFILES:
        c = Counter()
        for (p, s), w in worlds.items():
            if p != prof or "orphans" not in w:
                continue
            has = bool(w["orphans"]["v2q"].get("true_deal_joined_orphans_by_type"))
            for d in DAYS:
                b = w["true_walks"]["v2q"][d]
                if b.get("components"):
                    c[("pass" if b["gate_pass"] else "fail", "orphan" if has else "no orphan")] += 1
        out.append(f"    {prof}: {dict(c)}")
    return out


def counterfactual(worlds: dict) -> list:
    out = [
        "",
        "==== 6. COUNTERFACTUAL: gate passes on the TRUE deal when ONE kind of damage is undone (restored from the clean world, evaluation side) ====",
    ]
    names = ("line_key", "deal_id", "trade_values", "trades_all", "invoices_erp", "everything")
    for prof in PROFILES:
        ws = {s: w for (p, s), w in worlds.items() if p == prof and "counterfactual" in w}
        if not ws:
            continue
        out.append(f"  {prof} ({len(ws) * 2} walks per state)")
        for st in ("raw", "v1", "v2q"):
            base = sum(1 for w in ws.values() for d in DAYS if w["true_walks"][st][d].get("gate_pass"))
            parts = [f"as is {base}"]
            for v in names:
                parts.append(f"{v} {sum(1 for w in ws.values() for d in DAYS if w['counterfactual'][st][v][d]['gate_pass'])}")
            out.append(f"    {st:4s} gate passes: " + "; ".join(parts))
        # of the cleaned walks that fail, how many does each restore fix
        fails = [(w, d) for w in ws.values() for d in DAYS if not w["true_walks"]["v2q"][d].get("gate_pass")]
        fixed = {v: sum(1 for w, d in fails if w["counterfactual"]["v2q"][v][d]["gate_pass"]) for v in names}
        out.append(f"    v2q failing walks {len(fails)}; fixed by restoring: {fixed}")
        left = [
            f"{w['seed']}/{d[:4]}"
            for w, d in fails
            if not w["counterfactual"]["v2q"]["line_key"][d]["gate_pass"]
            and not w["counterfactual"]["v2q"]["trades_all"][d]["gate_pass"]
        ]
        out.append(f"    v2q failing walks NOT fixed by restoring the trade line key or all trade attributes: {left}")
    return out


def render(worlds: dict) -> list:
    return (
        control(worlds)
        + classification(worlds)
        + deal_level(worlds)
        + persistent(worlds)
        + orphans(worlds)
        + counterfactual(worlds)
    )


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

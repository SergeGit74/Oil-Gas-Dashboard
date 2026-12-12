"""Aggregate the Phase 3E world files (phase3e_report) into the text the results file quotes.
Usage: python -m deal_finance.evaluation.phase3e_summary --dir DIR [--text FILE]
Groups: NEW fresh seeds 41-43 (the acceptance rules are evaluated here, run once), dev seeds 11-14, exploration 20260101."""

# ruff: noqa: E501  (report text lines)
from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from deal_finance.settings import load_yaml

FRESH, DEV, EXPL = (41, 42, 43), (11, 12, 13, 14), (20260101,)
PROFILES = (("realistic_rates", "realistic"), ("sample_rates", "stress"))
STATES = ("raw", "v2q", "v3")
DAYS = ("baseline_end", "last_built_day")
GROUPS = (("NEW fresh 41-43", FRESH), ("dev 11-14", DEV), ("exploration 20260101", EXPL))


def load(d) -> dict:
    return {(r["profile"], int(r["seed"])): r for r in (json.loads(p.read_text(encoding="utf-8")) for p in sorted(Path(d).glob("phase3e_*.json")))}


def _rng(xs, nd=3):
    xs = [x for x in xs if x is not None]
    return "n/a" if not xs else f"{min(xs):.{nd}f} to {max(xs):.{nd}f} (median {float(np.median(xs)):.{nd}f}, n={len(xs)})"


def _sum(ws, f):
    return sum(f(w) or 0 for w in ws)


def relink_section(worlds: dict) -> list:
    a = load_yaml("quality.yaml")["lines"]["relink"]["acceptance"]
    out = ["== 1. RE-LINK STAGE (acceptance rules from config, frozen before scoring) =="]
    for label, seeds in GROUPS:
        for scope, profs in (("both profiles pooled", ("realistic_rates", "sample_rates")), ("realistic", ("realistic_rates",)), ("stress", ("sample_rates",))):
            ws = [w for (p, s), w in worlds.items() if p in profs and s in seeds]
            if not ws:
                continue
            sc = [w["relink"]["score"] for w in ws]
            ch, fm = sum(s["changes"] for s in sc), sum(s["changes_false_merge"] for s in sc)
            rt = sum(s["changes_right"] for s in sc)
            ow, ok = sum(s["orphans_with_a_true_line"] for s in sc), sum(s["orphans_with_a_true_line_right"] for s in sc)
            bad = sum(s["orphans_with_a_true_line_in_a_group_with_another_line"] for s in sc)
            lost = {st: sum(w["deal_level"][st]["last_built_day"]["lost"] for w in ws) for st in ("raw", "v2q", "v3")}
            sb, sa = [s["structure_before"] for s in sc], [s["structure_after"] for s in sc]
            line = (
                f"  [{label}, {scope}, {len(ws)} worlds] changes {ch}: right {rt}, false merges {fm} ({fm / ch if ch else 0:.3f}; limit {a['max_false_merge_share_of_changes']}); "
                f"flags {sum(s['flags'] for s in sc)}; orphans with a true line {ow}: re-linked right {ok} ({ok / ow if ow else 0:.2f}; need {a['min_right_share_of_orphans_with_a_line']}), in a group with another line {bad}; "
                f"clean lines split over several keys {sum(s['lines_split_over_several_keys'] for s in sb)} -> {sum(s['lines_split_over_several_keys'] for s in sa)}; "
                f"keys holding several lines {sum(s['keys_holding_several_lines'] for s in sb)} -> {sum(s['keys_holding_several_lines'] for s in sa)}; orphans {sum(s['orphans'] for s in sb)} -> {sum(s['orphans'] for s in sa)}; "
                f"lost deals (last built day) raw {lost['raw']}, v2q {lost['v2q']}, v3 {lost['v3']} (added {lost['v3'] - lost['v2q']}, limit {a['max_added_lost_deals']})"
            )
            if label.startswith("NEW"):
                met = (fm / ch if ch else 0) <= a["max_false_merge_share_of_changes"] and ow and ok / ow >= a["min_right_share_of_orphans_with_a_line"] and lost["v3"] - lost["v2q"] <= a["max_added_lost_deals"]
                line += f".  ACCEPTANCE {'MET' if met else 'NOT MET'}"
            out.append(line)
    return out


def deal_section(worlds: dict) -> list:
    out = ["", "== 2. DEAL-LEVEL ERROR vs the clean world (headline). Share within 0.25 USD/t; lost deals count as not within; errors in USD/t and USD =="]
    for p, pn in PROFILES:
        for label, seeds in GROUPS:
            ws = {s: w for (pp, s), w in worlds.items() if pp == p and s in seeds}
            if not ws:
                continue
            out.append(f"  --- {pn}, {label}: seeds {sorted(ws)} ---")
            for day in DAYS:
                out.append(f"    as-of {day}")
                for st in STATES:
                    d = [w["deal_level"][st][day] for w in ws.values()]
                    out.append(
                        f"      {st:4s} share within {_rng([x['share_within_tolerance'] for x in d], 2)}; margin err median {_rng([x['margin_abs_error_median'] for x in d], 2)}, mean {_rng([x['margin_abs_error_mean'] for x in d], 1)}; "
                        f"P&L err median {_rng([x['pnl_abs_error_median_usd'] / 1e3 if x['pnl_abs_error_median_usd'] is not None else None for x in d], 0)} kUSD, mean {_rng([x['pnl_abs_error_mean_usd'] / 1e6 if x['pnl_abs_error_mean_usd'] is not None else None for x in d], 2)} MUSD; "
                        f"lost {sum(x['lost'] for x in d)} of {sum(x['clean_deals'] for x in d)}, spurious {sum(x['spurious'] for x in d)}"
                    )
                better = sum(1 for w in ws.values() if w["deal_level"]["v3"][day]["share_within_tolerance"] > w["deal_level"]["v2q"][day]["share_within_tolerance"])
                same = sum(1 for w in ws.values() if w["deal_level"]["v3"][day]["share_within_tolerance"] == w["deal_level"]["v2q"][day]["share_within_tolerance"])
                better_raw = sum(1 for w in ws.values() if w["deal_level"]["v3"][day]["share_within_tolerance"] > w["deal_level"]["raw"][day]["share_within_tolerance"])
                out.append(f"      v3 share within tolerance higher than v2q in {better}, equal in {same} of {len(ws)} worlds; higher than raw in {better_raw}")
    return out


def gate_section(worlds: dict) -> list:
    out = ["", "== 3. TERM-0001 GATE (an illustration, not the headline) =="]
    for p, pn in PROFILES:
        for label, seeds in GROUPS:
            ws = {s: w for (pp, s), w in worlds.items() if pp == p and s in seeds}
            if not ws:
                continue
            out.append(f"  --- {pn}, {label} ---")
            for day in DAYS:
                for st in ("clean",) + STATES:
                    bs = [w["states"][st][day] for w in ws.values()]
                    cl = [w["classification"][st][day] for w in ws.values()]
                    fail = [b for b in bs if not b.get("gate_pass")]
                    sb = sum(1 for b in fail if b.get("silent_failure_broad"))
                    sn = sum(1 for b in fail if b.get("silent_failure_narrow"))
                    found = [b["mae"] for b in bs if "mae" in b]
                    out.append(
                        f"    {day:14s} {st:5s} gate {sum(1 for b in bs if b.get('gate_pass'))}/{len(bs)}; not found {cl.count('deal_not_found')}, wrong deal {cl.count('wrong_deal_identified')}, walk wrong {cl.count('walk_wrong')}; "
                        f"MAE {_rng(found, 2)}; silent (of {len(fail)} failing) broad {sb}, narrow {sn}"
                    )
    return out


def total_section(worlds: dict) -> list:
    out = ["", "== 4. TOTAL P&L: state total minus clean total (USD m), summed over the worlds of the group; per cause: the same after undoing ONE kind of damage =="]
    causes = ("as_is", "line_key", "trade_deal_id", "trade_values", "erp_deal_id", "erp_amount", "invoices", "everything")
    for p, pn in PROFILES:
        for label, seeds in GROUPS:
            ws = [w for (pp, s), w in worlds.items() if pp == p and s in seeds]
            if not ws:
                continue
            for day in ("last_built_day",):
                out.append(f"  --- {pn}, {label}, {day}, {len(ws)} worlds; clean total {sum(w['total_pnl']['v3']['as_is'][day]['clean_total_usd'] for w in ws) / 1e6:,.0f} ---")
                for st in STATES:
                    cells = []
                    for c in causes:
                        e = [w["total_pnl"][st][c][day]["error_usd"] for w in ws]
                        a0 = [abs(w["total_pnl"][st]["as_is"][day]["error_usd"]) for w in ws]
                        toward = sum(1 for x, y in zip(e, a0) if abs(x) < y) if c != "as_is" else 0
                        cells.append(f"{c} {sum(e) / 1e6:,.0f}" + (f" ({toward}/{len(ws)} closer)" if c != "as_is" else ""))
                    out.append(f"    {st:4s} " + "; ".join(cells))
                out.append(
                    f"    total moves toward the clean total after the re-link (|error| v3 < v2q): {sum(1 for w in ws if abs(w['total_pnl']['v3']['as_is'][day]['error_usd']) < abs(w['total_pnl']['v2q']['as_is'][day]['error_usd']))} of {len(ws)} worlds; "
                    f"summed |error| v2q {sum(abs(w['total_pnl']['v2q']['as_is'][day]['error_usd']) for w in ws) / 1e6:,.0f}, v3 {sum(abs(w['total_pnl']['v3']['as_is'][day]['error_usd']) for w in ws) / 1e6:,.0f}, raw {sum(abs(w['total_pnl']['raw']['as_is'][day]['error_usd']) for w in ws) / 1e6:,.0f}"
                )
    return out


def erp_section(worlds: dict) -> list:
    out = ["", "== 5. ERP POSTINGS WITHOUT A DEAL (usable, recorded by the as-of day) and whether a link exists =="]
    for p, pn in PROFILES:
        ws = [w for (pp, s), w in worlds.items() if pp == p]
        for day in DAYS:
            for st in ("raw", "v2q", "v3"):
                e = [w["erp_without_deal"][st][day] for w in ws]
                out.append(
                    f"  {pn:9s} {day:14s} {st:4s} postings {sum(x['postings'] for x in e)}; without a deal {sum(x['without_deal'] for x in e)}; "
                    f"with any link {sum(x['with_any_link'] for x in e)}, with an auto link {sum(x['with_auto_link'] for x in e)}, whose linked partner carries the true deal {sum(x['link_partner_deal_is_true_deal'] for x in e)}"
                )
    return out


def stuck_section(worlds: dict) -> list:
    out = ["", "== 6. WALKS THAT FAIL THE GATE WITH EVERYTHING RESTORED (true deal; the clean world's own values for trade line keys, deal ids, quantities, prices, invoices, ERP) =="]
    for (p, s), w in sorted(worlds.items()):
        for st in CFS:
            for day in DAYS:
                r = w["total_pnl"][st]["everything"][day]
                if not r.get("gate_pass"):
                    c = r.get("components")
                    out.append(f"  {p} {s} {st} {day}: components {None if not c else {k: round(v, 2) for k, v in c.items()}}; quantity conflict {r.get('quantity_conflict')}")
    return out


CFS = ("raw", "v2q", "v3")


def render(worlds: dict) -> list:
    return relink_section(worlds) + deal_section(worlds) + gate_section(worlds) + total_section(worlds) + erp_section(worlds) + stuck_section(worlds)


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

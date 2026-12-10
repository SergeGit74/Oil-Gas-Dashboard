"""Aggregate the per-world 3e results into ranges (min to max over the CLEAN seeds 11, 12, 13, 14) with seed 20260101 (the
exploration world) shown
SEPARATELY, and the POOLED counts behind every rate. Text output for the docs section and a JSON summary."""

from __future__ import annotations

import json
from pathlib import Path

CLEAN = (11, 12, 13, 14)
EXPLORATION = 20260101
TYPES = ("L3", "L4", "L6", "L1")
DAYS = ("baseline_end", "last_built_day")


def load(out: Path) -> dict:
    worlds = {}
    for p in sorted(Path(out).glob("cp3e_*.json")):
        if p.name.startswith(("cp3e_scans_", "cp3e_long_")):
            continue                       # other jobs share the seed and profile: they are not scoring worlds
        r = json.loads(p.read_text(encoding="utf-8"))
        worlds[(r["profile"], int(r["seed"]))] = r
    return worlds


def _span(vals):
    v = [x for x in vals if x is not None]
    return (min(v), max(v)) if v else None


def _fmt_span(s, nd=3):
    return "n/a" if s is None else (f"{s[0]:.{nd}f}" if s[0] == s[1] else f"{s[0]:.{nd}f} to {s[1]:.{nd}f}")


def _pool(items):
    n = sum(x[1] for x in items)
    k = sum(x[0] for x in items)
    return k, n, (round(k / n, 4) if n else None)


def _get(world, *path):
    cur = world
    for p in path:
        cur = cur[p]
    return cur


def render(worlds: dict) -> list:
    out = []
    for profile in ("realistic_rates", "sample_rates"):
        ws = {s: w for (pr, s), w in worlds.items() if pr == profile}
        clean = [ws[s] for s in CLEAN if s in ws]
        expl = ws.get(EXPLORATION)
        if not clean:
            continue
        out += [
            "",
            f"##### {profile}: clean seeds {[s for s in CLEAN if s in ws]} (min to max, pooled "
            f"counts), exploration seed {EXPLORATION} shown separately",
        ]
        for day in DAYS:
            out.append(f"  --- as-of {day} ({clean[0]['as_of_days'][day]}) ---")
            cov = [w["headline"]["links"][day]["l4_coverage"] for w in clean]
            k, n, r = _pool([(c["line_has_an_erp_posting_asof"], c["true_payment_line_pairs"]) for c in cov])
            out.append(
                f"  composed L4 truth: {k} of {n} true payment-to-line pairs reach an ERP posting ({r}); per seed "
                f"{[(c['line_has_an_erp_posting_asof'], c['true_payment_line_pairs']) for c in cov]}"
            )
            for t in TYPES:
                rows = [w["headline"]["links"][day][t] for w in clean]
                for key, label in (("auto", "AUTO"), ("auto_review", "AUTO+REVIEW")):
                    ps = _span([x[key]["precision"] for x in rows])
                    k, n, r = _pool([(x[key]["true"], x[key]["n"]) for x in rows])
                    ex = ""
                    if expl:
                        e = expl["headline"]["links"][day][t][key]
                        ex = f" | 20260101: {e['true']}/{e['n']} = {e['precision']}"
                    out.append(f"  {t} precision {label:12s} {_fmt_span(ps)}  (pooled {k}/{n} = {r}){ex}")
                for key, label in (("recall_auto", "AUTO"), ("recall_auto_review", "AUTO+REVIEW")):
                    rs = _span([x[key]["rate"] for x in rows])
                    k, n, r = _pool([(x[key]["found"], x[key]["of"]) for x in rows])
                    ex = ""
                    if expl:
                        e = expl["headline"]["links"][day][t][key]
                        ex = f" | 20260101: {e['found']}/{e['of']} = {e['rate']}"
                    out.append(f"  {t} recall    {label:12s} {_fmt_span(rs)}  (pooled {k}/{n} = {r}){ex}")
        # diagnostic probability bands, last built day, pooled
        out.append(
            "  --- observed precision per diagnostic-probability band (last built day, pooled over "
            "clean seeds; n pairs, true pairs) ---"
        )
        for t in TYPES:
            agg = {}
            for w in clean:
                for band, ests in w["headline"]["links"]["last_built_day"][t]["by_probability"].items():
                    for est, v in ests.items():
                        a = agg.setdefault((band, est), [0, 0])
                        a[0] += v["n"]
                        a[1] += v["true"]
            out.append(
                f"  {t}: "
                + "; ".join(f"{b} [{e}] {k}/{n}" + (f" = {k / n:.3f}" if n else "") for (b, e), (n, k) in sorted(agg.items()))
            )
        # splits, unexplained
        sp = [w["headline"]["links"]["last_built_day"]["L4"]["splits"] for w in clean]
        out.append(
            f"  L4 split parts: engine {sum(s['engine_split_parts'] for s in sp)}, share matches "
            f"truth {sum(s['share_matches_truth'] for s in sp)}, "
            f"true split parts {sum(s['true_split_parts'] for s in sp)}"
        )
        for t in ("L4", "L6"):
            cause = {}
            tot = 0
            for w in clean:
                u = w["headline"]["links"]["last_built_day"][t]["unexplained"]
                tot += u["n"]
                for c, v in u["by_cause"].items():
                    cause[c] = cause.get(c, 0) + v
            out.append(
                f"  {t} unexplained (unlinked) records, last built day, pooled: {tot} = "
                f"{dict(sorted(cause.items(), key=lambda kv: -kv[1]))}"
            )
        # veto
        out.append("  --- the id veto, pooled over clean seeds, by mode (inside / outside the veto's reach) ---")
        for mode, getter in (
            ("positive (headline)", lambda w: w["headline"]["veto"]),
            ("strict", lambda w: w["veto_strict"]),
            ("off (checkpoint 2)", lambda w: w["veto_off"]),
        ):
            for zone in ("inside", "outside"):
                counts, pat = {}, {}
                for w in clean:
                    z = getter(w)[zone]
                    for k_, v in z["counts"].items():
                        counts[k_] = counts.get(k_, 0) + v
                    for k_, v in z["wrong_by_pattern"].items():
                        pat[k_] = pat.get(k_, 0) + v
                per_seed_wrong = [
                    sum(v for k_, v in getter(w)[zone]["counts"].items() if "wrong" in k_ and "wrongly" not in k_) for w in clean
                ]
                out.append(
                    f"  {mode:20s} {zone:7s} {counts}  wrong repairs by pattern {pat}  | wrong-repair "
                    f"count per seed {per_seed_wrong}"
                )
        # deal ids
        d = [w["headline"]["deal_ids"] for w in clean]
        k, n, r = _pool([(x["derived"]["right"], x["derived"]["n"]) for x in d])
        conf = {}
        for x in d:
            for k_, v in x["conflicts_flagged"]["by_truth"].items():
                conf[k_] = conf.get(k_, 0) + v
        pk, pn, pr = _pool([(x["review_proposals"]["right"], x["review_proposals"]["n"]) for x in d])
        out.append(
            f"  deal ids from links: derived right {k}/{n} = {r}; conflicts flagged "
            f"{sum(x['conflicts_flagged']['n'] for x in d)} by truth {conf}; "
            f"review proposals right {pk}/{pn} = {pr}"
        )
        # inheritance, names
        inh = [w["headline"]["inheritance"]["duplicates_of_linked_records"] for w in clean]
        k, n, r = _pool([(x["with_an_inherited_link"], x["n"]) for x in inh])
        out.append(f"  duplicates of linked records with an inherited link: {k}/{n} = {r}")
        for t in TYPES:
            k, n, r = _pool(
                [(w["headline"]["inheritance"][t]["true"], w["headline"]["inheritance"][t]["record_pairs"]) for w in clean]
            )
            out.append(f"    inherited {t} record pairs true: {k}/{n}" + (f" = {r}" if n else ""))
        nm = [w["headline"]["names"] for w in clean]
        out.append(
            f"  names: {sum(x['items'] for x in nm)} items, {sum(x['distinct_strings'] for x in nm)} "
            f"distinct strings; share of items whose string returns on "
            f"another day: {_fmt_span(_span([x['share_of_items'] for x in nm]))} (per seed)"
        )
        # ablations: same-seed FX upper bound, cap 40
        out.append(
            "  --- the labelled UPPER BOUND (the generator's own FX table) against the HEADLINE "
            "(independent FX), last built day, per type ---"
        )
        for t in TYPES:
            h = _span([w["headline"]["links"]["last_built_day"][t]["auto"]["precision"] for w in clean])
            u = _span([w["upper_bound_same_seed_fx"]["links"]["last_built_day"][t]["auto"]["precision"] for w in clean])
            hr = _span([w["headline"]["links"]["last_built_day"][t]["recall_auto"]["rate"] for w in clean])
            ur = _span([w["upper_bound_same_seed_fx"]["links"]["last_built_day"][t]["recall_auto"]["rate"] for w in clean])
            out.append(
                f"  {t}: AUTO precision headline {_fmt_span(h)} vs upper bound {_fmt_span(u)}; AUTO "
                f"recall headline {_fmt_span(hr)} vs upper bound {_fmt_span(ur)}"
            )
        out.append("  --- cap 20 (frozen) against the cap 40 what-if, last built day ---")
        for t in ("L4", "L6"):
            a = [w["headline"]["links"]["last_built_day"][t] for w in clean]
            b = [w["whatif_cap_40"]["links"]["last_built_day"][t] for w in clean]
            out.append(
                f"  {t}: AUTO n {[x['auto']['n'] for x in a]} -> {[x['auto']['n'] for x in b]}; AUTO "
                f"precision {_fmt_span(_span([x['auto']['precision'] for x in a]))} "
                f"-> {_fmt_span(_span([x['auto']['precision'] for x in b]))}; recall "
                f"{[x['recall_auto']['rate'] for x in a]} -> {[x['recall_auto']['rate'] for x in b]}; "
                f"unexplained {[x['unexplained']['n'] for x in a]} -> {[x['unexplained']['n'] for x in b]}; cap hits "
                f"{[w['headline']['run']['linkage'][t].get('cap_hits') for w in clean]} -> "
                f"{[w['whatif_cap_40']['run']['linkage'][t].get('cap_hits') for w in clean]}"
            )
        out.append(
            f"  seconds per world: {[w['seconds_total'] for w in clean]}; headline run "
            f"{[w['headline']['run']['seconds'] for w in clean]}"
        )
    return out


def main(argv=None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="Aggregate the 3e per-world results")
    ap.add_argument("--dir", required=True)
    ap.add_argument("--text", default=None)
    a = ap.parse_args(argv)
    lines = render(load(Path(a.dir)))
    text = "\n".join(lines)
    if a.text:
        Path(a.text).write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

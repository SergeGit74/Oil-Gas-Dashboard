"""Aggregate the per-world Phase 3 results: ranges over the clean seeds 11 to 14 per profile, seed 20260101 separate, with the
counts behind every rate."""

from __future__ import annotations

import json
from pathlib import Path

CLEAN = (11, 12, 13, 14)
DAYS = ("baseline_end", "last_built_day")


def load(d) -> dict:
    return {
        (r["profile"], int(r["seed"])): r
        for r in (json.loads(p.read_text(encoding="utf-8")) for p in sorted(Path(d).glob("phase3_*.json")))
    }


def _rate(k, n):
    return None if not n else round(k / n, 4)


def render(worlds: dict) -> list:
    out = []
    for profile in ("realistic_rates", "sample_rates"):
        ws = {s: w for (p, s), w in worlds.items() if p == profile}
        clean = [ws[s] for s in CLEAN if s in ws]
        if not clean:
            continue
        label = f"{profile}{' (stress)' if profile == 'sample_rates' else ''}"
        out += ["", f"##### {label}: clean seeds {[s for s in CLEAN if s in ws]}; seed 20260101 separate"]
        for day in DAYS:
            out.append(f"  --- as-of {day} ---")
            for name in ("auto", "auto_review"):
                for kind, num, den in (("precision", "true", "n"), ("recall", "found", "of")):
                    vals = [w["l2a"][day]["scores"][name] for w in clean]
                    k, n = sum(v[num] for v in vals), sum(v[den] for v in vals)
                    rs = [v[kind] for v in vals if v[kind] is not None]
                    ex = ws.get(20260101)
                    exs = ""
                    if ex:
                        e = ex["l2a"][day]["scores"][name]
                        exs = f" | 20260101: {e[num]}/{e[den]} = {e[kind]}"
                    out.append(f"  L2a {kind:9s} {name:11s} {min(rs):.3f} to {max(rs):.3f} (pooled {k}/{n} = {_rate(k, n)}){exs}")
            gates = [(s, ws[s]["bridge"][day]) for s in ws]
            passed = [s for s, b in gates if b.get("gate_pass")]
            out.append(f"  TERM-0001 gate: passes on {len(passed)} of {len(gates)} worlds {passed}")
            for s, b in gates:
                if not b.get("gate_pass"):
                    out.append(
                        f"     seed {s}: FAIL: "
                        + "; ".join(b.get("causes", []))
                        + f" (entry {b.get('entry_netback')}, final {b.get('final_netback')})"
                    )
            lay = {}
            for w in clean:
                for r in w["recon"][day]["layers"]:
                    a = lay.setdefault(
                        r["layer"], {"population": 0, "matched": 0, "pending": 0, "open": 0, "repeated": 0, "fan_out": 0}
                    )
                    a["population"] += r["population"]
                    a["matched"] += r["matched"]
                    a["pending"] += r["pending"]
                    a["open"] += r["open"]
                    a["repeated"] += r["repeated_pairs_dropped"]
                    a["fan_out"] += r["fan_out_one_to_one"]
            for layer, a in lay.items():
                out.append(
                    f"  layer {layer:15s} population {a['population']}: matched {a['matched']} "
                    f"({_rate(a['matched'], a['population'])}), pending {a['pending']}, open {a['open']}, "
                    f"repeated pairs dropped {a['repeated']}, fan-out {a['fan_out']}"
                )
            gl = [w["recon_to_gl"][day] for w in clean]
            out.append(
                "  recon_to_gl: difference USD "
                + ", ".join(f"{g['difference']:.3g}" for g in gl)
                + " | items sum equals difference in every world: "
                + str(all(abs(g["items_sum"] - g["difference"]) < 1e-3 * max(1, abs(g["difference"])) for g in gl))
            )
        q = [len(w["quarantined_rows"]) for w in clean]
        out.append(f"  quarantined rows per world (implausible values): {q}")
        out.append(
            "  as-of snapshot reproduced on later data: "
            + str([w["asof_regression"]["reproduced_on_later_data"] for w in clean])
            + " | leaks: "
            + str([bool(w["leakage"][d]["leaks"]) for w in clean for d in DAYS])
        )
        out.append("  seconds per world: " + str([w["seconds"] for w in clean]))
    return out


def main(argv=None) -> int:
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    ap.add_argument("--text", default=None)
    ap.add_argument("--p3b", action="store_true")
    a = ap.parse_args(argv)
    worlds = load(a.dir)
    text = "\n".join(render_3b(worlds) if a.p3b else render(worlds))
    if a.text:
        Path(a.text).write_text(text, encoding="utf-8")
    print(text)
    return 0




# ------------------------------------------------------------------ Phase 3B: the gate on repaired data (clean and fresh seeds),
# silent failures, GL causes, allocation shift
FRESH = (21, 22, 23)


def render_3b(worlds: dict) -> list:
    out = []
    for profile in ("realistic_rates", "sample_rates"):
        ws = {s: w for (p, s), w in worlds.items() if p == profile}
        if not ws:
            continue
        label = f"{profile}{' (stress)' if profile == 'sample_rates' else ''}"
        out += ["", f"##### {label}"]
        groups = (("clean seeds 11-14", CLEAN), ("FRESH seeds 21-23", FRESH), ("exploration 20260101", (20260101,)))
        for day in DAYS:
            out.append(f"  --- gate as-of {day} ---")
            for gname, seeds in groups:
                bs = [(s, ws[s]["bridge"][day]) for s in seeds if s in ws]
                if not bs:
                    continue
                passed = [s for s, b in bs if b.get("gate_pass")]
                fail = [(s, b) for s, b in bs if not b.get("gate_pass")]
                silent = [s for s, b in fail if b.get("silent_failure")]
                out.append(
                    f"  {gname}: passes {len(passed)} of {len(bs)} {passed}; failing {len(fail)}, "
                    f"carrying a flag {len(fail) - len(silent)}, SILENT {len(silent)} {silent}"
                )
                for s, b in fail:
                    out.append(
                        f"      seed {s}: " + "; ".join(b.get("flags", [])) if b.get("flags") else f"      seed {s}: NO FLAG"
                    )
        out.append("  --- recon_to_gl unexplained share of the gross difference (threshold 0.10), last built day ---")
        for gname, seeds in groups:
            sh = [(s, ws[s]["recon_to_gl"]["last_built_day"]) for s in seeds if s in ws]
            if sh:
                out.append(
                    f"  {gname}: "
                    + ", ".join(f"{s}: {g['unexplained_share']:.3f}" + (" ok" if g["dashboard_allowed"] else "") for s, g in sh)
                )
        pooled = {}
        for s in CLEAN:
            if s in ws:
                for it in ws[s]["recon_to_gl"]["last_built_day"]["items"]:
                    a = pooled.setdefault(it["item"], [0.0, 0])
                    a[0] += it["amount_usd"]
                    a[1] += it["count"]
        gross = sum(abs(v[0]) for v in pooled.values())
        out.append(
            "  causes pooled over clean seeds (USD million, count, share of gross): "
            + "; ".join(
                f"{k} {v[0] / 1e6:.0f}M n={v[1]} {abs(v[0]) / gross:.1%}"
                for k, v in sorted(pooled.items(), key=lambda kv: -abs(kv[1][0]))
            )
        )
        pairs = differ = 0
        for s, w in ws.items():
            a = w.get("allocation_shift", {}).get("last_built_day")
            if not a:
                continue
            v1 = {(x["deal_id"], x["lot"]): x["amount"] for x in a["walk"]["v1"]}
            v2 = {(x["deal_id"], x["lot"]): x["amount"] for x in a["walk"]["v2"]}
            pairs += len(a["pairs"])
            differ += sum(1 for k in v1 if abs(v1[k] - v2.get(k, 0.0)) > 0.01)
        out.append(f"  reallocation pairs seen {pairs}; lots whose share differs between v1 and v2: {differ}")
    return out


if __name__ == "__main__":
    raise SystemExit(main())

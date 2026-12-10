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
    a = ap.parse_args(argv)
    text = "\n".join(render(load(a.dir)))
    if a.text:
        Path(a.text).write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

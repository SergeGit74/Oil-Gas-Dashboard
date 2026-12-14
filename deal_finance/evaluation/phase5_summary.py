"""Aggregate the Phase 5 world files into the text the results file quotes: per type, pooled over the worlds of a profile, with COUNTS (found of planted) next to every ratio and the verdict against the frozen
acceptance numbers. Usage: python -m deal_finance.evaluation.phase5_summary --dir DIR [--text FILE]"""

# ruff: noqa: E501
from __future__ import annotations

import json
from pathlib import Path

from deal_finance.settings import load_yaml


def load(d) -> list:
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(Path(d).glob("phase5_*_*.json")) if "inject" not in p.name and "diag" not in p.name]


def pool(ws: list, key: str, typ: str) -> dict:
    out = {"planted": 0, "found": 0, "flags": 0, "true_flags": 0, "damaged": 0, "planted_usd": 0.0, "captured_usd": 0.0}
    for w in ws:
        v = w[key][typ]
        out["planted"] += v["planted"]
        out["found"] += v["found"]
        out["flags"] += v["flags"]
        out["true_flags"] += v["true_flags"]
        out["damaged"] += v.get("unplanted_flags_on_a_damaged_deal_id_cell", 0)
        out["planted_usd"] += v["planted_usd"]
        out["captured_usd"] += v["captured_usd"]
    return out


def _r(a, b):
    return f"{a}/{b}={a / b:.2f}" if b else f"{a}/0=n/a"


def ok(x, lim, op=">="):
    return "n/a" if x is None else ("MET" if (x >= lim if op == ">=" else x <= lim) else "NOT MET")


def render(worlds: list) -> list:
    cfg = load_yaml("anomaly.yaml")
    a1, a4 = cfg["acceptance"], cfg["acceptance_r4_r8"]
    out = []
    for prof, label in (("realistic_rates", "REALISTIC (the rules)"), ("sample_rates", "STRESS (reported, not a rule)")):
        ws = [w for w in worlds if w["world"]["profile"] == prof]
        if not ws:
            continue
        out.append(f"===== {label}: worlds {[w['world']['seed'] for w in ws]}; cleaned state, pooled; (clean-world state in brackets) =====")
        for w in ws:
            out.append(f"  world {w['world']['seed']}: flags {w['flags_total']} (clean world {w['clean_flags_total']}), by priority {w['by_priority']}, multi-method {w['multi_method']}, {w['seconds']} s")
        # R1
        r1 = {"still_wrong": sum(w["r1"]["still_wrong"] for w in ws), "found": sum(w["r1"]["found"] for w in ws), "flags": sum(w["r1"]["flags"] for w in ws), "false": sum(w["r1"]["false_flags"] for w in ws), "all": sum(w["r1"]["all_slip_cells"] for w in ws)}
        rec = r1["found"] / r1["still_wrong"] if r1["still_wrong"] else None
        fs = r1["false"] / r1["flags"] if r1["flags"] else 0.0
        out.append(f"  R1 x1000: slips still wrong in the cleaned invoice and ERP amounts {r1['still_wrong']} (of {r1['all']} slip cells in all tables); found {_r(r1['found'], r1['still_wrong'])} [{ok(rec, a1['R1_x1000']['recall_min'])} at >= {a1['R1_x1000']['recall_min']}]; flags {r1['flags']}, false {_r(r1['false'], r1['flags'])} [{ok(fs, a1['R1_x1000']['false_flag_share_max'], '<=')} at <= {a1['R1_x1000']['false_flag_share_max']}]")
        tot_p = tot_c = tot_pn = tot_cn = 0.0
        for typ, acc in (("invoice_amount_vs_qty_rate", a1["R2_amount_vs_qty_rate"]), ("invoice_rate_vs_contract", a1["R3_rate_vs_contract"]), ("wrong_deal", None), ("wrong_period", a4["R5_wrong_period"]),
                         ("duplicate_invoice", a4["R6_duplicates"]), ("net_zero_reallocation", a4["R7_reallocation"]), ("related_party_off_market", a4["R8_related_party"])):
            p, c = pool(ws, "types", typ), pool(ws, "types_clean_world", typ)
            pr = p["true_flags"] / p["flags"] if p["flags"] else None
            rc = p["found"] / p["planted"] if p["planted"] else None
            line = f"  {typ:28s} planted {p['planted']:5d}: found {_r(p['found'], p['planted'])}; flags {p['flags']}, true {_r(p['true_flags'], p['flags'])}; USD {p['captured_usd']:,.0f} of {p['planted_usd']:,.0f}"
            line += f"  [clean world: found {_r(c['found'], c['planted'])}, precision {_r(c['true_flags'], c['flags'])}]"
            if typ == "wrong_deal":
                exp = (p["true_flags"] + p["damaged"]) / p["flags"] if p["flags"] else None
                line += f"; unplanted flags on a damaged deal-id cell {p['damaged']}: explained {_r(p['true_flags'] + p['damaged'], p['flags'])} [{ok(rc, a4['R4_wrong_deal']['recall_min'])} recall >= {a4['R4_wrong_deal']['recall_min']}; {ok(exp, a4['R4_wrong_deal']['explained_precision_min'])} explained precision >= {a4['R4_wrong_deal']['explained_precision_min']}]"
            else:
                line += f"  [recall {ok(rc, acc['recall_min'])} >= {acc['recall_min']}; precision {ok(pr, acc['precision_min'])} >= {acc['precision_min']}]"
            out.append(line)
            tot_p += p["planted_usd"]
            tot_c += p["captured_usd"]
            if typ != "related_party_off_market":
                tot_pn += p["planted_usd"]
                tot_cn += p["captured_usd"]
        out.append(f"  planted USD impact captured: with R8 {tot_c:,.0f} of {tot_p:,.0f} = {tot_c / tot_p:.2f} [{ok(tot_c / tot_p, a4['impact_captured_min'])}]; without R8 {tot_cn:,.0f} of {tot_pn:,.0f} = {tot_cn / tot_pn:.2f} [{ok(tot_cn / tot_pn, a4['impact_captured_min'])}]")
        out.append("  flags by type (all worlds): " + "; ".join(f"{k} {sum(w['flags_by_type'].get(k, 0) for w in ws)}" for k in sorted({k for w in ws for k in w["flags_by_type"]})))
    return out


def inject_section(d) -> list:
    out = ["===== R9 injection harness: recall of cases the author designed, NOT a performance claim ====="]
    for p in sorted(Path(d).glob("phase5_inject_*.json")):
        r = json.loads(p.read_text(encoding="utf-8"))
        out.append(f"  {r['world']['profile']} {r['world']['seed']}: natural flags {r['natural_flags']}; " + "; ".join(f"{k} {v['flagged']}/{v['injected']} (available {v['available_cases']})" for k, v in r["cases"].items()))
    return out


def diag_section(d) -> list:
    out = ["===== 4a diagnostic: deal-level MEAN margin error (USD/t) with 4a off / on / on with R1-flagged ERP postings withheld (and off with them withheld); the switch stays OFF ====="]
    for p in sorted(Path(d).glob("phase5_diag4a_*.json")):
        r = json.loads(p.read_text(encoding="utf-8"))
        for day, v in r["days"].items():
            out.append(f"  {r['profile']} {r['seed']} {day}: off {v['switch_off']['margin_err_mean']:.1f}, on {v['switch_on']['margin_err_mean']:.1f}, on+withheld {v['switch_on_withheld']['margin_err_mean']:.1f}, off+withheld {v['switch_off_withheld']['margin_err_mean']:.1f}; "
                       f"share within {v['switch_off']['share_within']:.3f} / {v['switch_on']['share_within']:.3f} / {v['switch_on_withheld']['share_within']:.3f}; ERP flags withheld {v['r1_erp_flags']}")
    return out


def main(argv=None) -> int:
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    ap.add_argument("--diag", default=None)
    ap.add_argument("--text", default=None)
    a = ap.parse_args(argv)
    text = "\n".join(render(load(a.dir)) + inject_section(a.dir) + (diag_section(a.diag) if a.diag else []))
    if a.text:
        Path(a.text).write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

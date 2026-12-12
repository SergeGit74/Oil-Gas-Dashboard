"""Phase 3E: the line re-linking stage, scored. One world, four data states, the deal-level error against the clean world, the TERM-0001 walk,
the total P&L error split by cause, and the ERP postings without a deal. Evaluation code (reads the truth stores).

States:  clean (the control, phase3d_report)  raw (checkpoint 1 rules only)  v2q (the Phase 3C default: no re-link)  v3 (v2q + the re-link stage,
the stage forced ON here so the acceptance rules can be scored while the config default is still off).
Usage: python -m deal_finance.evaluation.phase3e_report --profile realistic_rates --seed 41 --out DIR"""

# ruff: noqa: E501  (report text lines)
from __future__ import annotations

import argparse
import copy
import json
import shutil
import time
from pathlib import Path

import numpy as np
import pandas as pd

from deal_finance.assumptions import market_assumptions as ma
from deal_finance.evaluation.link_report import HEADLINE_STAGES, build_world
from deal_finance.evaluation.phase3_report import _bridge
from deal_finance.evaluation.phase3c_report import _derive_line_key, _walks, _write_state
from deal_finance.evaluation.phase3d_report import (
    COMPONENTS,
    _restore,
    _true_deal,
    classify_walk,
    deal_level,
    deal_table,
    fidelity,
    orphan_stats,
    restore_clean,
)
from deal_finance.evaluation.relink_eval import score_relink
from deal_finance.pnl.canonical import Canonical, load_clean
from deal_finance.quality.deals import Profiles
from deal_finance.quality.lines import relink_lines, repair_deal_ids, repair_scale
from deal_finance.quality.run import quality_config, run_quality
from deal_finance.settings import load_yaml

CF_STATES = ("raw", "v2q", "v3")
CAUSES = {
    "line_key": {"trades": ["trade_line_key"]},
    "trade_deal_id": {"trades": ["deal_id"]},
    "trade_values": {"trades": ["quantity_mt", "price_usd_mt"]},
    "erp_deal_id": {"erp": ["deal_id"]},
    "erp_amount": {"erp": ["amount"]},
    "invoices": {"invoices": ["deal_id", "amount_usd", "quantity", "rate", "contract_rate"]},
    "everything": {
        "trades": ["trade_line_key", "deal_id", "quantity_mt", "price_usd_mt"],
        "erp": ["deal_id", "amount"],
        "invoices": ["deal_id", "amount_usd", "quantity", "rate", "contract_rate"],
    },
}


def erp_without_deal(f: dict, links: pd.DataFrame, clean_erp: pd.DataFrame, day) -> dict:
    """ERP postings (usable, recorded on or before the as-of day) with no deal id, and whether a link of any kind exists for them (linkage output of
    the same state), and whether the linked partner's deal id equals the true one (evaluation side: clean ERP)."""
    e = f["erp"]
    e = e[e["dq_use"] & (e["recorded_at"] <= day)]
    blank = e[e["deal_id"].astype(str) == ""]
    out = {"postings": int(len(e)), "without_deal": int(len(blank))}
    if not len(blank):
        return {**out, "with_any_link": 0, "with_auto_link": 0, "link_partner_deal_is_true_deal": 0}
    ids = set(blank["source_id"])
    lk = links[links["right_source_id"].isin(ids) | links["left_source_id"].isin(ids)] if len(links) else links
    any_link = set(lk["right_source_id"]) | set(lk["left_source_id"]) if len(lk) else set()
    auto = lk[lk["band"] == "auto"] if len(lk) else lk
    auto_ids = (set(auto["right_source_id"]) | set(auto["left_source_id"])) if len(auto) else set()
    c = clean_erp.drop_duplicates("source_id").set_index("source_id")["deal_id"]
    allrows = pd.concat([f["trades"][["source_id", "deal_id"]], f["invoices"][["source_id", "deal_id"]]]).set_index("source_id")[
        "deal_id"
    ]
    good = 0
    for sid in ids & auto_ids:
        part = [
            p
            for p in set(lk[lk["right_source_id"] == sid]["left_source_id"])
            | set(lk[lk["left_source_id"] == sid]["right_source_id"])
            if p in allrows.index
        ]
        good += int(any(allrows[p] == c.get(sid) for p in part))
    return {
        **out,
        "with_any_link": len(ids & any_link),
        "with_auto_link": len(ids & auto_ids),
        "link_partner_deal_is_true_deal": good,
    }


def total_pnl_causes(f, clean_f, clean_tabs, true_deal, days, fx, want, cfg, queue_df) -> dict:
    """The summed P&L of the state against the clean total, with ONE kind of damage undone at a time (evaluation side). `moves_toward_clean` is the
    shrink of the absolute total error. The walk on the true deal is scored in the same variants (gate, components)."""
    out = {}
    for v, spec in {"as_is": {}, **CAUSES}.items():
        g = dict(f)
        for table, cols in spec.items():
            g[table] = _restore(f[table], clean_f[table], cols)
        can = Canonical(g)
        out[v] = {}
        for label, day in days:
            tab = deal_table(can, day, fx)
            tot, ctot = float(tab["gross_margin"].sum()), float(clean_tabs[label]["gross_margin"].sum())
            rec = {"total_pnl_usd": tot, "clean_total_usd": ctot, "error_usd": tot - ctot}
            if true_deal:
                b = _bridge(can, g, queue_df, day, fx, want, cfg, deal_id=true_deal)
                comps = b.get("components")
                rec["gate_pass"] = bool(b.get("gate_pass"))
                rec["components"] = {k: float(comps[k]) for k in COMPONENTS} if comps else None
                rec["quantity_conflict"] = bool(b.get("quantity_conflict"))
            out[v][label] = rec
    return out


def phase3e_world(profile: str, seed: int, out: Path, keep: bool = False) -> dict:
    t0 = time.time()
    work = out / f"p3e_{profile}_{seed}"
    eng, d_base, d_last, gen, indep = build_world(profile, seed, work)
    fx = ma.fx_table(gen["valid_date"].min(), gen["valid_date"].max(), gen["valid_date"].min(), 7)
    bcfg = load_yaml("pnl.yaml")["bridge"]
    tol = float(bcfg["residual_tolerance_usd_mt"])
    fields = load_yaml("pnl.yaml")["silent_failure"]["narrow_flag_fields"]
    planted = load_yaml("synth_spec.yaml")["scenarios"]["TERM-0001"]["planted_margin_impact_usd_mt"]
    want = {
        "price": planted["price_pricing_period"],
        "fx": planted["fx"],
        "freight": planted["freight_provisional_to_actual"],
        "demurrage": planted["late_demurrage"],
        "reallocation": planted["cost_reallocation"],
        "other": 0.0,
    }
    true_deal = _true_deal(eng.root)
    days = (("baseline_end", d_base), ("last_built_day", d_last))
    res = {
        "profile": profile,
        "seed": seed,
        "true_deal": true_deal,
        "as_of": {k: str(v) for k, v in days},
        "states": {},
        "true_walks": {},
        "deal_level": {},
        "classification": {},
        "orphans": {},
        "total_pnl": {},
        "erp_without_deal": {},
    }
    clean_tabs, clean_f, deal_rows = {}, {}, []

    def analyse(name, std_dir, ledger_rows):
        f = load_clean(std_dir)
        if name == "clean":
            clean_f.update({k: f[k] for k in ("trades", "invoices", "erp")})
        can = Canonical(f)
        queue_df = pd.read_parquet(std_dir / "review_queue.parquet")
        res["states"][name] = _walks(f, can, queue_df, ledger_rows, days, fx, want, bcfg, fields)
        tw = {}
        for label, day in days:
            b = _bridge(can, f, queue_df, day, fx, want, bcfg, deal_id=true_deal) if true_deal else {}
            if "components" in b:
                err = {k: abs(b["components"][k] - want[k]) for k in COMPONENTS}
                b["abs_error"], b["mae"] = err, float(np.mean(list(err.values())))
            tw[label] = b
            res["classification"].setdefault(name, {})[label] = classify_walk(res["states"][name][label], b, true_deal)
        res["true_walks"][name] = tw
        res["deal_level"][name] = {}
        for label, day in days:
            tab = deal_table(can, day, fx)
            if name == "clean":
                clean_tabs[label] = tab
            res["deal_level"][name][label] = deal_level(tab, clean_tabs[label], tol)
            deal_rows.append(tab.reset_index().assign(state=name, day=label))
        if name != "clean":
            res["orphans"][name] = orphan_stats(f["trades"], clean_f["trades"], true_deal)
            lk = f["links"] if len(f["links"]) else pd.DataFrame(columns=["right_source_id", "left_source_id", "band"])
            res["erp_without_deal"][name] = {label: erp_without_deal(f, lk, clean_f["erp"], day) for label, day in days}
            if name in CF_STATES:
                res["total_pnl"][name] = total_pnl_causes(f, clean_f, clean_tabs, true_deal, days, fx, want, bcfg, queue_df)
        return f

    raw_dir = work / "state_raw"
    r = run_quality(eng.root, None, run_id="raw", stages=(), fx_table=indep)
    clean_std = {t: df.copy() for t, df in r["std"].items()}
    res["restored_cells"] = restore_clean(clean_std, eng.root)
    _derive_line_key(clean_std["ctrm_etrm_trades"])
    res["clean_fidelity"] = fidelity(clean_std, eng.root)
    _write_state(clean_std, r["ledger"], r["queue"], None, work / "state_clean")
    analyse("clean", work / "state_clean", [])
    _derive_line_key(r["std"]["ctrm_etrm_trades"])
    _write_state(r["std"], r["ledger"], r["queue"], None, raw_dir)
    analyse("raw", raw_dir, r["ledger"].rows)
    del r, clean_std
    base = run_quality(eng.root, None, run_id="base", stages=HEADLINE_STAGES, fx_table=indep)
    base_cfg = quality_config()
    est = Profiles(base["std"], base_cfg, None, None).established
    cfg = copy.deepcopy(base_cfg)
    cfg["lines"]["deal_id"]["line_consistency"]["enabled"] = True
    cfg["lines"]["scale"]["linked_quantity_second_source"]["enabled"] = True
    std = {t: df.copy() for t, df in base["std"].items()}
    ledger, queue = copy.deepcopy(base["ledger"]), copy.deepcopy(base["queue"])
    repair_deal_ids(std, base["links"]["links"], cfg, ledger, queue, est)
    repair_scale(std, base["links"]["links"], cfg, ledger, queue)
    _write_state(std, ledger, queue, base["links"], work / "state_v2q")
    analyse("v2q", work / "state_v2q", ledger.rows)
    before_trades = std["ctrm_etrm_trades"].copy()
    n0 = len(ledger.rows)
    cfg["lines"]["relink"]["enabled"] = True
    counts = relink_lines(std, cfg, ledger, queue)
    _write_state(std, ledger, queue, base["links"], work / "state_v3")
    analyse("v3", work / "state_v3", ledger.rows)
    res["relink"] = {
        "counts": counts,
        "score": score_relink(before_trades, std["ctrm_etrm_trades"], ledger.rows[n0:], clean_f["trades"]),
    }
    res["seconds"] = round(time.time() - t0, 1)
    out.mkdir(parents=True, exist_ok=True)
    (out / f"phase3e_{profile}_{seed}.json").write_text(json.dumps(res, indent=1, default=str), encoding="utf-8")
    pd.concat(deal_rows, ignore_index=True).to_parquet(out / f"phase3e_deals_{profile}_{seed}.parquet", index=False)
    if not keep:
        shutil.rmtree(work, ignore_errors=True)
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Phase 3E: score one world on four data states")
    ap.add_argument("--profile", required=True)
    ap.add_argument("--seed", required=True, type=int)
    ap.add_argument("--out", required=True)
    ap.add_argument("--keep", action="store_true")
    a = ap.parse_args(argv)
    r = phase3e_world(a.profile, a.seed, Path(a.out), a.keep)
    print("done", a.profile, a.seed, r["seconds"], "s", json.dumps(r["classification"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

# ruff: noqa: E501
"""Phase 7B diagnosis (evaluation side; reads the mess truth to build the CLEAN reference state, as phase4_world does): for ONE kept replay world, compare the cleaned state with the clean world:
the scenario deal's walk, all deals (share within 0.25 USD/t, median margin per tonne, deal states), reconciliation to the GL. Usage: python -m deal_finance.evaluation.phase7b_diag --world DIR --day YYYY-MM-DD --out FILE"""
from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path


from deal_finance.evaluation.phase3c_report import _derive_line_key, _write_state
from deal_finance.evaluation.phase3d_report import restore_clean
from deal_finance.pipeline.refresh import independent_fx
from deal_finance.pnl import bridge, recon_gl
from deal_finance.pnl.canonical import Canonical, load_clean
from deal_finance.pnl.deal_view import deal_summary
from deal_finance.quality.run import run_quality
from deal_finance.settings import finance_config
from deal_finance.synthetic.runner import Engine
from deal_finance.synthetic.spec import load_spec


def summarise(frames: dict, day, fx) -> dict:
    can = Canonical(frames)
    ds = deal_summary(can, day, fx, "v1")
    out = {"deals": int(len(ds)), "median_margin_per_tonne": float(ds["margin_per_tonne"].median()), "states": ds["state"].value_counts().to_dict(),
           "total_revenue": float(ds["revenue"].sum()), "total_purchase_cost": float(ds["purchase_cost"].sum()), "total_margin": float(ds["gross_margin"].sum()),
           "share_negative_margin": float((ds["gross_margin"] < 0).mean())}
    deals = bridge.scenario_deal(frames["trades"])
    if deals:
        r = bridge.bridge_for_deal(can, deals[0], day, fx)
        out["scenario"] = {k: r[k] for k in ("deal_id", "entry_netback", "final_netback", "components", "residual", "quantity_mt", "purchase_quantity_mt", "quantity_conflict")}
    g = recon_gl.recon_to_gl(can, day, fx, None, quarantined=frames["quarantined"])
    out["recon_to_gl"] = {k: g[k] for k in ("operational_pnl", "gl_pnl", "difference", "unexplained_share", "dashboard_allowed")}
    out["recon_to_gl"]["items"] = {r.item: [r.amount_usd, int(r.count)] for r in g["items"].itertuples()}
    return out, ds


def run(world: Path, day: dt.date, out: Path, over: dict, seed: int) -> dict:
    eng = Engine(load_spec(overrides=over, use_env=False), seed=seed, synth_root=world / "synth", registry_root=world / "registry")
    fx = independent_fx(eng.ensure_baseline()["history_start"], finance_config())
    clean_dir = world / "state_clean"
    if not clean_dir.exists():
        raw = run_quality(eng.root, None, run_id="raw", stages=(), fx_table=fx, mode="full", until=day)
        restore_clean(raw["std"], eng.root)
        _derive_line_key(raw["std"]["ctrm_etrm_trades"])
        _write_state(raw["std"], raw["ledger"], raw["queue"], None, clean_dir)
        del raw
    cleaned, ds_c = summarise(load_clean(world / "state"), day, fx)
    clean, ds_k = summarise(load_clean(clean_dir), day, fx)
    m = ds_c.merge(ds_k, on="deal_id", suffixes=("_cleaned", "_clean"))
    err = (m["margin_per_tonne_cleaned"] - m["margin_per_tonne_clean"]).abs()
    res = {"day": str(day), "cleaned": cleaned, "clean_world": clean, "deals_in_both": int(len(m)), "share_within_0.25": float((err <= 0.25).mean()), "within_count": int((err <= 0.25).sum()),
           "median_abs_error_usd_t": float(err.median()), "median_margin_per_tonne_clean_matched": float(m["margin_per_tonne_clean"].median()), "median_margin_per_tonne_cleaned_matched": float(m["margin_per_tonne_cleaned"].median()),
           "deals_only_in_cleaned": int(len(set(ds_c["deal_id"]) - set(ds_k["deal_id"]))), "deals_only_in_clean": int(len(set(ds_k["deal_id"]) - set(ds_c["deal_id"])))}
    out.write_text(json.dumps(res, indent=1, default=float), encoding="utf-8")
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--world", required=True)
    ap.add_argument("--day", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--seed", type=int, required=True)
    ap.add_argument("--baseline-days", type=int, default=77)
    ap.add_argument("--daily-rows", type=int, default=300)
    a = ap.parse_args(argv)
    over = {"profile": "realistic_rates", "scan_share": {"invoices": 0, "bank": 0}, "daily_rows": a.daily_rows, "baseline": {"days": a.baseline_days, "warmup_days": 24}}
    r = run(Path(a.world), dt.date.fromisoformat(a.day), Path(a.out), over, a.seed)
    print(json.dumps({k: r[k] for k in ("share_within_0.25", "within_count", "deals_in_both", "median_abs_error_usd_t")}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

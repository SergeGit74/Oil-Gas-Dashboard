"""Phase 4: backtest the narrowed model set on the first-release series of ONE built world (phase4_world) and score the weekday pattern against the clean world.
Evaluation code (it reads the clean reference state and the spec multipliers); the forecasting modules themselves read neither.
Usage: python -m deal_finance.evaluation.phase4_report --world DIR --out DIR [--mlruns DIR]"""

# ruff: noqa: E501  (report text lines)
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import numpy as np
import pandas as pd

from deal_finance.forecasting import backtest, cash_timing, tracking
from deal_finance.forecasting import models as M
from deal_finance.forecasting.series import build_context, cut_asof, load_series
from deal_finance.pnl.canonical import load_clean
from deal_finance.settings import load_yaml

COUNT_SERIES = {"inv_count": "invoices", "erp_count": "erp", "bank_count": "bank"}


def pattern_recovery(cleaned: pd.DataFrame, clean: pd.DataFrame, cfg: dict) -> dict:
    spec = load_yaml("synth_spec.yaml")["weekday_multipliers"]
    ref_spec = {"inv_count": spec["invoices"], "erp_count": spec["erp"], "bank_count": spec["bank"]}
    rule = cfg["acceptance"]["R3_pattern_recovery"]
    tol, need = float(rule["weekday_indices_within"]), int(rule["min_weekdays_within"])
    out = {}
    for col in COUNT_SERIES:
        a, b = backtest.seasonal_index(cleaned[col]), backtest.seasonal_index(clean[col])
        sp = np.asarray(ref_spec[col], float)
        sp = sp / sp.mean()
        within = int((np.abs(a - b) <= tol).sum())
        out[col] = {"cleaned": a.round(3).tolist(), "clean_world": b.round(3).tolist(), "spec": sp.round(3).tolist(), "weekdays_within_of_clean": within,
                    "r3_pass": within >= need, "max_abs_diff_clean": float(np.max(np.abs(a - b))), "max_abs_diff_spec_cleaned": float(np.max(np.abs(a - sp))),
                    "max_abs_diff_spec_clean_world": float(np.max(np.abs(b - sp)))}
    return out


def cash_timing_rows(frames: dict, series: pd.Series, cfg: dict, col: str) -> pd.DataFrame:
    """Target B scored on the same origins as the models: the bottom-up expected paid amount (or count) of the invoices open at each origin."""
    H, first = int(cfg["horizon_days"]), int(cfg["first_origin_index"])
    rows = []
    for t in range(first, len(series) - H):
        day = series.index[t]
        res = cash_timing.forecast(cut_asof(frames, day)["invoices"], day, H)
        arr = res["pred"] if col.endswith("amount") else res["count"]
        for k in range(1, H + 1):
            rows.append({"series": col, "model": "cash_timing", "explain": json.dumps({"method": "cash_timing", "summary": res["explain"]["summary"], "top": res["explain"]["top_invoices"][:2]}, default=float),
                         "origin_index": t, "origin_date": day, "target_date": series.index[t + k], "step": k, "actual": float(series.iloc[t + k]), "pred": float(arr[k - 1]),
                         "lo": np.nan, "hi": np.nan, "interval_basis": "none", "mase_scale": np.nan})
    return pd.DataFrame(rows)


def run_world(world: Path, out: Path, mlruns: Path | None = None) -> dict:
    t0 = time.time()
    cfg = load_yaml("forecasting.yaml")
    info = json.loads((world / "world_info.json").read_text(encoding="utf-8"))
    skip = tuple(cfg["skip_drop_kinds"])
    frames = load_clean(world / "state")
    cleaned = load_series(world / "state", skip)
    clean = load_series(world / "state_clean", skip)
    res = {"world": info, "days": len(cleaned), "first_day": str(cleaned.index[0].date()), "last_day": str(cleaned.index[-1].date()), "pattern": pattern_recovery(cleaned, clean, cfg), "series": {}}
    tag = f"{info['profile']}_{info['seed']}"
    all_fc = []
    names = list(cfg["series"]) + ["inv_paid_amount", "inv_paid_count"]
    pf = pd.read_parquet(world / "state" / "std_price_feeds.parquet")
    ctx = build_context({"price_feeds": pf}, cleaned.index)
    res["ablation"] = {}
    for name in names:
        per = {}
        for label, ser in (("cleaned", cleaned[name]), ("clean_world", clean[name])):
            fc, skips = backtest.run(ser, cfg, name=name)
            if label == "cleaned" and name.startswith("inv_paid"):
                fc = pd.concat([fc, cash_timing_rows(frames, ser, cfg, name)], ignore_index=True)
            board = backtest.leaderboard(fc, cfg)
            sel = backtest.select(board, cfg)
            per[label] = {"leaderboard": board.to_dict("records"), "selection": sel, "skips_first": skips[:1], "n_skips": len(skips)}
            if label == "cleaned":
                fc["state"] = label
                all_fc.append(fc)
        res["series"][name] = per
        fa, _ = backtest.run(cleaned[name], cfg, models={"ridge": M.ridge, "ridge_ctx": M.ridge_ctx}, name=name, ctx=ctx)
        res["ablation"][name] = {r["model"]: r["sum7_wape"] for r in backtest.leaderboard(fa, cfg).to_dict("records")}
    fcs = pd.concat(all_fc, ignore_index=True)
    sel_rows = []
    for name in names:
        s = res["series"][name]["cleaned"]["selection"].get("selected")
        g = fcs[(fcs["series"] == name) & (fcs["model"] == s) & fcs["lo"].notna()]
        sel_rows.append(g)
    sg = pd.concat(sel_rows, ignore_index=True) if sel_rows else pd.DataFrame()
    res["selected_coverage80"] = {"pooled": float(((sg["actual"] >= sg["lo"]) & (sg["actual"] <= sg["hi"])).mean()) if len(sg) else None, "rows": int(len(sg))}
    res["every_row_has_explanation_and_interval"] = bool(fcs[fcs["model"] != "cash_timing"]["explain"].astype(bool).all() and fcs[fcs["model"] != "cash_timing"][["lo", "hi"]].notna().all().all())
    out.mkdir(parents=True, exist_ok=True)
    fcs.to_parquet(out / f"phase4_forecasts_{tag}.parquet", index=False)
    if mlruns is not None:
        res["mlflow_run_id"] = tracking.log_world(mlruns, f"world {tag}", {"profile": info["profile"], "seed": info["seed"], "days": res["days"], "horizon": cfg["horizon_days"], "min_seasonal_cycles": cfg["min_seasonal_cycles"]},
                                                   {n: {"leaderboard": res["series"][n]["cleaned"]["leaderboard"], "selection": res["series"][n]["cleaned"]["selection"]} for n in names})
    res["seconds"] = round(time.time() - t0, 1)
    (out / f"phase4_{tag}.json").write_text(json.dumps(res, indent=1, default=str), encoding="utf-8")
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--world", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--mlruns", default=None)
    a = ap.parse_args(argv)
    r = run_world(Path(a.world), Path(a.out), Path(a.mlruns) if a.mlruns else None)
    print("done", r["world"]["profile"], r["world"]["seed"], r["seconds"], "s", json.dumps({n: v["cleaned"]["selection"].get("selected") for n, v in r["series"].items()}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

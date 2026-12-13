"""Phase 4 rolling-origin backtest on first-release daily series. One origin per day, expanding window, horizon H days. At origin t a model sees ONLY the series
values of days <= t (the first release of each day). Intervals: empirical 10%/90% quantiles of that model's own out-of-sample errors (same step) already REALISED
at t (target day <= t); until `min_errors` exist, a fallback from the training window's seasonal-naive in-sample error. No truth is read. SYNTHETIC."""

# ruff: noqa: E501  (long docstring and report lines)

from __future__ import annotations

import json

import numpy as np
import pandas as pd

from deal_finance.forecasting import models as M
from deal_finance.forecasting.metrics import mase_scale, summarise


def seasonal_index(y: pd.Series) -> np.ndarray:
    """Weekday seasonal indices (Monday first, mean 1) by ratio to the centred 7-day moving average (classical decomposition)."""
    s = y.astype(float)
    ma = s.rolling(7, center=True).mean()
    ratio = (s / ma).replace([np.inf, -np.inf], np.nan).dropna()
    by = ratio.groupby(ratio.index.dayofweek).mean().reindex(range(7))
    return (by / by.mean()).to_numpy()


def run(series: pd.Series, cfg: dict, models: dict | None = None, name: str = "series", ctx: pd.DataFrame | None = None) -> tuple[pd.DataFrame, list]:
    """Returns (forecast rows, skips). One row per (model, origin, step): origin_date, target_date, step, actual, pred, lo, hi, interval_basis. Skips: (model, origin,
    reason) where a model did not run (the gate, or too little data)."""
    H, min_cycles = int(cfg["horizon_days"]), int(cfg["min_seasonal_cycles"])
    first, min_err = int(cfg["first_origin_index"]), int(cfg["interval"]["min_realised_errors"])
    q_lo, q_hi = cfg["interval"]["quantiles"]
    models = models or M.MODELS
    y = series.astype(float)
    n = len(y)
    rows, skips = [], []
    errors: dict = {}                      # (model, step) -> list of (target_index, actual - pred)
    pending: list = []                     # (model, step, target_index, pred, actual) not yet realised
    for t in range(first, n - H):
        hist = y.iloc[: t + 1]
        # realise forecasts whose target day is now known (target index <= t)
        still = []
        for m, k, ti, p, a in pending:
            if ti <= t:
                errors.setdefault((m, k), []).append(a - p)
            else:
                still.append((m, k, ti, p, a))
        pending = still
        scale = mase_scale(hist.to_numpy())
        sigma = 1.25 * scale if scale == scale else float(hist.std())
        for mname, fn in models.items():
            out = fn(hist, H, min_cycles=min_cycles, ctx=None if ctx is None else ctx.iloc[: t + 1])
            if out is None:
                skips.append((mname, str(hist.index[-1].date()), f"not run: {len(hist)} days of history, seasonal gate needs {min_cycles * 7}" if mname in M.GATED else "not run: too little history"))
                continue
            for k in range(1, H + 1):
                p, a = float(out["pred"][k - 1]), float(y.iloc[t + k])
                e = errors.get((mname, k), [])
                if len(e) >= min_err:
                    lo, hi, basis = p + float(np.quantile(e, q_lo)), p + float(np.quantile(e, q_hi)), "realised_errors"
                else:
                    lo, hi, basis = p - 1.2816 * sigma, p + 1.2816 * sigma, "seasonal_naive_in_sample"
                drv = [d for d in out["explain"].get("drivers", []) if d.get("day") == str(out["dates"][k - 1].date())]
                expl = json.dumps({"method": out["explain"]["method"], "summary": out["explain"]["summary"], "drivers": drv[:1]}, default=float)
                rows.append({"series": name, "model": mname, "explain": expl, "origin_index": t, "origin_date": hist.index[-1], "target_date": out["dates"][k - 1], "step": k, "actual": a,
                             "pred": p, "lo": lo, "hi": hi, "interval_basis": basis, "mase_scale": scale})
                pending.append((mname, k, t + k, p, a))
    return pd.DataFrame(rows), skips


def leaderboard(fc: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """Per model on the origins where EVERY model of the series ran (a fair comparison): 1-step to 7-step metrics pooled, the 7-day-sum error, and the coverage."""
    if fc.empty:
        return pd.DataFrame()
    common = set.intersection(*[set(g["origin_index"]) for _, g in fc.groupby("model")])
    f = fc[fc["origin_index"].isin(common)]
    out = []
    for m, g in f.groupby("model"):
        s = summarise(g["actual"], g["pred"], float(np.nanmean(g["mase_scale"])))
        wk = g.groupby("origin_index").agg(actual=("actual", "sum"), pred=("pred", "sum"))
        gi = g[g["lo"].notna()]
        cov = float(((gi["actual"] >= gi["lo"]) & (gi["actual"] <= gi["hi"])).mean()) if len(gi) else float("nan")
        out.append({"model": m, "origins": len(common), **s, "sum7_wape": float(np.abs(wk["pred"] - wk["actual"]).sum() / max(np.abs(wk["actual"]).sum(), 1e-9) * 100),
                    "sum7_bias_pct": float((wk["pred"] - wk["actual"]).sum() / max(np.abs(wk["actual"]).sum(), 1e-9) * 100), "coverage80": cov})
    return pd.DataFrame(out).sort_values("sum7_wape").reset_index(drop=True)


def select(board: pd.DataFrame, cfg: dict) -> dict:
    """The simplest model whose 7-day-sum WAPE is within `tolerance` (relative) of the best (simplicity order from config)."""
    if board.empty:
        return {"selected": None}
    best = float(board["sum7_wape"].min())
    ok = board[board["sum7_wape"] <= best * (1 + float(cfg["selection"]["tolerance"]))]
    order = {m: i for i, m in enumerate(cfg["selection"]["simplicity_order"])}
    pick = sorted(ok["model"], key=lambda m: order.get(m, 99))[0]
    return {"selected": pick, "best": board.iloc[0]["model"], "best_sum7_wape": best, "within_tolerance": list(ok["model"])}

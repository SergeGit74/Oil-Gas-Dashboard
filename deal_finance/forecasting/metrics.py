"""Forecast metrics (Phase 4). Ported in spirit from SRC_Project_B (mae, rmse, smape, wape, bias); MASE is scaled by the IN-SAMPLE seasonal-naive MAE of the
training window (the usual definition), not by a naive MAE measured on the test data. MAPE is not used (it divides by actuals; invoices and cash have zero days)."""

# ruff: noqa: E501  (long docstring and report lines)

from __future__ import annotations

import numpy as np


def _a(x):
    return np.asarray(x, dtype=float)


def mae(actual, pred) -> float:
    return float(np.mean(np.abs(_a(actual) - _a(pred))))


def rmse(actual, pred) -> float:
    return float(np.sqrt(np.mean((_a(actual) - _a(pred)) ** 2)))


def smape(actual, pred) -> float:
    a, p = _a(actual), _a(pred)
    d = np.abs(a) + np.abs(p)
    m = d != 0
    return 0.0 if not m.any() else float(np.mean(2 * np.abs(a[m] - p[m]) / d[m]) * 100)


def wape(actual, pred) -> float:
    a, p = _a(actual), _a(pred)
    d = np.sum(np.abs(a))
    return float("nan") if d == 0 else float(np.sum(np.abs(a - p)) / d * 100)


def bias(actual, pred) -> float:
    return float(np.mean(_a(pred) - _a(actual)))


def mase_scale(train, season: int = 7) -> float:
    """In-sample MAE of the seasonal-naive forecast over the training window (the MASE denominator)."""
    t = _a(train)
    if len(t) <= season:
        return float("nan")
    return float(np.mean(np.abs(t[season:] - t[:-season])))


def mase(actual, pred, scale: float) -> float:
    return float("nan") if not scale or np.isnan(scale) else float(mae(actual, pred) / scale)


def summarise(actual, pred, scale: float | None = None) -> dict:
    out = {"n": int(len(_a(actual))), "mae": mae(actual, pred), "rmse": rmse(actual, pred), "smape": smape(actual, pred), "wape": wape(actual, pred), "bias": bias(actual, pred)}
    if scale is not None:
        out["mase"] = mase(actual, pred, scale)
    return out

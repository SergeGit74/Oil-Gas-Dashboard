"""Phase 4 narrowed model set: naive, seasonal naive, mean, median, drift (baselines), Holt-Winters (seasonal, GATED by MIN_SEASONAL_CYCLES) and Ridge on weekday and
lag features. Each model takes the history of one daily series up to the origin (a pandas Series with a daily DatetimeIndex) and returns the next H days plus an
explanation record. Nothing here reads a table or the truth: a model sees only the series it is given. SYNTHETIC."""

# ruff: noqa: E501  (long docstring and report lines)

from __future__ import annotations

import warnings

import numpy as np
import pandas as pd

SEASON = 7


def seasonal_allowed(n_days: int, min_cycles: int) -> bool:
    """The gate: a seasonal model needs at least `min_cycles` full weekly cycles of history."""
    return n_days >= min_cycles * SEASON


def _targets(history: pd.Series, h: int) -> pd.DatetimeIndex:
    return pd.date_range(history.index[-1] + pd.Timedelta(days=1), periods=h, freq="D")


def _rec(history, h, pred, method, text, drivers=None) -> dict:
    return {"dates": _targets(history, h), "pred": np.asarray(pred, dtype=float), "explain": {"method": method, "summary": text, "drivers": drivers or []}}


def naive(history: pd.Series, h: int, **_) -> dict:
    v = float(history.iloc[-1])
    return _rec(history, h, [v] * h, "naive", f"every day equals the last recorded day ({v:,.0f})")


def seasonal_naive(history: pd.Series, h: int, **_) -> dict:
    y = history.to_numpy()
    pred = [y[len(y) - SEASON * int(np.ceil(k / SEASON)) + k - 1] for k in range(1, h + 1)]
    return _rec(history, h, pred, "seasonal_naive", "each day equals the same weekday one week earlier")


def mean28(history: pd.Series, h: int, **_) -> dict:
    v = float(history.iloc[-28:].mean())
    return _rec(history, h, [v] * h, "mean28", f"every day equals the mean of the last 28 days ({v:,.0f})")


def median28(history: pd.Series, h: int, **_) -> dict:
    v = float(history.iloc[-28:].median())
    return _rec(history, h, [v] * h, "median28", f"every day equals the median of the last 28 days ({v:,.0f})")


def drift(history: pd.Series, h: int, **_) -> dict:
    y = history.to_numpy()
    step = float((y[-1] - y[0]) / (len(y) - 1)) if len(y) > 1 else 0.0
    return _rec(history, h, [y[-1] + step * k for k in range(1, h + 1)], "drift", f"last value plus the average daily change ({step:,.1f} a day)")


def holt_winters(history: pd.Series, h: int, min_cycles: int = 3, **_) -> dict | None:
    """Additive Holt-Winters, weekly season, no trend. Returns None below the gate (the caller records why)."""
    if not seasonal_allowed(len(history), min_cycles):
        return None
    from statsmodels.tsa.holtwinters import ExponentialSmoothing

    y = history.astype(float)
    y.index = pd.DatetimeIndex(y.index, freq="D")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        fit = ExponentialSmoothing(y, trend=None, seasonal="add", seasonal_periods=SEASON, initialization_method="estimated").fit()
        pred = np.asarray(fit.forecast(h), dtype=float)
    level = float(fit.params.get("initial_level", np.nan)) if hasattr(fit, "params") else float("nan")
    season = np.asarray(fit.season, dtype=float)[-SEASON:] if hasattr(fit, "season") else None
    tgt = _targets(history, h)
    drivers = []
    if season is not None and len(season) == SEASON:
        last_day = history.index[-1]
        for k in range(min(h, SEASON)):
            wd = tgt[k].dayofweek
            # the seasonal component for the target weekday: the stored seasonal states are in the order of the last SEASON days
            pos = (wd - (last_day.dayofweek + 1)) % SEASON
            drivers.append({"day": str(tgt[k].date()), "weekday_effect": float(season[pos])})
    text = f"level plus a learned weekly pattern (smoothing level {float(fit.params['smoothing_level']):.2f}, seasonal {float(fit.params['smoothing_seasonal']):.2f})"
    out = _rec(history, h, pred, "holt_winters", text, drivers)
    out["explain"]["level_start"] = level
    return out


def ridge_features(y: np.ndarray, dates: pd.DatetimeIndex, s: int, k: int, ctx: np.ndarray | None = None) -> list:
    """Features for predicting day s+k from the history up to day s (index s of y). Only y[:s+1] is used."""
    tgt_wd = (dates[s] + pd.Timedelta(days=k)).dayofweek
    wd = [1.0 if tgt_wd == d else 0.0 for d in range(1, 7)]                      # Monday is the reference weekday
    slag = y[s + k - SEASON * int(np.ceil(k / SEASON))]
    out = wd + [float(slag), float(y[s - 6 : s + 1].mean()), float(y[s - 13 : s + 1].mean()), float(y[s]), float(k)]
    return out + ([float(ctx[s, 0]), float(ctx[s, 1])] if ctx is not None else [])


RIDGE_NAMES = [f"weekday_{n}" for n in ("Tue", "Wed", "Thu", "Fri", "Sat", "Sun")] + ["same_weekday_last_week", "mean_last_7_days", "mean_last_14_days", "last_day", "steps_ahead"]
RIDGE_ALPHAS = (0.1, 1.0, 10.0, 100.0)


def ridge(history: pd.Series, h: int, ctx=None, use_ctx: bool = False, **_) -> dict | None:
    """Ridge on weekday dummies, the same weekday last week, 7- and 14-day means, the last day and the step. One pooled model over steps 1..7 trained on origins
    s <= t-k whose target s+k is already known at t; alpha by a time-ordered split (the last 20% of training pairs), never by the test period.
    Needs 14 days of history to build its first feature row (None below)."""
    from sklearn.linear_model import Ridge
    from sklearn.preprocessing import StandardScaler

    if use_ctx and ctx is None:
        return None
    y = history.to_numpy(dtype=float)
    dates = history.index
    t = len(y) - 1
    cx = ctx.to_numpy(dtype=float)[: len(y)] if use_ctx else None
    rows, ys, orig = [], [], []
    for s in range(13, t):
        for k in range(1, h + 1):
            if s + k <= t and s + k - SEASON * int(np.ceil(k / SEASON)) >= 0:
                rows.append(ridge_features(y, dates, s, k, cx))
                ys.append(y[s + k])
                orig.append(s)
    if len(rows) < 20:
        return None
    X, ya = np.asarray(rows), np.asarray(ys)
    mu, sd = float(ya.mean()), float(ya.std()) or 1.0
    ysc = (ya - mu) / sd
    sc = StandardScaler().fit(X)
    Xs = sc.transform(X)
    cut = int(len(Xs) * 0.8)
    best = min(RIDGE_ALPHAS, key=lambda a: float(np.mean((Ridge(alpha=a).fit(Xs[:cut], ysc[:cut]).predict(Xs[cut:]) - ysc[cut:]) ** 2)))
    model = Ridge(alpha=best).fit(Xs, ysc)
    Xf = np.asarray([ridge_features(y, dates, t, k, cx) for k in range(1, h + 1)])
    Xfs = sc.transform(Xf)
    pred = model.predict(Xfs) * sd + mu
    contrib = Xfs * model.coef_[None, :] * sd                                     # contribution of each feature to the forecast, in the series' own units
    drivers = float(model.intercept_ * sd + mu)
    names = RIDGE_NAMES + (["benchmark_price_change_1d", "benchmark_price_change_7d"] if use_ctx else [])
    return _rec(history, h, pred, "ridge_ctx" if use_ctx else "ridge", f"regularised regression on weekday and recent levels{' plus benchmark price changes' if use_ctx else ''} (alpha {best})", drivers_named(drivers, names, contrib, history, h))


def drivers_named(base: float, names: list, contrib: np.ndarray, history: pd.Series, h: int) -> list:
    out = []
    for k in range(h):
        order = np.argsort(-np.abs(contrib[k]))[:3]
        out.append({"day": str(_targets(history, h)[k].date()), "base": base, "top": [{"feature": names[i], "contribution": float(contrib[k][i])} for i in order]})
    return out


def ridge_ctx(history: pd.Series, h: int, ctx=None, **kw) -> dict | None:
    return ridge(history, h, ctx=ctx, use_ctx=True, **kw)


BASELINES = {"naive": naive, "seasonal_naive": seasonal_naive, "mean28": mean28, "median28": median28, "drift": drift}
MODELS = {**BASELINES, "holt_winters": holt_winters, "ridge": ridge}
GATED = ("holt_winters",)

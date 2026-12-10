"""FX reference for foreign amounts: the market layer's table (as-of lookup), with a tolerance derived from the data.

Tolerance rule (frozen, config `linkage.fx`): over the UNAMBIGUOUS foreign-currency pairs (vendor, deal and lag band agree,
exactly one
candidate each way) take the error e = implied rate / reference rate - 1; bias = median(e); spread = 1.4826 x MAD(e); the
tolerance is
max(floor, multiple x spread), applied to the bias-corrected error. The p99 of |e| was rejected: it measures damaged amounts.
NOTE: if the reference is the table of the same seed as the generator, FX error is almost zero and linkage looks better than it
would
against an independent reference (docs/FINANCE_MODEL.md).
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def ref_rates(table: pd.DataFrame, currency: str, dates) -> np.ndarray:
    """USD per unit of `currency` as of each date (the latest table row with valid_date <= the date); 1.0 for USD; NaN if
    unknown."""
    if currency == "USD":
        return np.ones(len(dates))
    s = table[table["currency"] == currency].set_index("valid_date")["usd_per_unit"].sort_index()
    when = pd.to_datetime(list(dates))
    out = np.full(len(when), np.nan)
    ok = np.asarray(when.notna())                     # a missing date has no rate
    if ok.any():
        out[ok] = s.reindex(when[ok], method="ffill").to_numpy(dtype=float)
    return out


def derive_tolerance(errors: np.ndarray, fx_cfg: dict) -> dict:
    """{bias, spread, tolerance, n} from the relative errors of unambiguous pairs."""
    e = np.asarray(errors, dtype=float)
    e = e[np.isfinite(e)]
    if e.size == 0:
        return {"bias": 0.0, "spread": 0.0, "tolerance": float(fx_cfg["tolerance_floor"]), "n": 0}
    bias = float(np.median(e))
    spread = 1.4826 * float(np.median(np.abs(e - bias)))
    return {
        "bias": bias,
        "spread": spread,
        "n": int(e.size),
        "tolerance": max(float(fx_cfg["tolerance_floor"]), float(fx_cfg["tolerance_spread_multiple"]) * spread),
    }

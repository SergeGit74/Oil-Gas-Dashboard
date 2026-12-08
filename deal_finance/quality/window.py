"""Derive the daily history window from measured lags (see config/quality.yaml, `daily`).

The window has to be long enough that the rows a delta row needs as context (the other rows of its record, its payment) are
inside it.
We measure, from the STANDARDISED data only (no truth), how many days one record spans across recorded dates: an invoice from
its first
row to its "Paid" update, a voyage from its first to its last event, a trade line across its versions, an accrual to its reversal.
The window is `ceil(p99 of the longest of those spans x safety_factor)`. The lags come from the synthetic generator's settings
(payment
lag, slow payment, partial payments, record lags), so the number says nothing about real payment behaviour.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

RECORD_ID = {
    "invoice_settlement": ("vendor", "invoice_no"),
    "terminal_events": ("voyage_id",),
    "ctrm_etrm_trades": ("trade_id",),
    "erp_accounting": ("document_no",),
}


def record_spans(std: dict) -> dict:
    """{table: array of day spans}: for each record (rows sharing the id columns above, a reversal joined to its accrual), the
days
    between its earliest and latest recorded_at."""
    out = {}
    for table, cols in RECORD_ID.items():
        df = std[table]
        df = df[df["dq_use"] & (df[cols[-1]] != "")]
        if df.empty:
            out[table] = np.array([])
            continue
        keys = [df[c] for c in cols]
        if table == "erp_accounting":
            keys = [df["document_no"].str.removesuffix("-REV")]
        g = pd.DataFrame({"k": list(zip(*keys)), "d": pd.to_datetime(df["recorded_at"])}).groupby("k")["d"].agg(["min", "max"])
        out[table] = (g["max"] - g["min"]).dt.days.to_numpy()
    return out


def derive_window(std: dict, safety_factor: float = 1.5, percentile: float = 99.0) -> dict:
    spans = record_spans(std)
    tables = {}
    for t, a in spans.items():
        tables[t] = {
            "records": int(len(a)),
            "p50": float(np.percentile(a, 50)) if len(a) else None,
            "p99": float(np.percentile(a, percentile)) if len(a) else None,
            "max": int(a.max()) if len(a) else None,
        }
    p99_max = max((v["p99"] for v in tables.values() if v["p99"] is not None), default=0.0)
    return {
        "percentile": percentile,
        "safety_factor": safety_factor,
        "tables": tables,
        "longest_p99_days": p99_max,
        "window_days": int(math.ceil(p99_max * safety_factor)),
    }

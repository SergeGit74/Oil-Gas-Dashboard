"""Phase 4 deal-level cash timing (target B): when will the invoices that are open at origin t be paid? Bottom-up and explainable: for every open invoice line, the
payment hazard by invoice age of the same vendor (Kaplan-Meier style, open invoices censored; pooled over vendors while a vendor has fewer than `min_vendor` paid invoices)
gives the probability of payment on each day t+1..t+H. Expected paid amount per day
= sum of amount x probability. No model is fitted; every figure traces to an invoice and its vendor's history. Uses rows recorded on or before t only. SYNTHETIC."""

# ruff: noqa: E501  (long docstring and report lines)

from __future__ import annotations

import numpy as np
import pandas as pd

from deal_finance.forecasting.series import ENTITY_KEYS, first_rows, paid_events


def days_to_pay(inv_t: pd.DataFrame) -> pd.DataFrame:
    """Per paid invoice line: vendor, days from the invoice's first release to its first Paid release."""
    first = first_rows(inv_t, ENTITY_KEYS["invoices"])[ENTITY_KEYS["invoices"] + ["vendor", "recorded_at"]].rename(columns={"recorded_at": "first_at"})
    paid = paid_events(inv_t)[ENTITY_KEYS["invoices"] + ["recorded_at"]].rename(columns={"recorded_at": "paid_at"})
    m = first.merge(paid, on=ENTITY_KEYS["invoices"], how="inner", validate="one_to_one")
    m["days"] = (pd.to_datetime(m["paid_at"]) - pd.to_datetime(m["first_at"])).dt.days
    return m


MAX_LAG = 120


def hazards(first: pd.DataFrame, paid_days: dict, t, vendor=None) -> np.ndarray:
    """Discrete hazard of payment at lag j days after the first release (Kaplan-Meier style): paid at lag j / invoices still at risk at lag j (paid later or still open
    and at least j days old at t). Open invoices are censored, not dropped: the days-to-pay of the invoices paid so far is biased short otherwise."""
    f = first if vendor is None else first[first["vendor"] == vendor]
    lag_paid = np.array([paid_days[k] for k in zip(f["invoice_no"], f["invoice_line"]) if k in paid_days], dtype=int)
    age_open = np.array([(t - pd.Timestamp(r)).days for k, r in zip(zip(f["invoice_no"], f["invoice_line"]), f["recorded_at"]) if k not in paid_days], dtype=int)
    h = np.zeros(MAX_LAG + 1)
    for j in range(MAX_LAG + 1):
        at_risk = int((lag_paid >= j).sum() + (age_open >= j).sum())
        h[j] = (lag_paid == j).sum() / at_risk if at_risk else 0.0
    return h


def forecast(inv_t: pd.DataFrame, t, h: int, min_vendor: int = 5) -> dict:
    """inv_t: invoice rows recorded on or before t. Returns {'pred': array h (expected USD paid per day), 'count': array h, 'explain': {...}}."""
    t = pd.Timestamp(t)
    paid = days_to_pay(inv_t)
    paid_days = {(a, b): int(d) for a, b, d in zip(paid["invoice_no"], paid["invoice_line"], paid["days"])}
    first = first_rows(inv_t, ENTITY_KEYS["invoices"])
    pooled = hazards(first, paid_days, t)
    vcount = paid.groupby("vendor").size()
    by_vendor = {v: hazards(first, paid_days, t, v) for v in vcount[vcount >= min_vendor].index}
    latest = inv_t[inv_t["dq_use"]].sort_values("recorded_at", kind="stable").drop_duplicates(ENTITY_KEYS["invoices"], keep="last")
    open_ = latest[latest["payment_status"] != "Paid"].merge(first[ENTITY_KEYS["invoices"] + ["recorded_at"]].rename(columns={"recorded_at": "first_at"}), on=ENTITY_KEYS["invoices"])
    pred, cnt = np.zeros(h), np.zeros(h)
    rows = []
    for r in open_.itertuples(index=False):
        age = (t - pd.Timestamp(r.first_at)).days
        haz, source = (by_vendor[r.vendor], r.vendor) if r.vendor in by_vendor else (pooled, "all vendors")
        survive, p = 1.0, np.zeros(h)
        for k in range(1, h + 1):
            lag = age + k
            hk = haz[lag] if lag <= MAX_LAG else 0.0
            p[k - 1] = survive * hk
            survive *= 1.0 - hk
        pred += float(r.amount_usd) * p
        cnt += p
        rows.append({"deal_id": r.deal_id, "vendor": r.vendor, "invoice_no": r.invoice_no, "amount_usd": float(r.amount_usd), "age_days": int(age), "basis": source,
                     "expected_within_horizon_usd": float(r.amount_usd) * float(p.sum())})
    top = sorted(rows, key=lambda x: -x["expected_within_horizon_usd"])[:5]
    return {"pred": pred, "count": cnt, "explain": {"method": "cash_timing", "open_invoices": int(len(open_)), "paid_history": int(len(paid)),
                                                     "summary": "open invoices x the vendor's payment hazard by invoice age (open invoices are censored, not dropped)", "top_invoices": top}}

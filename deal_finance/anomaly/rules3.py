"""Phase 5 R9: unusual payment and timing rules. UNSCORED against the generator's truth (it plants no payment anomaly); the evaluation-side injection harness (evaluation/phase5_inject.py) measures
recall of designed cases. Pure functions of the cleaned state; no truth."""

# ruff: noqa: E501
from __future__ import annotations

import numpy as np
import pandas as pd

from deal_finance.anomaly.rules import _frame, _inv_id
from deal_finance.forecasting.cash_timing import days_to_pay
from deal_finance.forecasting.series import ENTITY_KEYS, first_rows


def r9_payment_timing(inv_versions: pd.DataFrame, bank: pd.DataFrame, cfg: dict, T, trades: pd.DataFrame | None = None) -> pd.DataFrame:
    """inv_versions: every recorded version of the invoices up to T (dq_use rows); bank: bank rows up to T."""
    c = cfg["rules"]["r9_payment_timing"]
    rows = []
    T = pd.Timestamp(T)
    paid = days_to_pay(inv_versions)
    pooled = paid["days"].to_numpy()
    vend = {v: g["days"].to_numpy() for v, g in paid.groupby("vendor") if len(g) >= int(c["min_vendor_payments"])}
    first = first_rows(inv_versions, ENTITY_KEYS["invoices"])
    fmap = {(a, b): r for a, b, r in zip(first["invoice_no"], first["invoice_line"], first.itertuples(index=False))}
    # P1 early payment: paid sooner than the vendor's (or the pooled) low percentile, or before the invoice existed
    for r in paid.itertuples(index=False):
        samples = vend.get(r.vendor, pooled)
        lo = float(np.quantile(samples, float(c["early_percentile"]))) if len(samples) else 0.0
        if r.days < 0 or r.days < lo:
            f = fmap[(r.invoice_no, r.invoice_line)]
            rows.append(("invoice_settlement", f.source_id, "", _inv_id(f), f.deal_id, "invoice_settlement", "early_payment", float(lo - r.days) + 1.0, "rule_r9_early", lo, float(r.days), float(r.days - lo), float(f.amount_usd),
                         f"paid {int(r.days)} days after the invoice was first recorded; the vendor's {float(c['early_percentile']):.0%} percentile is {lo:.0f} days"))
    # P3 aged dispute: still Disputed (latest version) beyond the vendor's long payment time
    latest = inv_versions[inv_versions["dq_use"]].sort_values("recorded_at", kind="stable").drop_duplicates(ENTITY_KEYS["invoices"], keep="last")
    for r in latest[latest["payment_status"] == "Disputed"].itertuples(index=False):
        f = fmap.get((r.invoice_no, r.invoice_line))
        if f is None:
            continue
        age = (T - pd.Timestamp(f.recorded_at)).days
        samples = vend.get(r.vendor, pooled)
        hi = max(float(np.quantile(samples, 0.95)) * float(c["aged_dispute_factor"]) if len(samples) else 0.0, float(c["aged_dispute_min_days"]))
        if age > hi:
            rows.append(("invoice_settlement", r.source_id, "", _inv_id(r), r.deal_id, "invoice_settlement", "aged_dispute", age / hi, "rule_r9_aged_dispute", hi, float(age), float(age - hi), float(r.amount_usd),
                         f"still disputed {age} days after the invoice was first recorded (threshold {hi:.0f} days)"))
    # P2 second payment: two bank debits to one counterparty on one deal for the same amount within a short window
    b = bank[bank["dq_use"] & (bank["debit_credit"] == "D")].sort_values(["value_date", "source_id"])
    for (cp, deal, cur), g in b.groupby(["counterparty", "deal_id", "currency"]):
        recs = list(g.itertuples(index=False))
        for j, y in enumerate(recs):
            for x in recs[:j]:
                if x.bank_txn_id != y.bank_txn_id and (pd.Timestamp(y.value_date) - pd.Timestamp(x.value_date)).days <= int(c["second_payment_window_days"]) and abs(float(x.amount) - float(y.amount)) <= float(c["amount_tolerance_rel"]) * float(x.amount):
                    rows.append(("bank_statements", y.source_id, x.source_id, str(y.bank_txn_id), deal, "bank_statements", "second_payment", 1.0, "rule_r9_second_payment", float(x.amount), float(y.amount), float(y.amount) - float(x.amount),
                                 float(y.amount), f"{cp} was paid {float(x.amount):,.2f} {cur} on {x.value_date} ({x.bank_txn_id}) and again on {y.value_date}; a possible second payment"))
                    break
    # P4 a bank payment larger than everything the deal can owe: the deal's invoices plus its trade values (purchase, sale, freight). Payments below that total may be partial or combined payments and are not flagged.
    if len(b):
        owe = {}
        for r in first.itertuples(index=False):
            owe[r.deal_id] = owe.get(r.deal_id, 0.0) + float(r.amount_usd)
        if trades is not None and len(trades):
            tv = trades[trades["trade_type"].isin(["Physical Purchase", "Physical Sale", "Freight"])]
            for d, v in (tv["quantity_mt"] * tv["price_usd_mt"]).groupby(tv["deal_id"]).sum().items():
                owe[d] = owe.get(d, 0.0) + float(v)
        tol = float(c["unmatched_tolerance_rel"])
        for y in b.itertuples(index=False):
            if not y.deal_id or y.currency != "USD" or float(y.amount) < float(c["unmatched_min_usd"]):
                continue
            total = owe.get(y.deal_id, 0.0)
            if float(y.amount) > total * (1 + tol):
                rows.append(("bank_statements", y.source_id, "", str(y.bank_txn_id), y.deal_id, "bank_statements", "payment_without_posting", float(y.amount) / max(total, 1.0), "rule_r9_exceeds_deal", total, float(y.amount), float(y.amount) - total,
                             float(y.amount) - total, f"a payment of {float(y.amount):,.2f} USD on {y.deal_id} exceeds everything the deal can owe (invoices and trade values: {total:,.0f})"))
    return _frame(rows)

"""Phase 4 target series: FIRST RELEASE by recorded_at, from the cleaned state (std_*.parquet of one full quality run).
The value of day d is built only from entities (an invoice line, a bank transaction, an ERP posting) whose FIRST recorded row is recorded on d, with the values
of that first row: later versions (a status update, a repaired amount recorded later) never change an earlier day, so a series point is what the system held on
its own day and nothing after day d can reach a feature of an origin t >= d. No truth is read. SYNTHETIC."""

# ruff: noqa: E501  (long docstring and report lines)

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from deal_finance.pnl.canonical import load_clean

SERIES = ("inv_count", "inv_amount", "bank_count", "bank_in_usd", "bank_out_usd", "bank_net_usd", "erp_count", "erp_amount_usd", "inv_paid_amount", "inv_paid_count")
ENTITY_KEYS = {"invoices": ["invoice_no", "invoice_line"], "bank": ["bank_txn_id"], "erp": ["document_no"]}


def first_rows(df: pd.DataFrame, keys: list) -> pd.DataFrame:
    """One row per entity: the first recorded version (ties: file order). Rows with dq_use False are excluded first (duplicates, quarantined)."""
    d = df[df["dq_use"]].copy()
    d["_ord"] = np.arange(len(d))
    d = d.sort_values(["recorded_at", "_ord"], kind="stable")
    return d.drop_duplicates(keys, keep="first").drop(columns="_ord")


def paid_events(inv: pd.DataFrame) -> pd.DataFrame:
    """One row per invoice line that is paid: the FIRST version with payment_status Paid (its recorded_at is the day the system learned of the payment)."""
    d = inv[inv["dq_use"] & (inv["payment_status"] == "Paid")].copy()
    d["_ord"] = np.arange(len(d))
    d = d.sort_values(["recorded_at", "_ord"], kind="stable")
    return d.drop_duplicates(ENTITY_KEYS["invoices"], keep="first").drop(columns="_ord")


def build_first_release(frames: dict, skip_drop_kinds: tuple = ("history",)) -> pd.DataFrame:
    """Daily frame (every calendar day from the first to the last recorded day, zeros where nothing was recorded) with the columns of SERIES.
    Amounts: invoice amount_usd; bank and ERP amounts only for rows in USD (other currencies are counted, not summed: no FX is applied here).
    `skip_drop_kinds`: entities whose FIRST row came in a drop of one of these kinds are left out. The "history" drops are the backfill of the deals that were
    already open before the first business day of the world (a sparse, partial book), not days of business; the series starts at the first baseline drop."""
    inv = first_rows(frames["invoices"], ENTITY_KEYS["invoices"])
    bank = first_rows(frames["bank"], ENTITY_KEYS["bank"])
    erp = first_rows(frames["erp"], ENTITY_KEYS["erp"])
    inv, bank, erp = (d[~d["drop_kind"].isin(skip_drop_kinds)] for d in (inv, bank, erp))
    paid = paid_events(frames["invoices"])
    paid = paid[~paid["drop_kind"].isin(skip_drop_kinds)]
    days = pd.to_datetime(pd.concat([inv["recorded_at"], bank["recorded_at"], erp["recorded_at"], paid["recorded_at"]]))
    idx = pd.date_range(days.min().normalize(), days.max().normalize(), freq="D")

    def daily(df, value=None):
        s = pd.Series(1.0 if value is None else df[value].astype(float).to_numpy(), index=pd.to_datetime(df["recorded_at"]).dt.normalize())
        return s.groupby(level=0).sum().reindex(idx, fill_value=0.0)

    usd_b, usd_e = bank[bank["currency"] == "USD"], erp[erp["currency"] == "USD"]
    out = pd.DataFrame(index=idx)
    out["inv_count"] = daily(inv)
    out["inv_amount"] = daily(inv, "amount_usd")
    out["bank_count"] = daily(bank)
    out["bank_in_usd"] = daily(usd_b[usd_b["debit_credit"] == "C"], "amount")
    out["bank_out_usd"] = daily(usd_b[usd_b["debit_credit"] == "D"], "amount")
    out["bank_net_usd"] = out["bank_in_usd"] - out["bank_out_usd"]
    out["inv_paid_count"] = daily(paid)
    out["inv_paid_amount"] = daily(paid, "amount_usd")
    out["erp_count"] = daily(erp)
    out["erp_amount_usd"] = daily(usd_e.assign(amount=usd_e["amount"].abs()), "amount")
    out.index.name = "day"
    return out


def load_series(state_dir, skip_drop_kinds: tuple = ("history",)) -> pd.DataFrame:
    return build_first_release(load_clean(Path(state_dir)), skip_drop_kinds)


def cut_asof(frames: dict, t) -> dict:
    """The cleaned frames cut at origin t (rows recorded after t removed): what the system held on day t."""
    t = pd.Timestamp(t).date()
    out = dict(frames)
    for k in ("invoices", "bank", "erp"):
        d = frames[k]
        out[k] = d[d["recorded_at"] <= t]
    return out


def build_context(frames: dict, index: pd.DatetimeIndex) -> pd.DataFrame:
    """Market context for the ablation, as known on each day: the median of the USD/MT M+0 benchmark prices recorded on that day (carried forward on days without a quote), and its
    1-day and 7-day relative change. Only price rows recorded on or before a day enter that day's value. The synthetic world's own market layer, not the dashboard store."""
    pf = frames["price_feeds"] if "price_feeds" in frames else None
    if pf is None or not len(pf):
        return pd.DataFrame({"price_ret_1": 0.0, "price_ret_7": 0.0}, index=index)
    d = pf[pf["dq_use"] & (pf["curve_month"] == "M+0") & (pf["unit"] == "USD/MT")]
    s = pd.Series(d["price_usd_bbl_or_mt"].astype(float).to_numpy(), index=pd.to_datetime(d["recorded_at"]).dt.normalize()).groupby(level=0).median()
    s = s.reindex(pd.date_range(min(s.index.min(), index.min()), index.max(), freq="D")).ffill().bfill()
    out = pd.DataFrame({"price_ret_1": s.pct_change(1), "price_ret_7": s.pct_change(7)}).fillna(0.0)
    return out.reindex(index).fillna(0.0)

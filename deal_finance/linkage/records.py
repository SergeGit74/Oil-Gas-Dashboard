"""Record-level candidates for linkage (D1: link RECORDS, not rows). A record's versions (a trade's amendments, an invoice line
and its
"Paid" update, a voyage's events) are one candidate; every row of the record is mapped to it so duplicates and later versions
inherit.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

PURCHASE, SALE = "Physical Purchase", "Physical Sale"


def _dates(s: pd.Series) -> np.ndarray:
    """Days since the epoch as floats; a MISSING time is NaN, never the integer minimum (which polluted the lag band)."""
    t = pd.to_datetime(s)
    out = t.to_numpy("datetime64[D]").astype("int64").astype(float)
    out[np.asarray(t.isna())] = np.nan
    return out


def _first_by(df: pd.DataFrame, keys: list, order: list) -> pd.DataFrame:
    return df.sort_values(order, kind="stable").drop_duplicates(keys).reset_index(drop=True)


def _row_to_record(df: pd.DataFrame, key_cols: list, tag: str) -> dict:
    """{source_id: record key} for every row, used rows or not (a duplicate maps to the record of its original)."""
    out = {}
    for sid, *vals in zip(df["source_id"], *[df[c] for c in key_cols]):
        out[sid] = tag + "|" + "|".join(str(v) for v in vals)
    return out


def build_records(std: dict) -> dict:
    """Returns {name: DataFrame} of candidate records plus {'row_to_record': {table: {source_id: record key}}}."""
    inv = std["invoice_settlement"]
    use = inv[inv["dq_use"] & (inv["invoice_no"] != "")]
    lines = _first_by(use, ["invoice_no", "invoice_line"], ["recorded_at", "source_id"])
    lines = lines.assign(
        rec_key=["INVL|" + a + "|" + str(b) for a, b in zip(lines["invoice_no"], lines["invoice_line"])],
        date=_dates(lines["invoice_date"]) if len(lines) else np.array([], dtype="int64"),
        usd=lines["amount_usd"].astype(float) if len(lines) else np.array([]),
    )
    erp = std["erp_accounting"]
    ep = (
        erp[erp["dq_use"] & erp["description"].fillna("").astype(str).str.startswith("Final") & (erp["dr_cr"] == "D")]
        .sort_values(["recorded_at", "source_id"], kind="stable")
        .reset_index(drop=True)
    )
    ep = ep.assign(
        rec_key=["ERP|" + d for d in ep["document_no"]] if len(ep) else [],
        date=_dates(ep["posting_date"]) if len(ep) else [],
        amt=ep["amount"].astype(float) if len(ep) else [],
    )
    bank = std["bank_statements"]
    bu = (
        bank[bank["dq_use"] & (bank["debit_credit"] == "D") & (bank["reference"] == "INV settlement")]
        .sort_values(["value_date", "source_id"], kind="stable")
        .reset_index(drop=True)
    )
    bu = bu.assign(
        rec_key=["BANK|" + t for t in bu["bank_txn_id"]] if len(bu) else [],
        date=_dates(bu["value_date"]) if len(bu) else [],
        amt=bu["amount"].astype(float) if len(bu) else [],
    )
    bs = (
        bank[bank["dq_use"] & (bank["reference"] == "Deal settlement")]
        .sort_values(["value_date", "source_id"], kind="stable")
        .reset_index(drop=True)
    )
    bs = bs.assign(
        rec_key=["BANK|" + t for t in bs["bank_txn_id"]] if len(bs) else [],
        date=_dates(bs["value_date"]) if len(bs) else [],
        amt=bs["amount"].astype(float) if len(bs) else [],
    )
    trd = std["ctrm_etrm_trades"]
    tu = trd[trd["dq_use"] & trd["trade_type"].isin([PURCHASE, SALE]) & (trd["trade_id"] != "")].sort_values(
        ["recorded_at", "source_id"], kind="stable"
    )
    first_date = tu.groupby("trade_id")["trade_date"].min()
    # the last version carries the final price
    trades = tu.drop_duplicates("trade_id", keep="last").reset_index(drop=True)
    trades = trades.assign(
        rec_key=["TRD|" + t for t in trades["trade_id"]] if len(trades) else [],
        date=_dates(trades["trade_id"].map(first_date)) if len(trades) else [],
        value_cents=(
            np.round(trades["quantity_mt"].astype(float) * trades["price_usd_mt"].astype(float) * 100).astype("int64")
            if len(trades)
            else []
        ),
    )
    trm = std["terminal_events"]
    vu = trm[trm["dq_use"] & (trm["voyage_id"] != "")].sort_values(["event_time", "source_id"], kind="stable")
    first_ev = vu.groupby("voyage_id")["event_time"].min()
    voy = vu.drop_duplicates("voyage_id", keep="last").reset_index(drop=True)
    voy = voy.assign(
        rec_key=["VOY|" + v for v in voy["voyage_id"]] if len(voy) else [],
        date=_dates(voy["voyage_id"].map(first_ev)) if len(voy) else [],
    )
    # same format as rec_key
    r2r = {
        "invoice_settlement": _row_to_record(inv[inv["invoice_no"] != ""], ["invoice_no", "invoice_line"], "INVL"),
        "erp_accounting": {sid: "ERP|" + d for sid, d in zip(erp["source_id"], erp["document_no"])},
        "bank_statements": {sid: "BANK|" + t for sid, t in zip(bank["source_id"], bank["bank_txn_id"])},
        "ctrm_etrm_trades": {sid: "TRD|" + t for sid, t in zip(trd["source_id"], trd["trade_id"])},
        "terminal_events": {sid: "VOY|" + v for sid, v in zip(trm["source_id"], trm["voyage_id"])},
    }
    return {
        "lines": lines,
        "postings": ep,
        "payments": bu,
        "settlements": bs,
        "trades": trades,
        "voyages": voy,
        "row_to_record": r2r,
    }

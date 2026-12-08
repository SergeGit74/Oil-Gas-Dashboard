"""Typed clean rows -> raw string rows in the sample file layout.

Formats follow the samples: ISO dates, timestamps `YYYY-MM-DD HH:MM:SS`, amounts and prices with two decimals, quantities
as integers when whole. Hidden keys (`_uid`, `_rec`, `_deal`, `_kind`) travel with every row and never reach the files.
"""
from __future__ import annotations

import datetime as dt

from deal_finance.schemas.sources import SOURCE_CONTRACTS

HIDDEN = ("_uid", "_rec", "_deal", "_kind")
FILE_NAMES = {
    "ctrm_etrm_trades": "01_CTRM_ETRM_trades.csv", "erp_accounting": "02_ERP_accounting_entries.csv",
    "invoice_settlement": "03_invoice_settlement.csv", "bank_statements": "04_bank_statements.csv",
    "terminal_events": "05_terminal_events.csv", "price_feeds": "06_price_feeds.csv",
}
# column kinds: d date, t timestamp, m money/price (2 dp), n number (trimmed, up to 4 dp), i integer, s text
KINDS = {
    "ctrm_etrm_trades": {"trade_date": "d", "pricing_start": "d", "pricing_end": "d", "quantity_mt": "n", "price_usd_mt": "m",
                         "laytime_hours": "i"},
    "erp_accounting": {"posting_date": "d", "amount": "m"},
    "invoice_settlement": {"invoice_date": "d", "invoice_line": "i", "quantity": "n", "rate": "n", "amount_usd": "m",
                           "contract_rate": "n"},
    "bank_statements": {"value_date": "d", "amount": "m"},
    "terminal_events": {"event_time": "t", "quantity_mt": "n", "laytime_allowed_hr": "i", "actual_operation_hr": "n"},
    "price_feeds": {"timestamp": "d", "price_usd_bbl_or_mt": "m"},
}


def columns(table: str) -> tuple:
    return SOURCE_CONTRACTS[table].column_names


def fmt(value, kind: str) -> str:
    if value is None:
        return ""
    if kind == "d":
        return value.isoformat() if isinstance(value, dt.date) else str(value)
    if kind == "t":
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if kind == "m":
        return f"{float(value):.2f}"
    if kind == "i":
        return str(int(round(float(value))))
    if kind == "n":
        v = float(value)
        if abs(v - round(v)) < 1e-9:
            return str(int(round(v)))
        return f"{v:.4f}".rstrip("0").rstrip(".")
    return str(value)


def to_raw(table: str, row: dict) -> dict:
    kinds = KINDS[table]
    out = {c: fmt(row.get(c), kinds.get(c, "s")) for c in columns(table)}
    for h in HIDDEN:
        out[h] = row[h]
    return out

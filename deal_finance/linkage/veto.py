"""The id veto's evidence: a MULTIPLICITY test that uses no id (frozen policy: config linkage.veto, log rows 26 to 28).

For a group of rows that compete for ids (they share the key fields), count the counterpart records that gate to the group's key
by amount
(or quantity), party name and date band (the linkage gates), counting only those whose deal id does NOT conflict with the
group's: a blank deal
id is "missing", never "disagree", and an established conflicting id is not evidence (variant B). Compare with the potential
records: the
distinct ids in the group plus one if a blank-id row is present.
  counterparts >= potential records (>= 2)  -> VETO     several records, not one record with a damaged id
  counterparts == 1 and potential >= 2      -> CONFIRM  one record, so one id is damaged
  otherwise                                 -> NO EVIDENCE (no counterpart visible yet, a date unknown, or no counterpart type)
Reach: invoices, Physical Purchase and Sale trades, voyages. OUTSIDE reach: ERP documents and Freight and Paper Hedge trade rows
(no counterpart
type here): they keep the checkpoint 2 behaviour. The counts are made BEFORE an id repair is applied.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from deal_finance.linkage import engine as E
from deal_finance.linkage.records import _dates, build_records
from deal_finance.quality.ids import SPECS


class Veto:
    def __init__(self, counts: dict, mode: str = "positive"):
        self.counts = counts  # {table: {group key tuple: counterpart count, or None = no counterpart type}}
        self.strict = mode == "strict"
        self.mode = mode

    def evidence(self, table: str, key, ids: set, has_blank: bool) -> tuple:
        n = len(ids) + (1 if has_blank else 0)
        c = self.counts.get(table, {}).get(key, "unseen")
        if c == "unseen" or c is None:
            return "NO EVIDENCE", None, n
        if n >= 2 and c >= n:
            return "VETO", int(c), n
        if n >= 2 and c == 1:
            return "CONFIRM", int(c), n
        return "NO EVIDENCE", int(c), n


def _gate(p) -> tuple:
    """(gate matrix, deal-level matrix) of a linkage problem, in chunks."""
    E.learn_band(p)
    p.prepare()
    gates, deals = [], []
    for lo, hi in E._chunks(len(p.left)):
        f, lag = p.raw(lo, hi)
        gates.append(p.gate(p.finalize(f, lag)))
        deals.append(f["deal"])
    if not gates:
        return np.zeros((0, len(p.right)), bool), np.zeros((0, len(p.right)), int)
    return np.vstack(gates), np.vstack(deals)


def _groups(std: dict, table: str):
    df = std[table]
    df = df[df["dq_use"]]
    return df.groupby(SPECS[table]["key"], dropna=False, sort=False)


def _first_date(series: pd.Series) -> float:
    """The earliest KNOWN date of a group (one missing time must not make the whole group undated); NaN if none is known."""
    d = _dates(series.reset_index(drop=True))
    return float(np.nanmin(d)) if np.isfinite(d).any() else np.nan


def build_veto(std: dict, cfg: dict, fx_table: pd.DataFrame, mode: str = "positive") -> Veto:
    """Count the counterparts of every group of the four tables, from the standardised frames BEFORE the id repair."""
    rec = build_records(std)
    counts: dict = {t: {} for t in SPECS}
    # ---- invoices: counterparts are the ERP invoice postings that gate to the group (the L3 gate), deal-aware
    rows, keys = [], []
    for key, grp in _groups(std, "invoice_settlement"):
        keys.append(key)
        rows.append(
            {
                "rec_key": f"G{len(rows)}",
                "date": _first_date(grp["invoice_date"]),
                "usd": float(grp["amount_usd"].iloc[0]),
                "vendor": grp["vendor"].iloc[0],
                "deal_id": grp["deal_id"].iloc[0],
                "recorded_at": grp["recorded_at"].iloc[0],
                "source_id": grp["source_id"].iloc[0],
            }
        )
    if rows and len(rec["postings"]):
        g, k = _gate(E.L3(pd.DataFrame(rows), rec["postings"], cfg, fx_table))
        for i, key in enumerate(keys):
            counts["invoice_settlement"][key] = int((g[i] & (k[i] != 2)).sum())
    # ---- ERP documents: only the Final-invoice postings have a counterpart (the invoice lines that gate to them); the rest have
    # no type
    rows, keys = [], []
    for key, grp in _groups(std, "erp_accounting"):
        if str(grp["description"].iloc[0]).startswith("Final") and grp["dr_cr"].iloc[0] == "D":
            keys.append(key)
            rows.append(
                {
                    "rec_key": f"G{len(rows)}",
                    "date": _first_date(grp["posting_date"]),
                    "amt": float(grp["amount"].iloc[0]),
                    "currency": grp["currency"].iloc[0],
                    "vendor_customer": grp["vendor_customer"].iloc[0],
                    "deal_id": grp["deal_id"].iloc[0],
                    "recorded_at": grp["recorded_at"].iloc[0],
                    "source_id": grp["source_id"].iloc[0],
                }
            )
        else:
            counts["erp_accounting"][key] = None
    if rows and len(rec["lines"]):
        g, k = _gate(E.L3(rec["lines"], pd.DataFrame(rows), cfg, fx_table))
        for j, key in enumerate(keys):
            counts["erp_accounting"][key] = int((g[:, j] & (k[:, j] != 2)).sum())
    # ---- trade lines: Physical Purchase and Sale have voyage counterparts (the L1 gate); Freight and Paper Hedge have none here
    rows, keys = [], []
    for key, grp in _groups(std, "ctrm_etrm_trades"):
        if grp["trade_type"].iloc[0] in ("Physical Purchase", "Physical Sale"):
            keys.append(key)
            rows.append(
                {
                    "rec_key": f"G{len(rows)}",
                    "date": _first_date(grp["trade_date"]),
                    "quantity_mt": float(grp["quantity_mt"].iloc[0]),
                    "deal_id": grp["deal_id"].iloc[0],
                }
            )
        else:
            counts["ctrm_etrm_trades"][key] = None
    if rows and len(rec["voyages"]):
        g, k = _gate(E.L1(pd.DataFrame(rows), rec["voyages"], cfg))
        for i, key in enumerate(keys):
            counts["ctrm_etrm_trades"][key] = int((g[i] & (k[i] != 2)).sum())
    # ---- voyages: counterparts are the PURCHASE trade lines (one per lot), so a voyage's buy and sell lines do not count twice
    rows, keys = [], []
    for key, grp in _groups(std, "terminal_events"):
        keys.append(key)
        rows.append(
            {
                "rec_key": f"G{len(rows)}",
                "date": _first_date(grp["event_time"]),
                "quantity_mt": float(grp["quantity_mt"].iloc[0]),
                "deal_id": grp["deal_id"].iloc[0],
            }
        )
    purchases = rec["trades"][rec["trades"]["trade_type"] == "Physical Purchase"].reset_index(drop=True)
    if rows and len(purchases):
        g, k = _gate(E.L1(purchases, pd.DataFrame(rows), cfg))
        for j, key in enumerate(keys):
            counts["terminal_events"][key] = int((g[:, j] & (k[:, j] != 2)).sum())
    return Veto(counts, mode)

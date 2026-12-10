"""The pattern classification of WRONG id repairs, FIXED BEFORE the first 3e scoring run (docs/VERIFICATION_LOG.md, row 29, with
the file's hash).

A repair (or a repair the veto held back) is WRONG when the id it writes, or would have written, differs from the clean id. Each
wrong repair
falls in exactly ONE bucket, tested in this order (`before` is the id as it stood, `written` the id written or proposed, `clean`
the true id,
`real_ids` the clean ids of every record of the table):
  P4_id_replaced_by_deal_id   the table is the trades table and `before` looks like a deal id (starts with "DL-"): the id-reuse
  damage.
  P2_overwrote_a_correct_id   `before` equals `clean`: the row was fine and the repair changed it (the false repair on an
  undamaged cell; typically
                              a majority id that belongs to the neighbouring record).
  P1_blank_filled_from_other  `before` is blank and `written` is the clean id of ANOTHER record.
  P3_donor_damaged            `written` is not the clean id of any record: the id it was taken from was itself damaged.
  other                       anything else (for example a damaged id repaired onto another record's real id).
Evaluation code only: it reads clean ids, which come from the truth.
"""
from __future__ import annotations

import re

PATTERNS = ("P4_id_replaced_by_deal_id", "P2_overwrote_a_correct_id", "P1_blank_filled_from_other", "P3_donor_damaged", "other")
DEAL_ID = re.compile(r"^DL-\d+")
REACH_TRADE_TYPES = ("Physical Purchase", "Physical Sale")


def classify_wrong_repair(before: str, written: str, clean: str, table: str, real_ids: set) -> str:
    """The bucket of ONE wrong repair; the caller has checked that `written != clean`."""
    if table == "ctrm_etrm_trades" and DEAL_ID.match(before or ""):
        return "P4_id_replaced_by_deal_id"
    if before == clean:
        return "P2_overwrote_a_correct_id"
    if before == "" and written in real_ids:
        return "P1_blank_filled_from_other"
    if written not in real_ids:
        return "P3_donor_damaged"
    return "other"


def inside_reach(table: str, trade_type: str | None = None) -> bool:
    """Is the table inside the veto's reach? Invoices, Physical Purchase and Sale trade lines and voyages are; ERP documents,
Freight and Paper
    Hedge trade rows are not (no counterpart type)."""
    if table in ("invoice_settlement", "terminal_events"):
        return True
    return table == "ctrm_etrm_trades" and trade_type in REACH_TRADE_TYPES

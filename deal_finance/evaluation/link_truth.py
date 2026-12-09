"""Link truth, expanded into row pairs for scoring a linker (evaluation code: it reads the truth through truth_reader).

The generator writes MEMBER rows of linked records (`links.parquet`); a link between two rows is a pair of members of one group
whose roles are paired below. Copies made by the mess operators carry the uid of their original plus a `#dup...` suffix, so a copy
inherits the links of its original (strip the suffix before looking a row up).

A group's members land on different days (an invoice, then its payment weeks later). A member row is stored on the day its
row is recorded, so a world built only to day D holds the members recorded by D: a group can be INCOMPLETE until its last member
day has been built. Score a linker only against pairs whose rows are both recorded by the day being scored (as-of).
"""
from __future__ import annotations

import pandas as pd

# link type -> list of (role a, role b): every member with role a is linked to every member with role b in the same group
ROLE_PAIRS = {
    "L1": [("trade_buy", "voyage_event"), ("trade_sell", "voyage_event")],
    "L2": [("freight_trade", "invoice_line"), ("freight_trade", "invoice_update")],
    "L3": [("invoice_line", "erp_accrual"), ("invoice_line", "erp_reversal"), ("invoice_line", "erp_invoice"),
           ("invoice_line", "invoice_update")],
    "L4": [("payment", "invoice_line")],
    "L5": [("payment", "erp_fx")],
    "L6": [("settlement", "trade_buy"), ("settlement", "trade_sell"), ("settlement", "erp_revenue")],
}


def base_uid(uid: str) -> str:
    """The uid of the original row (a mess-operator copy is `<uid>#dup...`)."""
    return uid.split("#")[0]


def link_pairs(links: pd.DataFrame) -> pd.DataFrame:
    """One row per linked pair: link_type, link_id, uid_a, role_a, uid_b, role_b, share, deal_id."""
    out = []
    if links.empty:
        return pd.DataFrame(columns=["link_type", "link_id", "uid_a", "role_a", "uid_b", "role_b", "share", "deal_id"])
    for (ltype, lid), g in links.groupby(["link_type", "link_id"], sort=False):
        for ra, rb in ROLE_PAIRS[ltype]:
            for a in g[g["role"] == ra].itertuples():
                for b in g[g["role"] == rb].itertuples():
                    out.append({"link_type": ltype, "link_id": lid, "uid_a": a.uid, "role_a": ra, "uid_b": b.uid, "role_b": rb,
                                "share": a.share if a.share == a.share else b.share, "deal_id": a.deal_id})
    return pd.DataFrame(out)

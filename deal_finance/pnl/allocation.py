"""Versioned allocation bases (config/allocation_bases/v1.yaml, v2.yaml). A SHARED cost is a cost line that has a vendor but no
deal id; it is split across the
deals that the same vendor also serves: v1 by loaded volume, v2 by days in use (invoice quantity in DAY units for the vendor,
volume as the fallback). The rest
of a cost (already booked to a deal) is never split. A P&L figure always names its basis. SYNTHETIC; to validate with a
practitioner (docs/DOMAIN_ASSUMPTIONS.md)."""

from __future__ import annotations

import pandas as pd

from deal_finance.settings import load_yaml


def basis(version: str) -> dict:
    return load_yaml(f"allocation_bases/{version}.yaml")


def allocate_shared(shared: pd.DataFrame, served: pd.DataFrame, version: str) -> tuple:
    """`shared`: rows (vendor, line, amount). `served`: rows (deal_id, vendor, quantity_mt, days) for the deals each vendor also
    serves.
        Returns (allocated rows [deal_id, vendor, line, amount, basis, share], unallocated rows). The allocated amounts add up to
        the shared amount per row."""
    b = basis(version)
    rule = b["rule"]
    out, left = [], []
    for r in shared.itertuples(index=False):
        s = served[served["vendor"] == r.vendor]
        if s.empty or r.line not in b["applies_to"]:
            left.append(
                {
                    "vendor": r.vendor,
                    "line": r.line,
                    "amount": r.amount,
                    "reason": "no deal served by this vendor" if s.empty else "line not in the basis",
                }
            )
            continue
        w = s["quantity_mt"].astype(float)
        if rule == "by_days" and (s["days"].fillna(0) > 0).all():
            w = s["days"].astype(float)
        share = w / w.sum()
        for d, sh in zip(s["deal_id"], share):
            out.append(
                {
                    "deal_id": d,
                    "vendor": r.vendor,
                    "line": r.line,
                    "amount": float(r.amount) * float(sh),
                    "basis": version,
                    "share": float(sh),
                }
            )
    return pd.DataFrame(out, columns=["deal_id", "vendor", "line", "amount", "basis", "share"]), pd.DataFrame(
        left, columns=["vendor", "line", "amount", "reason"]
    )


# ------------------------------------------------------------------ lots and the net-zero reallocation shift (Phase 3B step 5)
def reallocation_pairs(erp: pd.DataFrame) -> list:
    """Net-zero reallocation pairs in the (as-of) ERP postings: two 'Cost reallocation' postings of the same amount, one debit
and one credit, on different deals and
    the same posting date. Returns [{'from_deal', 'to_deal', 'amount', 'date', 'documents'}]: the debited deal GAINS cost, the
    credited deal LOSES it (cost moves from the
    credited deal to the debited deal). Pairs that are not equal and opposite are not shifts (they stay in the deal's
    reallocation line as booked)."""
    r = erp[erp["description"].astype(str).eq("Cost reallocation") & (erp["deal_id"].astype(str) != "")]
    out, used = [], set()
    for d in r[r["dr_cr"] == "D"].itertuples():
        m = r[(r["dr_cr"] == "C") & (r["deal_id"] != d.deal_id) & ((r["amount"] - d.amount).abs() < 0.005)
              & (r["posting_date"] == d.posting_date)]
        m = m[~m["document_no"].isin(used)]
        if len(m) >= 1:
            c = m.iloc[0]
            used.add(c["document_no"])
            out.append({"to_deal": d.deal_id, "from_deal": c["deal_id"], "amount": float(d.amount), "date": d.posting_date,
                        "documents": [d.document_no, c["document_no"]]})
    return out


def lot_weights(lots: pd.DataFrame, version: str) -> pd.Series:
    """Share of a deal-level amount per lot. `lots`: rows (lot, quantity_mt, days). v1: by quantity. v2: by days when every lot
has days > 0, else by quantity."""
    b = basis(version)
    w = lots["quantity_mt"].astype(float)
    if b["rule"] == "by_days" and (lots["days"].fillna(0) > 0).all():
        w = lots["days"].astype(float)
    return pd.Series((w / w.sum()).values, index=lots["lot"].values)


def reallocation_walk(pairs: list, lots_by_deal: dict, version: str, as_of) -> pd.DataFrame:
    """The shift as the as-of walk shows it, per deal and lot, under one allocation basis: nothing before the posting date, then
the pair's amount split over each deal's lots.
    The sum over both deals is zero under every basis (net-zero); the split over lots is what the basis changes."""
    rows = []
    for p in pairs:
        if pd.Timestamp(p["date"]) > pd.Timestamp(as_of):
            continue
        for deal, sign in ((p["to_deal"], +1.0), (p["from_deal"], -1.0)):
            lots = lots_by_deal.get(deal)
            if lots is None or lots.empty:
                rows.append({"deal_id": deal, "lot": None, "amount": sign * p["amount"], "basis": version, "share": 1.0})
                continue
            for lot, sh in lot_weights(lots, version).items():
                rows.append({"deal_id": deal, "lot": lot, "amount": sign * p["amount"] * float(sh), "basis": version,
                             "share": float(sh)})
    return pd.DataFrame(rows, columns=["deal_id", "lot", "amount", "basis", "share"])

"""L2a: freight invoice line <-> freight trade line, and the unlabelled accrual evidence check. Phase 3, step 1. SYNTHETIC. No
truth store is read here.

L2a pairs inside one deal and one quantity class. A class with one trade line and one invoice line is a unique pairing (AUTO). A
class of EQUAL lots (the
freight lines of a multi-lot deal have the same quantity) is ordered: trade lines by the completion date of their lot's voyage
(from the L1 links and the
terminal events; fallback: trade line key), invoice lines by line number. The tie-breaker is the voyage completion date: if it
agrees with the trade-line
order the pairing is AUTO, if it disagrees or a date is missing the pairing is REVIEW and both orderings are in the reason. Sets
and numbers: config
linkage.l2 (frozen before scoring, log row 37). The demurrage version (L2b) is NOT built (decision D5)."""

from __future__ import annotations

import pandas as pd

from deal_finance.settings import load_yaml


def _completion_dates(frames: dict, links: pd.DataFrame) -> dict:
    """trade line key (physical lots) -> completion date of its linked voyage (the latest event time of that voyage)."""
    te = frames["terminal"]
    te = te[te["dq_use"] & (te["voyage_id"].astype(str) != "")]
    done = te.groupby("voyage_id")["event_time"].max()
    out = {}
    if links is not None and len(links):
        l1 = links[links["link_type"] == "L1"]
        for left, right in zip(l1["left_record"], l1["right_record"]):
            v = str(right).replace("VOY|", "")
            if v in done.index:
                out[str(left).replace("TRD|", "")] = done[v]
    return out


def l2a_freight(
    can_frames: dict, links: pd.DataFrame, trades: pd.DataFrame, invoices: pd.DataFrame, cfg: dict | None = None
) -> tuple:
    """`trades` and `invoices` are the latest versions as of a day (Canonical.as_of). Returns (links frame, evidence dict)."""
    cfg = cfg or load_yaml("quality.yaml")["linkage"]["l2"]
    tol = float(cfg["quantity_tolerance_mt"])
    done = _completion_dates(can_frames, links)
    purchases = trades[trades["trade_type"] == "Physical Purchase"]
    fr = trades[trades["trade_type"] == "Freight"]
    fi = invoices[(invoices["service"] == "Freight") & (invoices["deal_id"].astype(str) != "")]
    rows, ev = (
        [],
        {
            "deals_with_freight": 0,
            "unique": 0,
            "equal_lots_classes": 0,
            "equal_lots_with_all_dates": 0,
            "equal_lots_order_disagrees": 0,
            "count_mismatch_classes": 0,
            "trade_lines": int(len(fr)),
            "invoice_lines": int(len(fi)),
        },
    )
    for deal, ft in fr.groupby("deal_id"):
        it = fi[fi["deal_id"] == deal]
        if it.empty:
            continue
        ev["deals_with_freight"] += 1
        lots = list(purchases[purchases["deal_id"] == deal].sort_values("trade_line_key")["trade_line_key"])
        ft = ft.sort_values("trade_line_key")
        ft = ft.assign(lot=[lots[k] if k < len(lots) else None for k in range(len(ft))])
        for qty, grp in ft.groupby(ft["quantity_mt"].round(0)):
            inv = it[(it["quantity"] - qty).abs() <= tol].sort_values(["invoice_line", "invoice_date"])
            m, k = len(grp), len(inv)
            if m == 0 or k == 0:
                continue
            if m == 1 and k == 1:
                ev["unique"] += 1
                pairs = [(grp.iloc[0], inv.iloc[0], "auto", "unique by deal and quantity")]
            else:
                dates = [done.get(x) for x in grp["lot"]]
                have = all(d is not None and d == d for d in dates) and m == k
                by_key = list(grp["trade_line_key"])
                by_date = list(grp.assign(d=dates).sort_values(["d", "trade_line_key"])["trade_line_key"]) if have else by_key
                if m == k:
                    ev["equal_lots_classes"] += 1
                    ev["equal_lots_with_all_dates"] += int(have)
                    ev["equal_lots_order_disagrees"] += int(have and by_date != by_key)
                else:
                    ev["count_mismatch_classes"] += 1
                order = by_date
                band, why = (
                    ("auto", "equal lots, completion-date order agrees with trade-line order")
                    if (m == k and have and by_date == by_key)
                    else (
                        "review",
                        "equal lots, completion-date order differs from trade-line order"
                        if (m == k and have)
                        else "equal lots, no completion date for every lot: ordinal pairing"
                        if m == k
                        else "different number of trade and invoice lines",
                    )
                )
                gi = grp.set_index("trade_line_key")
                pairs = [(gi.loc[tk], inv.iloc[n], band, why) for n, tk in enumerate(order[:k])]
            for t, i, band, why in pairs:
                rows.append(
                    {
                        "link_type": "L2a",
                        "left_record": "TRD|" + str(t["trade_line_key"] if "trade_line_key" in t else t.name),
                        "right_record": "INVL|" + "|".join(map(str, (deal, i["invoice_line"], i["invoice_date"]))),
                        "left_source_id": t["source_id"],
                        "right_source_id": i["source_id"],
                        "deal_id": deal,
                        "band": band,
                        "reason": why,
                    }
                )
    return pd.DataFrame(rows), ev


def accrual_evidence(erp: pd.DataFrame, cfg: dict | None = None) -> dict:
    """UNLABELLED evidence for the accrual -> invoice link per lot via the reversal: how many accruals are reversed, and how
    many reversals have a final
        invoice posting of the same deal and vendor within the window. Counts only; it links nothing."""
    cfg = cfg or load_yaml("quality.yaml")["linkage"]["l2"]
    win = int(cfg["accrual_window_days"])
    e = erp[erp["dq_use"]]
    acc = e[e["description"].astype(str).str.endswith("accrual") | (e["description"] == "Storage")]
    acc = acc[~acc["document_no"].astype(str).str.endswith("-REV")]
    rev = e[e["document_no"].astype(str).str.endswith("-REV")]
    final = e[e["description"].astype(str).str.startswith("Final ")]
    rev_of = {str(d)[:-4] for d in rev["document_no"]}
    n_rev = int(acc["document_no"].isin(rev_of).sum())
    hits = 0
    for r in rev.itertuples():
        f = final[(final["deal_id"] == r.deal_id) & (final["vendor_customer"] == r.vendor_customer)]
        if len(f) and ((pd.to_datetime(f["posting_date"]) - pd.to_datetime(r.posting_date)).abs().dt.days <= win).any():
            hits += 1
    return {
        "accruals": int(len(acc)),
        "accruals_with_reversal": n_rev,
        "reversals": int(len(rev)),
        "reversals_with_final_posting_in_window": hits,
        "window_days": win,
    }

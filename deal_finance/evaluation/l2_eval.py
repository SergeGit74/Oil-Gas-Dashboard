"""Scoring L2a against the link truth (evaluation code: the only place that reads the truth for L2). Pair = (trade line key,
invoice row source id of the latest
version); it is TRUE when a truth L2 group (one lot: its freight trade rows and the freight invoice rows and updates of that
lot) holds both. Recall is over
the groups whose trade line and freight invoice line are both present in the frames as of the day (findable). Precision and
recall have the count behind them."""

from __future__ import annotations

import pandas as pd

from deal_finance.evaluation.link_eval import Truth, _rate


def truth_groups(truth: Truth, trades: pd.DataFrame, invoices: pd.DataFrame, day) -> list:
    """[(set of trade line keys, set of freight invoice source ids)] per truth L2 group recorded by `day`."""
    key_of = dict(zip(trades["source_id"], trades["trade_line_key"]))
    freight = set(invoices[invoices["service"] == "Freight"]["source_id"])
    tl = truth.links[(truth.links["link_type"] == "L2") & (truth.links["drop_date"] <= str(day))]
    out = []
    for _, g in tl.groupby("link_id"):
        keys = {key_of.get(truth.sid(u)) for u in g[g["role"] == "freight_trade"]["uid"]} - {None}
        sids = {truth.sid(u) for u in g[g["role"].isin(["invoice_line", "invoice_update"])]["uid"]} & freight
        if keys and sids:
            out.append((keys, sids))
    return out


def score_l2a(
    truth: Truth, frames: dict, links: pd.DataFrame, latest_trades: pd.DataFrame, latest_invoices: pd.DataFrame, day
) -> dict:
    groups = truth_groups(truth, frames["trades"], frames["invoices"], day)
    lt, li = set(latest_trades["trade_line_key"]), set(latest_invoices[latest_invoices["service"] == "Freight"]["source_id"])
    findable = [(k, s) for k, s in groups if k & lt and s & li]

    def true_pair(trade_key, sid):
        return any(trade_key in k and sid in s for k, s in groups)

    out = {"truth_groups": len(groups), "findable_groups": len(findable)}
    for name, bands in (("auto", {"auto"}), ("auto_review", {"auto", "review"})):
        sub = links[links["band"].isin(bands)] if len(links) else links
        n = len(sub)
        ok = sum(true_pair(str(r).replace("TRD|", ""), s) for r, s in zip(sub["left_record"], sub["right_source_id"])) if n else 0
        hit = 0
        for k, s in findable:
            if n and any(
                (str(r).replace("TRD|", "") in k and sid in s) for r, sid in zip(sub["left_record"], sub["right_source_id"])
            ):
                hit += 1
        out[name] = {
            "n": int(n),
            "true": int(ok),
            "precision": _rate(ok, n),
            "found": hit,
            "of": len(findable),
            "recall": _rate(hit, len(findable)),
        }
    return out

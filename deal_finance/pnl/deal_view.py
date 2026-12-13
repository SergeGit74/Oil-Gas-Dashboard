"""The deal financial view and the bridge, computed from the CLEANED tables as of a date. SYNTHETIC. No truth store is read here.

Netback (USD per tonne of loaded quantity) = (sale - purchase - freight - storage - inspection - agency - demurrage - claims -
FX - reallocation - other) / Q.
Each cost line takes the first source that has it (config pnl.yaml deal_view.source_priority) and records which: an invoice
line, an ERP posting
(accruals that have a reversal are ignored), or the trade estimate. The entry view uses the FIRST recorded version of every
line, the final view the latest.
"""

from __future__ import annotations

import pandas as pd

from deal_finance.assumptions import market_assumptions as ma
from deal_finance.pnl import erp_pairing
from deal_finance.pnl.canonical import SERVICE_LINE, Canonical, _day
from deal_finance.settings import load_yaml

LINES = ("freight", "storage", "inspection", "agency", "demurrage", "claim", "fx", "reallocation", "other")


def _usd(amount, currency, valid_date, fx, T) -> float:
    if currency in ("USD", "", None):
        return float(amount)
    v = ma.to_usd(float(amount), currency, fx, valid_date, pd.Timestamp(_day(T)) + pd.Timedelta(days=1))
    return float(v) if v is not None else float("nan")


def _signed(row, fx, T) -> float:
    a = _usd(row.amount, row.currency, row.posting_date, fx, T)
    return a if row.dr_cr == "D" else -a  # a debit is a cost, a credit reduces it


def erp_lines(erp: pd.DataFrame, fx, T) -> pd.DataFrame:
    """ERP postings that are cost lines in USD with a signed amount, as (deal_id, line, amount, source, ref). Accruals with a
    reversal are dropped."""
    if erp.empty:
        return pd.DataFrame(columns=["deal_id", "line", "amount", "source", "ref", "recorded_at"])
    rev = {d[:-4] for d in erp["document_no"] if str(d).endswith("-REV")}
    by_number, by_content = erp_pairing.pairs(erp) if erp_pairing.enabled() else ({}, {})
    content_reversals, content_accruals = set(by_content), set(by_content.values())
    rows = []
    for r in erp.itertuples(index=False):
        d = str(r.description)
        if r.deal_id in ("", None) or d == "Revenue" or str(r.document_no).endswith("-REV") or r.source_id in content_reversals:
            continue
        acct = str(r.gl_account)
        if d == "FX revaluation":
            line, src = "fx", "erp_posting"
        elif d == "Cost reallocation":
            line, src = "reallocation", "erp_posting"
        elif d == "Claim provision":
            line, src = "claim", "erp_posting"
        elif d.endswith("accrual") or d == "Storage":
            if r.document_no in rev or r.source_id in content_accruals:
                continue
            line = (
                "freight"
                if "Freight" in acct
                else "demurrage"
                if "Demurrage" in acct
                else "storage"
                if "Storage" in acct
                else "other"
            )
            src = "erp_accrual"
        elif d.startswith("Final "):
            line = (
                "freight"
                if "freight" in d
                else "storage"
                if "storage" in d
                else "demurrage"
                if "demurrage" in d
                else "inspection"
                if "inspection" in d
                else "agency"
                if "agency" in d
                else "other"
            )
            src = "erp_posting"
        else:
            line, src = "other", "erp_posting"
        rows.append((r.deal_id, line, _signed(r, fx, T), src, r.document_no, r.recorded_at))
    return pd.DataFrame(rows, columns=["deal_id", "line", "amount", "source", "ref", "recorded_at"])


def invoice_lines(inv: pd.DataFrame) -> pd.DataFrame:
    if inv.empty:
        return pd.DataFrame(columns=["deal_id", "line", "amount", "source", "ref", "recorded_at"])
    d = inv[inv["deal_id"].astype(str) != ""]
    return pd.DataFrame(
        {
            "deal_id": d["deal_id"],
            "line": d["service"].map(SERVICE_LINE).fillna("other"),
            "amount": d["amount_usd"].astype(float),
            "source": "invoice",
            "ref": d["invoice_no"].astype(str),
            "recorded_at": d["recorded_at"],
        }
    )


def all_lines(inv: pd.DataFrame, erp: pd.DataFrame, trades: pd.DataFrame, fx, T) -> pd.DataFrame:
    """Every cost line from every source (invoice, ERP posting or accrual, trade freight estimate), with its priority; nothing
    is chosen yet."""
    src = pd.concat([invoice_lines(inv), erp_lines(erp, fx, T)], ignore_index=True)
    fr = trades[trades["trade_type"] == "Freight"]
    est = pd.DataFrame(
        {
            "deal_id": fr["deal_id"],
            "line": "freight",
            "amount": fr["quantity_mt"] * fr["price_usd_mt"],
            "source": "trade_estimate",
            "ref": fr["trade_line_key"].astype(str),
            "recorded_at": fr["recorded_at"],
        }
    )
    allr = pd.concat([src, est], ignore_index=True)
    allr = allr[allr["amount"].notna() & (allr["deal_id"].astype(str) != "")]
    prio = {s: i for i, s in enumerate(load_yaml("pnl.yaml")["deal_view"]["source_priority"])}
    allr["prio"] = allr["source"].map(prio)
    return allr


def cost_lines(inv: pd.DataFrame, erp: pd.DataFrame, trades: pd.DataFrame, fx, T) -> pd.DataFrame:
    """One row per (deal, line, source): invoice > ERP posting > ERP accrual > trade estimate; the first source with a line wins
    for that line."""
    allr = all_lines(inv, erp, trades, fx, T)
    # fx / reallocation / claim lines are signed adjustments, not alternative sources: they always add
    adj = allr[allr["line"].isin(["fx", "reallocation", "claim"])]
    base = allr[~allr["line"].isin(["fx", "reallocation", "claim"])]
    best = base.groupby(["deal_id", "line"])["prio"].transform("min")
    return pd.concat([base[base["prio"] == best], adj], ignore_index=True).drop(columns="prio")


def deal_summary(can: Canonical, T, fx, basis: str = "v1") -> pd.DataFrame:
    """Per deal as of T: quantity, revenue, purchase, the cost lines, margins and a state. `basis` names the allocation basis
    (see allocation())."""
    cur = can.as_of(T)
    tr = cur["trades"]
    sale = tr[tr["trade_type"] == "Physical Sale"]
    pur = tr[tr["trade_type"] == "Physical Purchase"]
    q = sale.groupby("deal_id")["quantity_mt"].sum().rename("quantity_mt")
    rev = (sale["quantity_mt"] * sale["price_usd_mt"]).groupby(sale["deal_id"]).sum().rename("revenue")
    pc = (pur["quantity_mt"] * pur["price_usd_mt"]).groupby(pur["deal_id"]).sum().rename("purchase_cost")
    lines = cost_lines(cur["invoices"], cur["erp"], tr, fx, T)
    wide = (
        lines.pivot_table(index="deal_id", columns="line", values="amount", aggfunc="sum")
        .reindex(columns=list(LINES))
        .fillna(0.0)
    )
    out = pd.concat([q, rev, pc, wide], axis=1).fillna(0.0)
    out = out[out["quantity_mt"] > 0]
    out["total_cost"] = out["purchase_cost"] + wide.reindex(out.index).sum(axis=1)
    out["gross_margin"] = out["revenue"] - out["total_cost"]
    out["margin_per_tonne"] = out["gross_margin"] / out["quantity_mt"]
    status = tr.groupby("deal_id")["status"].agg(
        lambda s: "final" if (s == "Settled").all() else "estimated_final" if (s != "Provisional").any() else "provisional"
    )
    out["state"] = status.reindex(out.index)
    out["allocation_basis"] = basis
    return out.reset_index().rename(columns={"index": "deal_id"})

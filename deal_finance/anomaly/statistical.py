"""Phase 5 statistical layer: modified z-scores (median / MAD) on quantities the rules also look at. Gives a second method and a robust score; detects what a fixed tolerance misses."""

# ruff: noqa: E501
from __future__ import annotations

import numpy as np
import pandas as pd

from deal_finance.anomaly.rules import _frame, _inv_id


def modified_z(x: pd.Series) -> pd.Series:
    med = x.median()
    mad = (x - med).abs().median()
    if not mad or mad != mad:
        return pd.Series(0.0, index=x.index)
    return 0.6745 * (x - med) / mad


def stat_rate_vs_vendor(inv: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """The invoiced rate relative to the contract rate, as a modified z-score over all lines of the same service."""
    thr = float(cfg["rules"]["statistical"]["modified_z_threshold"])
    d = inv[(inv["contract_rate"] > 0) & (inv["rate"] > 0)].copy()
    d["ratio"] = np.log(d["rate"] / d["contract_rate"])
    rows = []
    for _, g in d.groupby("service"):
        z = modified_z(g["ratio"])
        for idx in z[z.abs() > thr].index:
            r = g.loc[idx]
            rows.append(("invoice_settlement", r["source_id"], "", f"{r['invoice_no']}-{int(r['invoice_line'])}", r["deal_id"], "invoice_settlement", "invoice_rate_vs_contract", float(abs(z[idx])), "statistical_mad",
                         float(r["contract_rate"]), float(r["rate"]), float(r["rate"] - r["contract_rate"]), float((r["rate"] - r["contract_rate"]) * r["quantity"]), f"modified z-score {z[idx]:+.1f} of the rate against the contract rate within {r['service']}"))
    return _frame(rows)


def stat_class_level(inv: pd.DataFrame, erp: pd.DataFrame, cfg: dict, fx, T) -> pd.DataFrame:
    """Scale-slip candidates the references cannot reveal (no trade, no sibling, no invoice of the deal): an amount more than `factor` times the 95th percentile of its own class (the ERP posting description, or the
    invoice service) in USD. Revenue, FX revaluation and reallocation postings are left out (their size varies over several orders of magnitude naturally)."""
    from deal_finance.assumptions import market_assumptions as ma

    c = cfg["rules"]["statistical"]
    factor, floor = float(c["class_level_factor"]), float(c["class_level_min_usd"])
    rows = []
    e = erp[(erp["deal_id"] != "") & ~erp["description"].isin(["Revenue", "FX revaluation", "Cost reallocation"])].copy()
    if len(e):
        e["usd"] = [abs(float(a)) if cur == "USD" else ma.to_usd(abs(float(a)), cur, fx, d, pd.Timestamp(T) + pd.Timedelta(days=1)) for a, cur, d in zip(e["amount"], e["currency"], e["posting_date"])]
        e = e[e["usd"].notna()]
        for desc, g in e.groupby("description"):
            if len(g) < 20:
                continue
            q95 = float(g["usd"].quantile(0.95))
            for r in g[g["usd"] > factor * q95].itertuples(index=False):
                if r.usd >= floor:
                    rows.append(("erp_accounting", r.source_id, "", str(r.document_no), r.deal_id, "erp_accounting", "scale_slip_x1000", float(np.log10(r.usd / q95)), "statistical_class_level", q95, float(r.usd), float(r.usd - q95),
                                 float(r.usd), f"{desc}: {r.usd:,.0f} USD is {r.usd / q95:,.0f} times the 95th percentile of its class ({q95:,.0f}); the posting may be 1000 times off"))
    for svc, g in inv.groupby("service"):
        if len(g) < 20:
            continue
        q95 = float(g["amount_usd"].quantile(0.95))
        for r in g[g["amount_usd"] > factor * q95].itertuples(index=False):
            if r.amount_usd >= floor:
                rows.append(("invoice_settlement", r.source_id, "", _inv_id(r), r.deal_id, "invoice_settlement", "scale_slip_x1000", float(np.log10(r.amount_usd / q95)), "statistical_class_level", q95, float(r.amount_usd),
                             float(r.amount_usd - q95), float(r.amount_usd), f"{svc} invoice: {r.amount_usd:,.0f} USD is {r.amount_usd / q95:,.0f} times the 95th percentile of its service ({q95:,.0f})"))
    return _frame(rows)

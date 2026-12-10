"""recon_to_gl: the operational P&L (the deal view) against the ERP/GL figure, with reconciling items that sum to the
difference. SYNTHETIC; they are EXPECTED to
differ, and the reconciliation explains the gap.

GL P&L = revenue credits (accounts 4xxxxx) - cost debits net of credits (accounts 5xxxxx), every posting as booked (accruals,
their reversals, final postings,
FX revaluation, reallocations), converted to USD. Operational P&L = the deal view's gross margin. difference = operational - GL,
split into items:
  purchase_cost_not_booked_in_gl   the ERP has no purchase-cost account (a documented simplification): the operational cost is
  not in the GL
  revenue_difference               operational revenue (trade quantity x price) against posted revenue, by deal
  gl_open_accrual / invoice_not_yet_posted / translation_and_rounding / unexplained_line_difference
                                   per deal and cost line: operational minus GL, classified by what the GL holds for that line
  gl_postings_without_deal         GL postings with no deal id, or for a deal the operational view does not hold
  fx_rows_deal_unresolved          the FX revaluation rows whose deal id could not be resolved (a named item, listed)
The items are computed from a partition of the same rows, so they sum to the difference; the sum is asserted."""

from __future__ import annotations

import pandas as pd

from deal_finance.pnl.canonical import Canonical
from deal_finance.pnl.deal_view import LINES, cost_lines, erp_lines, deal_summary

# a line difference under 1% of the operational line is translation and rounding (an assumption, listed in DOMAIN_ASSUMPTIONS)
TOL_REL = 0.01


def _gl_signed(erp: pd.DataFrame, fx, T) -> pd.DataFrame:
    """Every ERP posting as a signed USD amount: revenue positive, cost positive as a cost (credits negative)."""
    from deal_finance.pnl.deal_view import _usd

    rows = []
    for r in erp.itertuples(index=False):
        a = _usd(r.amount, r.currency, r.posting_date, fx, T)
        acct = str(r.gl_account)
        if acct.startswith("4"):
            rows.append((r.deal_id, "revenue", a if r.dr_cr == "C" else -a, r.description, r.document_no))
        elif acct.startswith("5"):
            rows.append((r.deal_id, "cost", a if r.dr_cr == "D" else -a, r.description, r.document_no))
    return pd.DataFrame(rows, columns=["deal_id", "kind", "amount", "description", "document_no"])


def _line_of(description: str, acct: str) -> str:
    d = str(description)
    if d == "FX revaluation":
        return "fx"
    if d == "Cost reallocation":
        return "reallocation"
    if d == "Claim provision":
        return "claim"
    for key, line in (
        ("reight", "freight"),
        ("torage", "storage"),
        ("emurrage", "demurrage"),
        ("nspection", "inspection"),
        ("gency", "agency"),
    ):
        if key in d:
            return line
    return "freight" if "Freight" in acct else "storage" if "Storage" in acct else "demurrage" if "Demurrage" in acct else "other"


def recon_to_gl(can: Canonical, T, fx, fx_unresolved: pd.DataFrame | None = None, basis: str = "v1") -> dict:
    cur = can.as_of(T)
    ops = deal_summary(can, T, fx, basis)
    ops_margin = float(ops["gross_margin"].sum())
    erp = cur["erp"]
    gl = _gl_signed(erp, fx, T)
    gl_pnl = float(gl[gl["kind"] == "revenue"]["amount"].sum() - gl[gl["kind"] == "cost"]["amount"].sum())
    diff = ops_margin - gl_pnl
    items = []
    deals = set(ops["deal_id"])
    # B purchase cost
    items.append(("purchase_cost_not_booked_in_gl", -float(ops["purchase_cost"].sum()), int((ops["purchase_cost"] != 0).sum())))
    # A revenue by deal
    gl_rev = gl[gl["kind"] == "revenue"].groupby("deal_id")["amount"].sum()
    rev_diff = float((ops.set_index("deal_id")["revenue"] - gl_rev.reindex(ops["deal_id"]).fillna(0.0).values).sum())
    items.append(("revenue_difference", rev_diff, int(len(ops))))
    # C cost lines per (deal, line)
    gl_cost = gl[gl["kind"] == "cost"].copy()
    gl_cost["line"] = [_line_of(d, "") for d in gl_cost["description"]]
    # the account is more reliable than the description for accruals: re-derive from the ERP row
    acct = erp.set_index("document_no")["gl_account"].astype(str).to_dict()
    gl_cost["line"] = [_line_of(d, acct.get(n, "")) for d, n in zip(gl_cost["description"], gl_cost["document_no"])]
    in_ops = gl_cost[gl_cost["deal_id"].isin(deals)]
    gl_line = in_ops.groupby(["deal_id", "line"])["amount"].sum()
    ops_lines = cost_lines(cur["invoices"], erp, cur["trades"], fx, T)
    ops_lines = ops_lines[ops_lines["deal_id"].isin(deals)]
    ops_line = ops_lines.groupby(["deal_id", "line"])["amount"].sum()
    src = ops_lines.groupby(["deal_id", "line"])["source"].agg(lambda s: sorted(set(s))[0])
    rev_docs = {str(d)[:-4] for d in erp["document_no"] if str(d).endswith("-REV")}
    open_acc = in_ops[
        in_ops["description"].astype(str).str.endswith("accrual")
        & ~in_ops["document_no"].isin(rev_docs)
        & ~in_ops["document_no"].astype(str).str.endswith("-REV")
    ]
    open_acc_line = open_acc.groupby(["deal_id", "line"])["amount"].sum()
    cls = {
        "gl_open_accrual": [0.0, 0],
        "invoice_not_yet_posted": [0.0, 0],
        "translation_and_rounding": [0.0, 0],
        "unexplained_line_difference": [0.0, 0],
    }
    for key in sorted(set(ops_line.index) | set(gl_line.index)):
        o, g = float(ops_line.get(key, 0.0)), float(gl_line.get(key, 0.0))
        d = o - g
        if abs(d) < 1e-9:
            continue
        # the operational margin is LOWER by (o - g) than the GL margin when o > g: the item is -(o - g)
        if key in open_acc_line.index and abs(abs(d) - abs(float(open_acc_line[key]))) <= TOL_REL * max(abs(o), 1.0):
            c = "gl_open_accrual"
        elif g == 0.0 and src.get(key) == "invoice":
            c = "invoice_not_yet_posted"
        elif abs(d) <= TOL_REL * max(abs(o), abs(g), 1.0):
            c = "translation_and_rounding"
        else:
            c = "unexplained_line_difference"
        cls[c][0] += -d
        cls[c][1] += 1
    for k, (v, n) in cls.items():
        items.append((k, v, n))
    # D GL postings outside the operational view
    other = gl[~gl["deal_id"].isin(deals)]
    fxrows = other[(other["description"] == "FX revaluation") & (other["deal_id"].astype(str) == "")]
    rest = other.drop(fxrows.index)

    def contrib(df):
        return float(df[df["kind"] == "revenue"]["amount"].sum() - df[df["kind"] == "cost"]["amount"].sum())

    items.append(("fx_rows_deal_unresolved", -contrib(fxrows), int(len(fxrows))))
    items.append(("gl_postings_without_deal", -contrib(rest), int(len(rest))))
    table = pd.DataFrame(items, columns=["item", "amount_usd", "count"])
    total = float(table["amount_usd"].sum())
    assert abs(total - diff) < 1e-4 * max(1.0, abs(diff)), (total, diff)
    return {
        "as_of": str(T),
        "operational_pnl": ops_margin,
        "gl_pnl": gl_pnl,
        "difference": diff,
        "items": table,
        "items_sum": total,
        "fx_rows_listed": 0 if fx_unresolved is None else int(len(fx_unresolved)),
        "allocation_basis": basis,
    }


__all__ = ["recon_to_gl", "LINES", "erp_lines"]

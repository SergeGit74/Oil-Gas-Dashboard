"""recon_to_gl: the operational P&L (the deal view) against the ERP/GL figure, with reconciling items that sum to the difference
and are CLASSIFIED into causes using cleaned
data only (config pnl.yaml recon_to_gl, frozen before measurement, log row 43). SYNTHETIC; the two views are expected to differ
and the reconciliation explains the gap.

GL P&L = revenue credits (accounts 4xxxxx) minus cost debits net of credits (accounts 5xxxxx), every posting as booked,
converted to USD. Operational P&L = the deal view's
gross margin. difference = operational - GL. Causes (each item is the amount it adds to operational - GL):
unbooked_purchase_cost (the ERP has no purchase-cost account),
revenue_not_yet_posted (a sale lot with no revenue posting yet), revenue_price_change_after_posting (a posting within the
tolerance of a lot's value but not equal),
invoice_not_yet_posted, gl_open_accrual, offsetting_deal_assignment (equal and opposite line differences on two deals: a deal id
damaged on one side), value_damage_excluded (a
deal that holds a quarantined or flagged-unrepaired value: the figure cannot be trusted), gl_postings_without_deal,
fx_rows_deal_unresolved, translation_and_rounding, and
unexplained (the remainder of the classification, never a plug: the sum of all items equals the difference and is asserted). The
unexplained SHARE of the gross difference
(sum of absolute items) decides whether the figure may appear on a dashboard (threshold in config)."""

from __future__ import annotations

import pandas as pd

from deal_finance.pnl.canonical import Canonical
from deal_finance.pnl.deal_view import _usd, cost_lines, deal_summary
from deal_finance.settings import load_yaml

# a line difference under 1% of the operational line is translation and rounding (docs/DOMAIN_ASSUMPTIONS.md A9)
TOL_REL = 0.01


def _gl_signed(erp: pd.DataFrame, fx, T) -> pd.DataFrame:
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


def damaged_deals(frames: dict, quarantined: pd.DataFrame | None) -> set:
    """Deals that hold a value the cleaning could not trust: a quarantined row, or a trade row still flagged as a scale slip."""
    out = set()
    t = frames["trades"]
    if "dq_flags" in t.columns:
        out |= set(t[t["dq_flags"].astype(str).str.contains("rule.scale") & (t["deal_id"].astype(str) != "")]["deal_id"])
    if quarantined is not None and len(quarantined):
        sid_deal = {}
        for k in ("trades", "erp", "invoices"):
            df = frames[k]
            sid_deal.update(dict(zip(df["source_id"], df["deal_id"])))
        out |= {sid_deal.get(s) for s in quarantined["source_id"]} - {None, ""}
    return out


def _revenue_causes(ops: pd.DataFrame, sale_lots: pd.DataFrame, gl_rev: pd.DataFrame, tol: float, bad: set) -> dict:
    """Per deal, match each sale lot to the closest unused revenue posting within the tolerance; unmatched lots are 'not yet
    posted', unmatched postings go to
        value_damage_excluded when the deal holds untrusted values, else unexplained."""
    c = {
        "revenue_not_yet_posted": [0.0, 0],
        "revenue_price_change_after_posting": [0.0, 0],
        "value_damage_excluded": [0.0, 0],
        "unexplained": [0.0, 0],
    }
    for deal in ops["deal_id"]:
        lots = sorted(float(v) for v in sale_lots[sale_lots["deal_id"] == deal]["value"])
        posts = sorted(float(v) for v in gl_rev[gl_rev["deal_id"] == deal]["amount"])
        used = [False] * len(posts)
        for lot in lots:
            best, bi = None, None
            for i, p in enumerate(posts):
                if not used[i] and abs(p - lot) <= tol * max(abs(lot), 1.0) and (best is None or abs(p - lot) < abs(best - lot)):
                    best, bi = p, i
            if bi is None:
                c["value_damage_excluded" if deal in bad else "revenue_not_yet_posted"][0] += lot
                c["value_damage_excluded" if deal in bad else "revenue_not_yet_posted"][1] += 1
            else:
                used[bi] = True
                if abs(best - lot) > 0.005:
                    c["revenue_price_change_after_posting"][0] += lot - best
                    c["revenue_price_change_after_posting"][1] += 1
        for i, p in enumerate(posts):
            if not used[i]:
                k = "value_damage_excluded" if deal in bad else "unexplained"
                c[k][0] -= p
                c[k][1] += 1
    return c


def recon_to_gl(
    can: Canonical, T, fx, fx_unresolved: pd.DataFrame | None = None, basis: str = "v1", quarantined: pd.DataFrame | None = None
) -> dict:
    cfg = load_yaml("pnl.yaml")["recon_to_gl"]
    cur = can.as_of(T)
    ops = deal_summary(can, T, fx, basis)
    ops_margin = float(ops["gross_margin"].sum())
    erp = cur["erp"]
    gl = _gl_signed(erp, fx, T)
    gl_pnl = float(gl[gl["kind"] == "revenue"]["amount"].sum() - gl[gl["kind"] == "cost"]["amount"].sum())
    diff = ops_margin - gl_pnl
    deals = set(ops["deal_id"])
    bad = damaged_deals(can.frames, quarantined)
    items = {k: [0.0, 0] for k in cfg["causes"]}
    items["unbooked_purchase_cost"] = [-float(ops["purchase_cost"].sum()), int((ops["purchase_cost"] != 0).sum())]
    tr = cur["trades"]
    sale = tr[(tr["trade_type"] == "Physical Sale") & tr["deal_id"].isin(deals)]
    lots = pd.DataFrame({"deal_id": sale["deal_id"], "value": sale["quantity_mt"] * sale["price_usd_mt"]})
    gl_rev = gl[(gl["kind"] == "revenue") & gl["deal_id"].isin(deals)]
    for k, (v, n) in _revenue_causes(ops, lots, gl_rev, float(cfg["revenue_match_tolerance_rel"]), bad).items():
        items[k][0] += v
        items[k][1] += n
    # cost lines per (deal, line)
    acct = erp.set_index("document_no")["gl_account"].astype(str).to_dict()
    gl_cost = gl[gl["kind"] == "cost"].copy()
    gl_cost["line"] = [_line_of(d, acct.get(n, "")) for d, n in zip(gl_cost["description"], gl_cost["document_no"])]
    in_ops = gl_cost[gl_cost["deal_id"].isin(deals)]
    gl_line = in_ops.groupby(["deal_id", "line"])["amount"].sum()
    ops_lines = cost_lines(cur["invoices"], erp, tr, fx, T)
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
    left = []  # differences not yet classified: (key, -(ops - gl))
    for key in sorted(set(ops_line.index) | set(gl_line.index)):
        o, g = float(ops_line.get(key, 0.0)), float(gl_line.get(key, 0.0))
        d = o - g
        if abs(d) < 1e-9:
            continue
        if key in open_acc_line.index and abs(abs(d) - abs(float(open_acc_line[key]))) <= TOL_REL * max(abs(o), 1.0):
            cause = "gl_open_accrual"
        elif abs(d) <= TOL_REL * max(abs(o), abs(g), 1.0):
            cause = "translation_and_rounding"
        elif key[0] in bad:
            cause = "value_damage_excluded"
        else:
            left.append((key, -d, g == 0.0 and src.get(key) == "invoice"))
            continue
        items[cause][0] += -d
        items[cause][1] += 1
    # an invoice with no GL posting on its deal, while the GL holds the same amount for the same line on ANOTHER deal (where the
    # operational view takes the posting): the cost is on two deals in the operational view, one through a damaged deal id;
    # the amount is the double count
    tol = float(cfg["offset_tolerance_rel"])
    mirrored = set()
    for n, (k1, a1, unposted) in enumerate(left):
        if not unposted:
            continue
        for k2 in gl_line.index:
            if (
                k2[1] == k1[1]
                and k2[0] != k1[0]
                and src.get(k2) == "erp_posting"
                and abs(float(gl_line[k2]) - abs(a1)) <= tol * abs(a1)
            ):
                mirrored.add(n)
                items["offsetting_deal_assignment"][0] += a1
                items["offsetting_deal_assignment"][1] += 1
                break
    left = [x for n, x in enumerate(left) if n not in mirrored]
    # equal and opposite remaining differences on two deals (same line): an offsetting deal-id misassignment
    used = set()
    for i, (k1, a1, _) in enumerate(left):
        if i in used:
            continue
        for j in range(i + 1, len(left)):
            k2, a2, _ = left[j]
            if (
                j not in used
                and k1[1] == k2[1]
                and k1[0] != k2[0]
                and a1 * a2 < 0
                and abs(a1 + a2) <= tol * max(abs(a1), abs(a2))
            ):
                used |= {i, j}
                items["offsetting_deal_assignment"][0] += a1 + a2
                items["offsetting_deal_assignment"][1] += 2
                break
    for i, (_, a, unposted) in enumerate(left):
        if i not in used:
            cause = "invoice_not_yet_posted" if unposted else "unexplained"
            items[cause][0] += a
            items[cause][1] += 1
    # GL postings outside the operational view
    other = gl[~gl["deal_id"].isin(deals)]
    fxrows = other[(other["description"] == "FX revaluation") & (other["deal_id"].astype(str) == "")]
    rest = other.drop(fxrows.index)

    def contrib(df):
        return float(df[df["kind"] == "revenue"]["amount"].sum() - df[df["kind"] == "cost"]["amount"].sum())

    items["fx_rows_deal_unresolved"] = [-contrib(fxrows), int(len(fxrows))]
    items["gl_postings_without_deal"] = [-contrib(rest), int(len(rest))]
    table = pd.DataFrame([(k, v[0], v[1]) for k, v in items.items()], columns=["item", "amount_usd", "count"])
    total = float(table["amount_usd"].sum())
    assert abs(total - diff) < 1e-4 * max(1.0, abs(diff)), (total, diff)
    gross = float(table["amount_usd"].abs().sum())
    unexplained = abs(float(table.loc[table["item"] == "unexplained", "amount_usd"].iloc[0]))
    share = None if gross == 0 else unexplained / gross
    allowed = bool(share is not None and share <= float(cfg["dashboard_max_unexplained_share"]))
    shown = (
        "reconciliation to the GL: unexplained share %.1f%% of the gross difference" % (100 * share)
        if allowed
        else "not informative: unexplained share %s of the gross difference is above the %.0f%% limit"
        % ("n/a" if share is None else "%.1f%%" % (100 * share), 100 * float(cfg["dashboard_max_unexplained_share"]))
    )
    return {
        "as_of": str(T),
        "operational_pnl": ops_margin,
        "gl_pnl": gl_pnl,
        "difference": diff,
        "items": table,
        "items_sum": total,
        "gross_difference": gross,
        "unexplained_share": share,
        "dashboard_threshold": float(cfg["dashboard_max_unexplained_share"]),
        "dashboard_allowed": allowed,
        "dashboard_text": shown,
        "fx_rows_listed": 0 if fx_unresolved is None else int(len(fx_unresolved)),
        "allocation_basis": basis,
    }

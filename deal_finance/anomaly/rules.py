"""Phase 5 rule detectors on the cleaned state as of a day. Each takes frames (pandas) and the config and returns rows with the RAW columns below; unify.py merges them.
No detector reads a truth store or the generator. SYNTHETIC."""

# ruff: noqa: E501
from __future__ import annotations

import math

import pandas as pd

from deal_finance.assumptions import market_assumptions as ma

RAW = ["table", "source_id", "ref_source_id", "transaction_id", "deal_id", "source_system", "anomaly_type", "anomaly_score", "detection_method", "expected_value", "actual_value",
       "difference", "financial_impact", "note"]


def _frame(rows: list) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=RAW)


def slip_direction(ratio: float, band: float) -> int:
    """+1 when ratio is within 10**band of 1000, -1 when within 10**band of 1/1000, else 0."""
    if not (ratio and ratio > 0 and math.isfinite(ratio)):
        return 0
    lg = math.log10(ratio)
    return 1 if abs(lg - 3) <= band else -1 if abs(lg + 3) <= band else 0


def _inv_id(r) -> str:
    return f"{r.invoice_no}-{int(r.invoice_line) if r.invoice_line == r.invoice_line else ''}"


def r2_amount_vs_quantity_rate(inv: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    tol, band = float(cfg["rules"]["r2_amount_vs_quantity_rate"]["tolerance_rel"]), float(cfg["rules"]["r1_x1000_slip"]["band_log10"])
    rows = []
    for r in inv.itertuples(index=False):
        exp = float(r.quantity) * float(r.rate)
        if not exp > 0 or not float(r.amount_usd) > 0:
            continue
        ratio = float(r.amount_usd) / exp
        if slip_direction(ratio, band) or abs(ratio - 1) <= tol:
            continue
        rows.append(("invoice_settlement", r.source_id, "", _inv_id(r), r.deal_id, "invoice_settlement", "invoice_amount_vs_qty_rate", abs(ratio - 1), "rule_r2", exp, float(r.amount_usd),
                     float(r.amount_usd) - exp, float(r.amount_usd) - exp, f"amount / (quantity x rate) = {ratio:.3f}"))
    return _frame(rows)


def r3_rate_vs_contract(inv: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    tol, band = float(cfg["rules"]["r3_rate_vs_contract"]["tolerance_rel"]), float(cfg["rules"]["r1_x1000_slip"]["band_log10"])
    rows = []
    for r in inv.itertuples(index=False):
        c = r.contract_rate
        if not (c == c and float(c) > 0 and float(r.rate) > 0):
            continue
        ratio = float(r.rate) / float(c)
        if slip_direction(ratio, band) or abs(ratio - 1) <= tol:
            continue
        diff = float(r.rate) - float(c)
        rows.append(("invoice_settlement", r.source_id, "", _inv_id(r), r.deal_id, "invoice_settlement", "invoice_rate_vs_contract", abs(ratio - 1), "rule_r3", float(c), float(r.rate), diff,
                     diff * float(r.quantity), f"rate / contract rate = {ratio:.3f}"))
    return _frame(rows)


def _best_ratio(actual: float, refs: list) -> tuple:
    """The reference whose ratio to `actual` is closest to 1 in log terms: (ratio, ref) or (None, None)."""
    best = None
    for ref in refs:
        if ref and ref > 0 and actual > 0:
            d = abs(math.log10(actual / ref))
            if best is None or d < best[0]:
                best = (d, actual / ref, ref)
    return (None, None) if best is None else (best[1], best[2])


NO_SIBLING = ("FX revaluation", "Cost reallocation")      # postings whose size varies naturally from one posting to the next: siblings say nothing


def r1_x1000_slip(inv: pd.DataFrame, erp: pd.DataFrame, trades: pd.DataFrame, cfg: dict, fx, T) -> pd.DataFrame:
    """Invoice lines: amount against quantity x rate, rate against the contract rate, and (freight) quantity and contract rate against the deal's freight trades. ERP postings: the posting in USD
    against the deal's own references (sale lots for revenue, freight trades for freight accruals, the deal's invoices of the service for 'Final ... invoice'). A slip is flagged when the BEST reference
    is in the slip band (a factor of about 1000 or 1/1000) and no reference agrees. Pure function; proposes the corrected value, repairs nothing."""
    c = cfg["rules"]["r1_x1000_slip"]
    band, normal, floor = float(c["band_log10"]), float(c["normal_log10"]), float(c["min_amount_usd"])
    rows = []
    fr = trades[trades["trade_type"] == "Freight"]
    fr_by = {d: g for d, g in fr.groupby("deal_id")}
    for r in inv.itertuples(index=False):
        ev = []
        q, rate, amt, ctr = float(r.quantity), float(r.rate), float(r.amount_usd), r.contract_rate
        if q * rate > 0 and amt > 0:
            d = slip_direction(amt / (q * rate), band)
            if d:
                ev.append(("amount vs quantity x rate", amt / (q * rate), amt / 1000.0 if d > 0 else amt * 1000.0))
        if ctr == ctr and float(ctr) > 0 and rate > 0:
            d = slip_direction(rate / float(ctr), band)
            if d:
                ev.append(("rate vs contract rate", rate / float(ctr), rate / 1000.0 if d > 0 else rate * 1000.0))
        if r.service == "Freight" and r.deal_id in fr_by:
            g = fr_by[r.deal_id]
            rq, ref_q = _best_ratio(q, list(g["quantity_mt"]))
            if rq is not None and slip_direction(rq, band):
                ev.append(("quantity vs the deal's freight trade", rq, ref_q))
            rp, ref_p = _best_ratio(float(ctr) if ctr == ctr else 0.0, list(g["price_usd_mt"]))
            if rp is not None and slip_direction(rp, band):
                ev.append(("contract rate vs the deal's freight trade", rp, ref_p))
        if ev and amt >= 0:
            what, ratio, proposed = ev[0]
            rows.append(("invoice_settlement", r.source_id, "", _inv_id(r), r.deal_id, "invoice_settlement", "scale_slip_x1000", abs(math.log10(ratio)), "rule_r1", proposed,
                         amt, amt - proposed, amt, f"{'; '.join(w for w, _, _ in ev)}: ratio {ratio:.4g}; the line may be 1000 times off"))
    # ERP postings
    if len(erp):
        sale = trades[trades["trade_type"] == "Physical Sale"].assign(v=lambda d: d["quantity_mt"] * d["price_usd_mt"])
        fr = fr.assign(v=fr["quantity_mt"] * fr["price_usd_mt"])
        refs_sale = {d: list(g["v"]) + [float(g["v"].sum())] for d, g in sale.groupby("deal_id")}
        refs_fr = {d: list(g["v"]) + [float(g["v"].sum())] for d, g in fr.groupby("deal_id")}
        invv = inv.assign(svc=inv["service"].str.lower())
        refs_inv = {(d, s): list(g["amount_usd"]) + [float(g["amount_usd"].sum())] for (d, s), g in invv.groupby(["deal_id", "svc"])}
        usd_of = {}
        for r in erp.itertuples(index=False):
            if r.deal_id and r.currency in ("USD", "EUR", "AED", "GBP", "SGD"):
                u = abs(float(r.amount)) if r.currency == "USD" else ma.to_usd(abs(float(r.amount)), r.currency, fx, r.posting_date, pd.Timestamp(T) + pd.Timedelta(days=1))
                if u is not None:
                    usd_of[r.source_id] = float(u)
        sib: dict = {}
        for r in erp.itertuples(index=False):
            if r.source_id in usd_of:
                sib.setdefault((r.deal_id, str(r.description)), []).append((r.source_id, usd_of[r.source_id]))
        for r in erp.itertuples(index=False):
            usd = usd_of.get(r.source_id)
            if usd is None or usd < floor:
                continue
            d = str(r.description)
            if d == "Revenue":
                refs = refs_sale.get(r.deal_id, [])
            elif d == "Freight accrual":
                refs = refs_fr.get(r.deal_id, [])
            elif d.startswith("Final ") and d.endswith(" invoice"):
                refs = refs_inv.get((r.deal_id, d[6:-8].lower()), [])
            else:
                refs = []
            siblings = [u for sid, u in sib.get((r.deal_id, d), []) if sid != r.source_id] if d not in NO_SIBLING else []
            allrefs = [(x, False) for x in refs] + [(x, True) for x in siblings]
            rs = [(usd / x, x, sb) for x, sb in allrefs if x and x > 0]
            if not rs or any(abs(math.log10(q)) <= normal for q, _, _ in rs):
                continue                                    # some reference agrees: nothing to flag
            slips = [(q, x, sb) for q, x, sb in rs if slip_direction(q, band) > 0]     # only a value 1000 times TOO LARGE: a value far below a reference may be a slip in the reference
            if not slips:
                continue
            ratio, ref, _ = min(slips, key=lambda t: abs(math.log10(t[0]) - math.copysign(3, math.log10(t[0]))))
            rows.append(("erp_accounting", r.source_id, "", str(r.document_no), r.deal_id, "erp_accounting", "scale_slip_x1000", abs(math.log10(ratio)), "rule_r1", ref, usd, usd - ref, usd,
                         f"{d}: {usd:,.0f} USD against the deal's reference {ref:,.0f} (ratio {ratio:.4g}); the posting may be 1000 times off"))
    return _frame(rows)

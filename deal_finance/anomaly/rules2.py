"""Phase 5 rule detectors R4-R8 (wrong deal, wrong period, duplicates, reallocation, related-party price). Pure functions of the cleaned state; no truth. Thresholds in config/anomaly.yaml."""

# ruff: noqa: E501
from __future__ import annotations

import pandas as pd

from deal_finance.anomaly.rules import _frame, _inv_id
from deal_finance.assumptions import market_assumptions as ma


def r4_wrong_deal(inv: pd.DataFrame, trades: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """Freight lines: the line's quantity and contract rate (and vendor) are compared with the freight trades of its own deal and of every other established deal; flagged when its own deal has no
    matching freight trade and exactly one other deal has. Other services (inspection, agency, storage, demurrage) have no trade: a service line is flagged when its deal already carries another
    invoice of the same service and vendor (a second inspection on one deal) while an established deal without an invoice of that service exists within the window; the expected deal is named only
    when exactly one such deal exists."""
    c = cfg["rules"]["r4_wrong_deal"]
    qtol, rtol = float(c["quantity_tolerance_rel"]), float(c["rate_tolerance_rel"])
    fr = trades[trades["trade_type"] == "Freight"]
    rows = []
    for r in inv[inv["service"] == "Freight"].itertuples(index=False):
        if not (r.contract_rate == r.contract_rate and float(r.contract_rate) > 0 and float(r.quantity) > 0):
            continue
        ok = (abs(fr["quantity_mt"] - float(r.quantity)) <= qtol * float(r.quantity)) & (abs(fr["price_usd_mt"] - float(r.contract_rate)) <= rtol * float(r.contract_rate))
        hit = set(fr[ok]["deal_id"])
        if r.deal_id in hit or not hit:
            continue
        if len(hit) == 1:
            exp = next(iter(hit))
            rows.append(("invoice_settlement", r.source_id, "", _inv_id(r), r.deal_id, "invoice_settlement", "wrong_deal", 1.0, "rule_r4_trade_match", float("nan"), float("nan"), float("nan"), float(r.amount_usd),
                         f"the line's quantity {float(r.quantity):,.0f} and contract rate {float(r.contract_rate):.2f} match the freight trade of {exp}, not of {r.deal_id}"))
    # other services: a service invoiced twice on one deal
    ser = inv[inv["service"].isin(c["services_without_trade"])]
    grp = ser.groupby(["deal_id", "service"])
    sale_deals = set(trades[trades["trade_type"] == "Physical Sale"]["deal_id"])
    have = {(d, s) for (d, s), _ in grp}
    for (deal, service), g in grp:
        if len(g) < 2 or deal not in sale_deals:
            continue
        g = g.sort_values(["recorded_at", "source_id"])
        # the later invoice is the stray one; the earlier one is the deal's own
        later = g.iloc[-1]
        if (g["invoice_date"].nunique() < 2) or (pd.Timestamp(later["invoice_date"]) - pd.Timestamp(g.iloc[0]["invoice_date"])).days < int(c["min_days_between_same_service"]):
            continue
        cands = [d for d in sale_deals if d != deal and (d, service) not in have and abs((pd.Timestamp(later["invoice_date"]) - pd.Timestamp(trades[trades["deal_id"] == d]["trade_date"].max())).days) <= int(c["candidate_window_days"])]
        exp = cands[0] if len(cands) == 1 else None
        rows.append(("invoice_settlement", later["source_id"], "", f"{later['invoice_no']}-{int(later['invoice_line'])}", deal, "invoice_settlement", "wrong_deal", 0.5, "rule_r4_service_twice", float("nan"), float("nan"),
                     float("nan"), float(later["amount_usd"]), f"{service} is invoiced twice on {deal} ({len(g)} lines, {int((pd.Timestamp(later['invoice_date']) - pd.Timestamp(g.iloc[0]['invoice_date'])).days)} days apart); "
                     f"{'one deal without it: ' + exp if exp else str(len(cands)) + ' candidate deals without it'}"))
    return _frame(rows)


def r5_wrong_period(inv: pd.DataFrame, erp: pd.DataFrame, cfg: dict, fx, T) -> pd.DataFrame:
    """'Final <service> invoice' ERP postings against the invoice they book (same deal and service (vendor names are not used: unresolved name variants split them); the invoice whose USD amount agrees within the tolerance, nearest first): flagged when the
    posting date is more than max_days after the invoice's first release."""
    c = cfg["rules"]["r5_wrong_period"]
    rows = []
    e = erp[erp["description"].astype(str).str.startswith("Final ") & erp["description"].astype(str).str.endswith(" invoice") & (erp["deal_id"] != "")]
    first = inv.sort_values(["recorded_at", "source_id"]).drop_duplicates(["deal_id", "service", "invoice_line", "invoice_date"], keep="first")
    by = {k: g for k, g in first.groupby(["deal_id", "service"])}
    for r in e.itertuples(index=False):
        service = str(r.description)[6:-8].capitalize()
        g = by.get((r.deal_id, service))
        if g is None:
            continue
        usd = abs(float(r.amount)) if r.currency == "USD" else ma.to_usd(abs(float(r.amount)), r.currency, fx, r.posting_date, pd.Timestamp(T) + pd.Timedelta(days=1))
        if usd is None or usd <= 0:
            continue
        rel = (g["amount_usd"].astype(float) - usd).abs() / usd
        ok = g[rel <= float(c["amount_tolerance_rel"] if r.currency == "USD" else c["amount_tolerance_rel_foreign"])]
        if ok.empty:
            continue
        inv_row = ok.loc[rel[ok.index].idxmin()]
        lag = (pd.Timestamp(r.posting_date) - pd.Timestamp(inv_row["recorded_at"])).days
        if lag > int(c["max_days"]):
            rows.append(("erp_accounting", r.source_id, inv_row["source_id"], str(r.document_no), r.deal_id, "erp_accounting", "wrong_period", lag / float(c["max_days"]), "rule_r5", float(c["max_days"]), float(lag),
                         float(lag - c["max_days"]), usd, f"posted {lag} days after the invoice {inv_row['invoice_no']} it books (normal: within {c['max_days']} days); the posting period may be wrong"))
    return _frame(rows)


def r6_duplicates(inv: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """Invoice lines that repeat another line under a different invoice number: same deal, vendor and service, quantity equal, rate within the tolerance, dated within the window; the later one is flagged."""
    c = cfg["rules"]["r6_duplicates"]
    rows = []
    for _, g in inv.groupby(["deal_id", "vendor", "service"]):
        if len(g) < 2:
            continue
        g = g.sort_values(["invoice_date", "source_id"])
        recs = list(g.itertuples(index=False))
        for j, b in enumerate(recs):
            for a in recs[:j]:
                if a.invoice_no == b.invoice_no or not a.invoice_no or not b.invoice_no:
                    continue
                days = (pd.Timestamp(b.invoice_date) - pd.Timestamp(a.invoice_date)).days
                if (days <= int(c["window_days"]) and abs(float(a.quantity) - float(b.quantity)) <= float(c["quantity_tolerance_rel"]) * max(float(a.quantity), 1e-9)
                        and abs(float(a.rate) - float(b.rate)) <= float(c["rate_tolerance_rel"]) * max(abs(float(a.rate)), 1e-9) and int(a.invoice_line) == int(b.invoice_line)):
                    rows.append(("invoice_settlement", b.source_id, a.source_id, _inv_id(b), b.deal_id, "invoice_settlement", "duplicate_invoice", 1.0 - abs(float(a.amount_usd) - float(b.amount_usd)) / max(float(a.amount_usd), 1e-9),
                                 "rule_r6_content", float(a.amount_usd), float(b.amount_usd), float(b.amount_usd) - float(a.amount_usd), float(b.amount_usd),
                                 f"repeats {a.invoice_no} (same deal, vendor, service and quantity; rate within {c['rate_tolerance_rel']:.1%}; {days} days later)"))
                    break
    return _frame(rows)


def r6_ids_view(dups: pd.DataFrame, trades_src: set, inv_src: set) -> pd.DataFrame:
    """The ids.possible_duplicate view (quality.ids.possible_duplicates), restricted to invoices and trades: one row per flagged record, both numbers named."""
    rows = []
    for r in dups.itertuples(index=False):
        if r.table not in ("invoice_settlement", "ctrm_etrm_trades"):
            continue
        rows.append((r.table, r.source_id, "", str(r.numbers), "", r.table, "duplicate_invoice" if r.table == "invoice_settlement" else "duplicate_trade", float(r.probability), "ids_possible_duplicate",
                     float("nan"), float("nan"), float("nan"), 0.0, f"the id stage found two well-formed numbers for one record: {r.numbers} ({'kept as two' if r.kept_as_two else 'merged'})"))
    return _frame(rows)


def r7_reallocation(erp: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    c = cfg["rules"]["r7_reallocation"]
    re = erp[erp["description"] == "Cost reallocation"].sort_values(["posting_date", "source_id"])
    rows = []
    used = set()
    recs = list(re.itertuples(index=False))
    for i, a in enumerate(recs):
        for b in recs[i + 1:]:
            if b.source_id in used or a.source_id in used or a.deal_id == b.deal_id or a.dr_cr == b.dr_cr:
                continue
            if (pd.Timestamp(b.posting_date) - pd.Timestamp(a.posting_date)).days > int(c["window_days"]):
                break
            if abs(abs(float(a.amount)) - abs(float(b.amount))) <= float(c["amount_tolerance_rel"]) * abs(float(a.amount)) and a.currency == b.currency:
                used.update((a.source_id, b.source_id))
                for x, y in ((a, b), (b, a)):
                    rows.append(("erp_accounting", x.source_id, y.source_id, str(x.document_no), x.deal_id, "erp_accounting", "net_zero_reallocation", 1.0, "rule_r7", 0.0, float(x.amount) * (1 if x.dr_cr == "D" else -1),
                                 float(x.amount) * (1 if x.dr_cr == "D" else -1), abs(float(x.amount)), f"{x.deal_id} {'debited' if x.dr_cr == 'D' else 'credited'} and {y.deal_id} {'debited' if y.dr_cr == 'D' else 'credited'} by the same amount on {x.posting_date}; the move nets to zero but shifts margin between deals"))
                break
    return _frame(rows)


def r8_related_party(trades: pd.DataFrame, prices: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """Physical trades with a declared related party: price against the benchmark (median USD/MT M+0 of the product on or before the trade date) relative to the same ratio on the other counterparties' trades."""
    c = cfg["rules"]["r8_related_party"]
    p = prices[prices["dq_use"] & (prices["curve_month"] == "M+0") & (prices["unit"] == "USD/MT")].copy()
    if p.empty:
        return _frame([])
    p["day"] = pd.to_datetime(p["timestamp"]).dt.normalize().astype("datetime64[ns]")
    bench = p.groupby(["product", "day"])["price_usd_bbl_or_mt"].median().reset_index().sort_values("day")
    t = trades[trades["trade_type"].isin(["Physical Sale", "Physical Purchase"])].copy()
    t["day"] = pd.to_datetime(t["trade_date"]).dt.normalize().astype("datetime64[ns]")
    t = t.sort_values("day")
    m = pd.merge_asof(t, bench.rename(columns={"product": "commodity"}), on="day", by="commodity", direction="backward")
    m = m[m["price_usd_bbl_or_mt"].notna() & (m["price_usd_bbl_or_mt"] > 0)]
    m["ratio"] = m["price_usd_mt"] / m["price_usd_bbl_or_mt"]
    related = set(c["related_parties"])
    others = m[~m["counterparty"].isin(related)]["ratio"]
    mu = float(others.median()) if len(others) else 1.0
    rows = []
    for r in m[m["counterparty"].isin(related)].itertuples(index=False):
        dev = float(r.ratio) / mu - 1.0
        if abs(dev) > float(c["tolerance_rel"]):
            expected = float(r.price_usd_bbl_or_mt) * mu
            rows.append(("ctrm_etrm_trades", r.source_id, "", str(r.trade_line_key), r.deal_id, "ctrm_etrm_trades", "related_party_off_market", abs(dev), "rule_r8", expected, float(r.price_usd_mt),
                         float(r.price_usd_mt) - expected, (float(r.price_usd_mt) - expected) * float(r.quantity_mt) * (1 if r.trade_type == "Physical Sale" else -1),
                         f"{r.counterparty} {r.trade_type.lower()} priced {dev:+.1%} against the market level of the other counterparties"))
    return _frame(rows)

"""TERM-0001: the planted margin walk (14 to 6 USD/t) recovered from the generated rows alone (no truth store)."""
import datetime as dt

import pytest

from deal_finance.synthetic import scenarios as sc
from deal_finance.synthetic.lifecycle import deal_id_for
from deal_finance.synthetic.spec import load_spec
from deal_finance.synthetic.world import World

START = dt.date(2026, 9, 9)
Q = 120000.0


@pytest.fixture(scope="module")
def term():
    spec = load_spec(overrides={"daily_rows": 120}, use_env=False).without_defects()
    w = World(spec, 3, START)
    created = sc.term_timeline(spec, START)["created"]
    (idx, kind, ordinal), *_ = w.deals_created(created)
    assert kind == "TERM"
    deal = w.deal_rows(idx, created, kind, ordinal)
    peer = w.deal_rows(idx + 1, created, "PEER", 0)
    return w, spec, deal, peer


def amounts(deal, table, pred):
    return [r for r in deal.tables[table] if pred(r)]


def test_the_deal_ids_and_peer(term):
    w, _, deal, peer = term
    created = sc.term_timeline(term[1], START)["created"]
    assert deal.deal_id == deal_id_for(w.deals_created(created)[0][0]) and peer.deal_id != deal.deal_id


def test_entry_netback_is_14_per_tonne(term):
    w, _, deal, _ = term
    t = deal.tables["ctrm_etrm_trades"]
    first = lambda tt: [r for r in t if r["trade_type"] == tt and r["status"] in ("Provisional", "Confirmed")]  # noqa: E731
    buy0, sell = first("Physical Purchase"), first("Physical Sale")
    assert len(buy0) == len(sell) == 4 and all(r["quantity_mt"] == 30000 for r in buy0)
    fx = w.market.usd_per_unit
    est_freight = sum(r["amount"] * fx(r["currency"], r["posting_date"]) for r in amounts(
        deal, "erp_accounting", lambda r: r["description"] == "Freight accrual" and r["dr_cr"] == "D"))
    est_storage = sum(r["amount"] for r in amounts(deal, "erp_accounting", lambda r: r["description"] == "Storage" and r["dr_cr"] == "D"))
    inv = {s: sum(r["amount_usd"] for r in amounts(deal, "invoice_settlement", lambda r, s=s: r["service"] == s and r["_kind"] == "base"))
           for s in ("Freight", "Demurrage", "Storage", "Inspection", "Agency")}
    est_costs = est_freight + est_storage + inv["Inspection"] + inv["Agency"]
    netback = (sum(r["price_usd_mt"] * r["quantity_mt"] for r in sell) - sum(r["price_usd_mt"] * r["quantity_mt"] for r in buy0)
               - est_costs) / Q
    assert netback == pytest.approx(14.0, abs=0.002)


def test_each_planted_component_is_recoverable_from_the_rows(term):
    w, spec, deal, peer = term
    planted = sc.term_planted(spec)
    t = deal.tables["ctrm_etrm_trades"]
    fx = w.market.usd_per_unit
    buy_prov = {r["trade_id"]: r for r in t if r["trade_type"] == "Physical Purchase" and r["status"] == "Provisional"}
    buy_final = {r["trade_id"]: r for r in t if r["trade_type"] == "Physical Purchase" and r["status"] == "Amended"}
    assert set(buy_prov) == set(buy_final) and len(buy_final) == 4
    price = -sum((buy_final[k]["price_usd_mt"] - buy_prov[k]["price_usd_mt"]) * buy_prov[k]["quantity_mt"] for k in buy_prov) / Q
    assert price == pytest.approx(planted["price_pricing_period"], abs=0.002)

    est = sum(r["amount"] * fx(r["currency"], r["posting_date"]) for r in amounts(
        deal, "erp_accounting", lambda r: r["description"] == "Freight accrual" and r["dr_cr"] == "D"))
    final = sum(r["amount_usd"] for r in amounts(deal, "invoice_settlement", lambda r: r["service"] == "Freight" and r["_kind"] == "base"))
    assert -(final - est) / Q == pytest.approx(planted["freight_provisional_to_actual"], abs=0.002)

    fx_rows = amounts(deal, "erp_accounting", lambda r: r["description"] == "FX revaluation")
    fx_loss = sum(r["amount"] * (1 if r["dr_cr"] == "D" else -1) for r in fx_rows)
    assert -fx_loss / Q == pytest.approx(planted["fx"], abs=0.002)

    dem = amounts(deal, "invoice_settlement", lambda r: r["service"] == "Demurrage" and r["_kind"] == "base")
    assert -sum(r["amount_usd"] for r in dem) / Q == pytest.approx(planted["late_demurrage"], abs=0.002)

    realloc = amounts(deal, "erp_accounting", lambda r: r["description"] == "Cost reallocation")
    debit = [r for r in realloc if r["deal_id"] == deal.deal_id and r["dr_cr"] == "D"]
    credit = [r for r in realloc if r["deal_id"] == peer.deal_id and r["dr_cr"] == "C"]
    assert len(debit) == len(credit) == 1 and debit[0]["amount"] == credit[0]["amount"]
    assert debit[0]["posting_date"] == credit[0]["posting_date"]            # net zero on one day
    assert -debit[0]["amount"] / Q == pytest.approx(planted["cost_reallocation"], abs=0.002)


def test_final_margin_is_6_per_tonne_and_the_walk_sums_exactly(term):
    w, spec, deal, peer = term
    t = deal.tables["ctrm_etrm_trades"]
    sale = sum(r["price_usd_mt"] * r["quantity_mt"] for r in t if r["trade_type"] == "Physical Sale" and r["status"] == "Confirmed")
    buy = sum(r["price_usd_mt"] * r["quantity_mt"] for r in t if r["trade_type"] == "Physical Purchase" and r["status"] == "Amended")
    inv_total = sum(r["amount_usd"] for r in deal.tables["invoice_settlement"] if r["_kind"] == "base")
    erp = deal.tables["erp_accounting"]
    realloc = sum(r["amount"] for r in erp if r["description"] == "Cost reallocation" and r["deal_id"] == deal.deal_id)
    fx_loss = sum(r["amount"] * (1 if r["dr_cr"] == "D" else -1) for r in erp if r["description"] == "FX revaluation")
    margin = (sale - buy - inv_total - realloc - fx_loss) / Q
    assert margin == pytest.approx(6.0, abs=0.002)
    assert 14.0 + sum(sc.term_planted(spec).values()) == pytest.approx(6.0)


def test_every_planted_event_is_recorded_inside_the_baseline(term):
    _, spec, deal, _ = term
    last = START + dt.timedelta(days=spec.baseline_days - 1)
    tl = sc.term_timeline(spec, START)
    keys = {"freight invoice": [r for r in deal.tables["invoice_settlement"] if r["service"] == "Freight" and r["_kind"] == "base"],
            "demurrage invoice": [r for r in deal.tables["invoice_settlement"] if r["service"] == "Demurrage" and r["_kind"] == "base"],
            "fx": [r for r in deal.tables["erp_accounting"] if r["description"] == "FX revaluation"],
            "realloc": [r for r in deal.tables["erp_accounting"] if r["description"] == "Cost reallocation"],
            "amended purchase": [r for r in deal.tables["ctrm_etrm_trades"] if r["status"] == "Amended" and r["trade_type"] ==
                                 "Physical Purchase"]}
    for name, rows in keys.items():
        assert rows and all(r["_rec"] <= last for r in rows), (name, [r["_rec"] for r in rows])
    freight_pay = [b for b in deal.tables["bank_statements"] if b.get("_pays") and b["currency"] == "EUR"]
    assert len(freight_pay) == 1 and freight_pay[0]["value_date"] == tl["freight_payment"]
    assert len(freight_pay[0]["_pays"]) == 4                                  # four lots paid in one combined movement


def test_the_demurrage_is_late_it_is_recorded_after_the_freight_was_paid(term):
    _, spec, deal, _ = term
    tl = sc.term_timeline(spec, START)
    dem = [r for r in deal.tables["invoice_settlement"] if r["service"] == "Demurrage" and r["_kind"] == "base"]
    assert all(r["_rec"] > tl["freight_payment"] for r in dem)
    accrual = [r for r in deal.tables["erp_accounting"] if r["description"] == "Demurrage accrual"]
    assert accrual == []                                                     # nothing was provisioned: it arrives from nowhere
    over = [r for r in deal.tables["terminal_events"] if r["status"] == "Final"]
    assert all(r["actual_operation_hr"] > r["laytime_allowed_hr"] for r in over) and len(over) == 4


def test_no_random_defects_touch_the_scenario_deal_even_with_defects_on():
    spec = load_spec(overrides={"daily_rows": 120, "profiles": {"realistic_rates": {"anomaly": {
        "invoice_rate": 1.0, "invoice_amount": 0.0}}}}, use_env=False)
    w = World(spec, 3, START)
    created = sc.term_timeline(spec, START)["created"]
    idx, kind, ordinal = w.deals_created(created)[0]
    assert kind == "TERM"
    deal = w.deal_rows(idx, created, kind, ordinal)
    assert deal.anomalies == []
    assert all(r["rate"] == r["contract_rate"] for r in deal.tables["invoice_settlement"])


# ---- weekday adjustment ---------------------------------------------------------------------

@pytest.mark.parametrize("offset", range(14))
def test_the_term_dates_are_business_days_in_order_and_inside_the_baseline_whatever_weekday_it_starts_on(offset):
    spec = load_spec(use_env=False)
    start = dt.date(2026, 9, 1) + dt.timedelta(days=offset)                 # every weekday of two weeks
    assert sc.term_fits(spec, start) == []
    tl = sc.term_timeline(spec, start)
    assert tl["created"].weekday() < 5
    assert tl["freight_invoice"] < tl["freight_payment"] < tl["demurrage_invoice"] <= tl["reallocation"]
    assert tl["created"] >= start - dt.timedelta(days=spec.warmup_days)


def test_the_scenario_deal_has_no_weekend_accounting_or_payment_rows(term):
    _, _, deal, _ = term
    for table, col in (("erp_accounting", "posting_date"), ("invoice_settlement", "invoice_date"), ("bank_statements", "value_date")):
        weekend = [r[col] for r in deal.tables[table] if r[col].weekday() >= 5]
        assert weekend == [], (table, weekend)
    assert all(r["trade_date"].weekday() < 5 for r in deal.tables["ctrm_etrm_trades"])
    assert all(r["_rec"].weekday() < 5 for r in deal.tables["erp_accounting"] + deal.tables["invoice_settlement"])


def test_a_term_that_starts_before_the_warm_up_is_refused():
    spec = load_spec(overrides={"baseline": {"warmup_days": 3}}, use_env=False)
    with pytest.raises(ValueError, match="before the warm-up"):
        World(spec, 3, START)

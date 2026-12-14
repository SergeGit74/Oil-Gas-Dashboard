"""Phase 5: the detectors on hand-built frames, the unified output, the priority function and the leakage test (detectors cannot reach a truth store)."""
# ruff: noqa: E501
import ast
import datetime as dt
from pathlib import Path

import pandas as pd

from deal_finance.anomaly import rules, rules2, unify
from deal_finance.anomaly.view import withhold_erp
from deal_finance.settings import load_yaml

CFG = load_yaml("anomaly.yaml")


def inv(**kw):
    base = {"source_id": "s1", "invoice_no": "INV-1", "invoice_line": 1.0, "deal_id": "DL-1", "vendor": "V", "service": "Freight", "quantity": 1000.0, "rate": 10.0, "contract_rate": 10.0, "amount_usd": 10000.0,
            "invoice_date": dt.date(2026, 9, 1), "recorded_at": dt.date(2026, 9, 1)}
    base.update(kw)
    return base


def test_slip_direction_and_r2_r3():
    assert rules.slip_direction(1000.0, 0.05) == 1 and rules.slip_direction(0.001, 0.05) == -1 and rules.slip_direction(10.0, 0.05) == 0 and rules.slip_direction(0.0, 0.05) == 0
    df = pd.DataFrame([inv(), inv(source_id="s2", invoice_no="INV-2", amount_usd=11500.0), inv(source_id="s3", invoice_no="INV-3", rate=14.0, amount_usd=14000.0), inv(source_id="s4", invoice_no="INV-4", amount_usd=10_000_000.0)])
    r2, r3 = rules.r2_amount_vs_quantity_rate(df, CFG), rules.r3_rate_vs_contract(df, CFG)
    assert list(r2["source_id"]) == ["s2"] and abs(r2["difference"].iloc[0] - 1500.0) < 1e-9          # the x1000 line is left to R1
    assert list(r3["source_id"]) == ["s3"] and abs(r3["financial_impact"].iloc[0] - 4000.0) < 1e-9


def test_r1_flags_a_value_1000_times_too_large_only_when_no_reference_agrees():
    trades = pd.DataFrame([{"deal_id": "DL-1", "trade_type": "Freight", "quantity_mt": 1000.0, "price_usd_mt": 10.0, "source_id": "t1"},
                           {"deal_id": "DL-1", "trade_type": "Physical Sale", "quantity_mt": 1000.0, "price_usd_mt": 500.0, "source_id": "t2"}])
    invs = pd.DataFrame([inv(amount_usd=10_000_000.0)])
    erp = pd.DataFrame([
        {"source_id": "e1", "document_no": "JE-1", "deal_id": "DL-1", "description": "Freight accrual", "currency": "USD", "amount": 10_000_000.0, "posting_date": dt.date(2026, 9, 2)},
        {"source_id": "e2", "document_no": "JE-2", "deal_id": "DL-1", "description": "Freight accrual", "currency": "USD", "amount": 10_000.0, "posting_date": dt.date(2026, 9, 2)},
        {"source_id": "e3", "document_no": "JE-3", "deal_id": "DL-1", "description": "Revenue", "currency": "USD", "amount": 500.0, "posting_date": dt.date(2026, 9, 2)},      # 1/1000 of the sale: not flagged (the reference may be the slip)
        {"source_id": "e4", "document_no": "JE-4", "deal_id": "DL-1", "description": "FX revaluation", "currency": "USD", "amount": 50_000_000.0, "posting_date": dt.date(2026, 9, 2)},
        {"source_id": "e5", "document_no": "JE-5", "deal_id": "DL-1", "description": "FX revaluation", "currency": "USD", "amount": 50_000.0, "posting_date": dt.date(2026, 9, 2)}])
    out = rules.r1_x1000_slip(invs, erp, trades, CFG, None, dt.date(2026, 9, 30))
    assert set(out["source_id"]) == {"s1", "e1"} and (out["anomaly_type"] == "scale_slip_x1000").all()


def test_r4_names_the_deal_whose_freight_trade_matches_and_r6_finds_the_repeat_under_a_new_number():
    trades = pd.DataFrame([{"deal_id": "DL-1", "trade_type": "Freight", "quantity_mt": 1000.0, "price_usd_mt": 10.0}, {"deal_id": "DL-2", "trade_type": "Freight", "quantity_mt": 2500.0, "price_usd_mt": 12.0},
                           {"deal_id": "DL-1", "trade_type": "Physical Sale", "quantity_mt": 1000.0, "price_usd_mt": 500.0, "trade_date": dt.date(2026, 9, 1)}])
    df = pd.DataFrame([inv(), inv(source_id="s2", invoice_no="INV-2", deal_id="DL-1", quantity=2500.0, contract_rate=12.0, rate=12.0, amount_usd=30000.0)])
    r4 = rules2.r4_wrong_deal(df, trades, CFG)
    assert list(r4["source_id"]) == ["s2"] and "DL-2" in r4["note"].iloc[0]
    dup = pd.DataFrame([inv(), inv(source_id="s9", invoice_no="INV-9", rate=10.04, amount_usd=10040.0, invoice_date=dt.date(2026, 9, 3))])
    r6 = rules2.r6_duplicates(dup, CFG)
    assert list(r6["source_id"]) == ["s9"] and r6["expected_value"].iloc[0] == 10000.0


def test_r7_pairs_equal_and_opposite_reallocations_on_two_deals_and_r8_flags_only_the_related_party():
    e = pd.DataFrame([{"source_id": "a", "document_no": "JE-1", "deal_id": "DL-1", "description": "Cost reallocation", "dr_cr": "D", "amount": 90000.0, "currency": "USD", "posting_date": dt.date(2026, 9, 5)},
                      {"source_id": "b", "document_no": "JE-2", "deal_id": "DL-2", "description": "Cost reallocation", "dr_cr": "C", "amount": 90000.0, "currency": "USD", "posting_date": dt.date(2026, 9, 5)},
                      {"source_id": "c", "document_no": "JE-3", "deal_id": "DL-3", "description": "Cost reallocation", "dr_cr": "D", "amount": 5000.0, "currency": "USD", "posting_date": dt.date(2026, 9, 5)}])
    assert sorted(rules2.r7_reallocation(e, CFG)["source_id"]) == ["a", "b"]
    prices = pd.DataFrame({"dq_use": True, "curve_month": "M+0", "unit": "USD/MT", "product": "Diesel 10ppm", "price_usd_bbl_or_mt": 600.0, "timestamp": pd.Timestamp("2026-08-30")}, index=[0])
    rows = [{"source_id": f"t{i}", "trade_line_key": f"TR-{i}", "deal_id": f"DL-{i}", "trade_type": "Physical Sale", "commodity": "Diesel 10ppm", "counterparty": cp, "quantity_mt": 1000.0, "price_usd_mt": p, "trade_date": dt.date(2026, 9, 1)}
            for i, (cp, p) in enumerate([("Other A", 600.0), ("Other B", 606.0), ("Tamarind Strait Petroleum", 520.0), ("Tamarind Strait Petroleum", 601.0)])]
    out = rules2.r8_related_party(pd.DataFrame(rows), prices, CFG)
    assert list(out["source_id"]) == ["t2"] and out["financial_impact"].iloc[0] < 0


def test_unify_merges_methods_gives_a_priority_and_an_explanation_that_says_it_is_not_a_finding():
    a = rules._frame([("invoice_settlement", "s1", "", "INV-1-1", "DL-1", "invoice_settlement", "invoice_rate_vs_contract", 0.4, "rule_r3", 10.0, 14.0, 4.0, 2_000_000.0, "n1")])
    b = rules._frame([("invoice_settlement", "s1", "", "INV-1-1", "DL-1", "invoice_settlement", "invoice_rate_vs_contract", 5.0, "statistical_mad", 10.0, 14.0, 4.0, 2_000_000.0, "n2")])
    u = unify.unify([a, b], CFG, "run1")
    assert len(u) == 1 and u["methods_agreeing"].iloc[0] == 2 and u["investigation_priority"].iloc[0] == "High" and u["run_id"].iloc[0] == "run1"
    assert "not a finding" in u["explanation"].iloc[0] and "rule_r3" in u["explanation"].iloc[0] and "2 methods agree" in u["explanation"].iloc[0]
    assert unify.priority(0.1, 1000.0, 1, CFG) == "Low" and unify.priority(0.1, 60_000.0, 1, CFG) == "Medium"


def test_withheld_view_drops_only_flagged_erp_postings_and_changes_nothing_else():
    frames = {"erp": pd.DataFrame({"source_id": ["e1", "e2"], "dq_use": [True, True]}), "invoices": pd.DataFrame({"source_id": ["s1"], "dq_use": [True]})}
    flags = pd.DataFrame({"anomaly_type": ["scale_slip_x1000", "scale_slip_x1000"], "table": ["erp_accounting", "invoice_settlement"], "source_id": ["e1", "s1"]})
    out = withhold_erp(frames, flags)
    assert list(out["erp"]["dq_use"]) == [False, True] and bool(out["invoices"]["dq_use"].all()) and bool(frames["erp"]["dq_use"].all())


def test_detectors_cannot_reach_a_truth_store():
    """The leakage test: no module of deal_finance/anomaly imports the truth reader, the generator, the evaluation code or the quality ledger of truth."""
    banned = ("truth_reader", "deal_finance.synthetic", "deal_finance.evaluation", "quality_eval", "mess_truth")
    for p in Path("deal_finance/anomaly").glob("*.py"):
        tree = ast.parse(p.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = [node.module or ""] + [a.name for a in node.names] if isinstance(node, ast.ImportFrom) else [a.name for a in node.names] if isinstance(node, ast.Import) else []
            assert not any(b in n for n in names for b in banned), f"{p.name} imports {names}"
        assert "_truth" not in p.read_text(encoding="utf-8"), p.name

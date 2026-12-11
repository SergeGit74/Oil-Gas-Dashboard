"""Phase 3D evaluation helpers: the deal-level error against a clean world, the walk classification, the clean-state cell parser."""

import math

import pandas as pd

from deal_finance.evaluation.phase3d_report import _parse, classify_walk, deal_level


def _tab(rows):
    return pd.DataFrame(rows, columns=["deal_id", "gross_margin", "margin_per_tonne"]).set_index("deal_id")


def test_deal_level_counts_lost_spurious_and_tolerance():
    clean = _tab([("A", 1000.0, 10.0), ("B", 2000.0, 20.0), ("C", 3000.0, 30.0), ("D", 400.0, 4.0)])
    state = _tab([("A", 1000.0, 10.0), ("B", 2500.0, 20.2), ("C", 9000.0, 33.0), ("X", 1.0, 1.0)])
    r = deal_level(state, clean, 0.25)
    assert (r["clean_deals"], r["matched"], r["lost"], r["spurious"]) == (4, 3, 1, 1)
    # errors: A 0, B 0.2 (within), C 3.0, D lost = 4.0
    assert r["within_tolerance"] == 2 and r["share_within_tolerance"] == 0.5
    assert math.isclose(r["margin_abs_error_median"], (0.2 + 3.0) / 2) and math.isclose(
        r["margin_abs_error_mean"], (0 + 0.2 + 3.0 + 4.0) / 4
    )
    assert math.isclose(r["pnl_abs_error_mean_usd"], (0 + 500 + 6000 + 400) / 4)
    assert r["matched_share_within_tolerance"] == 2 / 3


def test_deal_level_counts_a_missing_value_as_an_error():
    clean = _tab([("A", 1000.0, 10.0)])
    state = _tab([("A", float("nan"), float("nan"))])
    r = deal_level(state, clean, 0.25)
    assert r["nan_values"] == 1 and r["within_tolerance"] == 0 and r["margin_abs_error_median"] is None


def test_classify_walk_separates_not_found_wrong_deal_and_walk_wrong():
    assert classify_walk({"deal_id": None}, None, "DL-1") == "deal_not_found"
    assert classify_walk({"deal_id": "DL-2", "gate_pass": True}, None, "DL-1") == "wrong_deal_identified"
    assert classify_walk({"deal_id": "DL-1", "gate_pass": False}, None, "DL-1") == "walk_wrong"
    assert classify_walk({"deal_id": "DL-1", "gate_pass": True}, None, "DL-1") == "pass"


def test_parse_restores_the_type_of_the_standardised_column():
    assert _parse("1250.5", "float64", "quantity_mt") == 1250.5 and math.isnan(_parse("", "float64", "quantity_mt"))
    assert str(_parse("2026-09-01", "object", "trade_date")) == "2026-09-01"
    assert _parse("DL-1001", "str", "deal_id") == "DL-1001"
    assert str(_parse("2026-09-01 10:30:00", "datetime64[us]", "event_time")) == "2026-09-01 10:30:00"

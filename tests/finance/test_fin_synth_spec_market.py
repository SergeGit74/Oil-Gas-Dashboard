"""Spec loading, overrides, the seeded market and the TERM-0001 plan."""
import datetime as dt

import pandas as pd
import pytest

from deal_finance.assumptions import market_assumptions as ma
from deal_finance.synthetic import scenarios as sc
from deal_finance.synthetic.market import Market
from deal_finance.synthetic.spec import load_spec

START = dt.date(2026, 9, 9)


def test_defaults_match_the_agreed_settings():
    s = load_spec(use_env=False)
    assert s.baseline_days == 14 and s.configured_end() == dt.date(2026, 9, 22) and s.anchor_mode == "fixed"
    assert s.daily_rows == 300 and s.max_total_multiplier == 10
    assert s["scan_share"] == {"invoices": 0.25, "bank": 0.20}
    assert s.profile == "realistic_rates" and s.anomaly_rate("invoice_rate") == 0.04


def test_environment_overrides_are_read_through_config(monkeypatch):
    monkeypatch.setenv("SCAN_SHARE_INVOICES", "0.5")
    monkeypatch.setenv("SYNTH_DAILY_ROWS", "123")
    monkeypatch.setenv("FINANCE_BASELINE_ANCHOR", "first_run")
    s = load_spec()
    assert s["scan_share"]["invoices"] == 0.5 and s.daily_rows == 123 and s.anchor_mode == "first_run"
    assert s["scan_share"]["bank"] == 0.20          # untouched
    monkeypatch.setenv("SYNTH_PROFILE", "sample_rates")
    assert load_spec().profile == "sample_rates"


def test_blank_environment_values_mean_default(monkeypatch):
    monkeypatch.setenv("SCAN_SHARE_BANK", "")
    assert load_spec()["scan_share"]["bank"] == 0.20


def test_sample_rates_profile_overrides_only_what_it_lists():
    s = load_spec(overrides={"profile": "sample_rates"}, use_env=False)
    assert s.mess_rate("account_currency_mismatch") == pytest.approx(0.56)
    assert s.anomaly_rate("invoice_amount") == pytest.approx(0.98)
    assert s.mess_rate("name_variant") == 0.12      # inherited from realistic_rates
    with pytest.raises(ValueError):
        load_spec(overrides={"profile": "nope"}, use_env=False)


def test_without_defects_zeroes_every_rate_and_withholds_nothing():
    s = load_spec(use_env=False).without_defects()
    from deal_finance.synthetic import spec as spec_module
    for prof in s["profiles"].values():
        for kind in ("mess", "anomaly"):
            assert all(v == 0 for v in prof.get(kind, {}).values())
    assert s["scan_share"] == {"invoices": 0, "bank": 0}
    assert spec_module.Spec is type(s)


def test_fingerprint_changes_with_the_spec():
    a = load_spec(use_env=False).fingerprint
    assert a == load_spec(use_env=False).fingerprint
    assert a != load_spec(overrides={"daily_rows": 5}, use_env=False).fingerprint


def test_term_configuration_is_internally_consistent():
    s = load_spec(use_env=False)
    assert sc.validate_term(s) == []
    t = sc.term_totals(s)
    assert t["q_total"] == 120000 and t["entry_netback_usd_mt"] == 14.0 and t["final_netback_usd_mt"] == pytest.approx(6.0)
    assert sum(sc.term_planted(s).values()) == pytest.approx(-8.0)
    tl = sc.term_timeline(s, START)
    assert tl["created"] == START - dt.timedelta(days=7) and len(tl["bl"]) == 4
    last_day = START + dt.timedelta(days=13)
    assert all(tl[k] <= last_day for k in ("freight_invoice", "freight_payment", "demurrage_invoice", "reallocation"))
    assert tl["freight_invoice"] < tl["freight_payment"] < tl["demurrage_invoice"] + dt.timedelta(days=1)


def test_validate_term_catches_a_wrong_final_netback():
    s = load_spec(overrides={"scenarios": {"TERM-0001": {"final_netback_usd_mt": 7.0}}}, use_env=False)
    assert any("final_netback" in p for p in sc.validate_term(s))


def test_market_is_deterministic_anchored_and_a_prefix_property_holds():
    s = load_spec(use_env=False)
    a, b = Market(s, 5, START), Market(s, 5, START)
    for bench in a.benchmarks:
        pd.testing.assert_series_equal(a._series[bench], b._series[bench])
    assert a._series["Dubai"].iloc[0] == pytest.approx(ma.assumptions()["benchmarks"]["Fuel Oil 180"]["anchor"], abs=0.01)
    other = Market(s, 6, START)
    assert not other._series["Dubai"].equals(a._series["Dubai"])
    short = Market(load_spec(overrides={"market_horizon_days": 100}, use_env=False), 5, START)
    n = len(short._series["Dubai"])
    assert n < len(a._series["Dubai"])
    assert list(short._series["Dubai"]) == list(a._series["Dubai"].iloc[:n])   # Dubai is not touched by the TERM-0001 plan


def test_window_average_matches_the_phase1_pricing_period_rule():
    s = load_spec(use_env=False)
    m = Market(s, 5, START)
    table = m.price_table("Dubai", START, START + dt.timedelta(days=60)).assign(
        recorded_at=lambda d: d["valid_date"] + pd.Timedelta(hours=18))
    bl = dt.date(2026, 10, 7)
    expected = ma.pricing_period_average(table, "Dubai", bl, "2030-01-01")["average"]
    assert m.window_average("Dubai", bl) == pytest.approx(expected)


def test_term_overrides_plant_the_price_and_fx_moves():
    s = load_spec(use_env=False)
    m = Market(s, 5, START)
    o = m.overrides
    tl = sc.term_timeline(s, START)
    bench = "Argus Gasoil"
    for bl in tl["bl"]:                                            # every lot's pricing window averages the planted level
        assert m.window_average(bench, bl) == pytest.approx(o["window_level"], abs=1e-9)
    assert o["window_level"] - o["reference_price"] == pytest.approx(3.0, abs=0.006)
    pay = m.usd_per_unit("EUR", tl["freight_payment"])
    inv = m.usd_per_unit("EUR", tl["freight_invoice"])
    assert pay - inv == pytest.approx(o["fx_payment"] - o["fx_invoice"])
    eur_total = sc.term_totals(s)["freight_final_usd_mt"] * 120000 / inv
    assert eur_total * (pay - inv) == pytest.approx(96000, rel=1e-6)   # the planted fx loss, 0.8 USD/t x 120,000 t


def test_no_term_override_when_the_baseline_is_too_short():
    s = load_spec(overrides={"baseline": {"days": 1}}, use_env=False)
    assert Market(s, 5, START).overrides == {}

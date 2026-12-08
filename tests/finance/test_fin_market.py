"""Unit conversion, FX rules, price tables and as-of access (rows recorded after T are never visible)."""
import pandas as pd
import pytest

from deal_finance.assumptions import market_assumptions as ma

GRADES = ["Jet A1", "Diesel 10ppm", "Naphtha", "Fuel Oil 180", "Brent"]


@pytest.mark.parametrize("grade", GRADES)
def test_price_and_quantity_conversion_round_trip(grade):
    d = ma.bbl_per_mt(grade)
    assert 5.5 < d < 10  # sanity band for barrels per tonne of oil products
    assert ma.convert_price(ma.convert_price(80.0, "USD/BBL", "USD/MT", grade), "USD/MT", "USD/BBL", grade) == pytest.approx(80.0)
    assert ma.convert_quantity(ma.convert_quantity(1000.0, "MT", "BBL", grade), "BBL", "MT", grade) == pytest.approx(1000.0)


def test_known_conversion_values():
    assert ma.convert_price(100, "USD/BBL", "USD/MT", "Diesel 10ppm") == pytest.approx(745.0)
    assert ma.convert_quantity(1000, "MT", "BBL", "Jet A1") == pytest.approx(7880.0)
    assert ma.convert_price(5, "USD/MT", "USD/MT", "Naphtha") == 5.0


def test_value_per_tonne_equals_value_per_barrel_times_barrels():
    # a cargo is worth the same in either unit: price/bbl * bbl == price/mt * mt
    grade, mt = "Naphtha", 40000.0
    p_bbl = 70.0
    assert p_bbl * ma.convert_quantity(mt, "MT", "BBL", grade) == pytest.approx(ma.convert_price(p_bbl, "USD/BBL", "USD/MT", grade) * mt)


def test_unsupported_conversions_and_unknown_grade_fail_loudly():
    with pytest.raises(ValueError):
        ma.convert_price(1, "USD/GAL", "USD/MT", "Naphtha")
    with pytest.raises(KeyError):
        ma.bbl_per_mt("Unobtainium")
    with pytest.raises(KeyError):
        ma.bbl_per_mt("status")  # a metadata key in the table is not a grade
    with pytest.raises(KeyError):
        ma.benchmark_for("Unobtainium")


def test_energy_units():
    assert ma.mmbtu_to_mwh(ma.mwh_to_mmbtu(10.0)) == pytest.approx(10.0)
    assert ma.mwh_to_mmbtu(1.0) == pytest.approx(3.412142)
    assert ma.mmbtu_to_gj(1.0) == pytest.approx(1.055056)


def test_seed_derivation_is_stable_and_label_sensitive():
    assert ma.derive_seed(1, "fx", "EUR") == ma.derive_seed(1, "fx", "EUR")
    assert ma.derive_seed(1, "fx", "EUR") != ma.derive_seed(1, "fx", "GBP")
    assert ma.derive_seed(1, "fx") != ma.derive_seed(2, "fx")


def test_as_of_timestamp_meaning():
    assert ma.as_of_timestamp("2026-09-01") == pd.Timestamp("2026-09-01 23:59:59")
    assert ma.as_of_timestamp(pd.Timestamp("2026-09-01").date()) == pd.Timestamp("2026-09-01 23:59:59")
    assert ma.as_of_timestamp(pd.Timestamp("2026-09-01 08:00")) == pd.Timestamp("2026-09-01 08:00")
    assert ma.as_of_timestamp("2026-09-01 08:00") == pd.Timestamp("2026-09-01 08:00")


# ---- FX ----

def fx():
    return ma.fx_table("2026-07-01", "2026-09-30", "2026-10-01", seed=7)


def test_fx_table_is_deterministic_anchored_and_stamped():
    a, b = fx(), fx()
    pd.testing.assert_frame_equal(a, b)
    eur = a[a["currency"] == "EUR"]
    assert eur.iloc[-1]["usd_per_unit"] == pytest.approx(ma.assumptions()["fx"]["anchors"]["EUR"])
    assert set(a["source"]) == {"peg", "synthetic_walk"} and a["as_of_ts"].notna().all()
    aed = a[a["currency"] == "AED"]["usd_per_unit"]
    assert aed.nunique() == 1 and aed.iloc[0] == pytest.approx(1 / 3.6725)


def test_fx_as_of_never_sees_rows_recorded_later():
    t = fx()
    d = pd.Timestamp("2026-08-10")
    recorded = t[(t["currency"] == "EUR") & (t["valid_date"] == d)].iloc[0]["recorded_at"]
    before = recorded - pd.Timedelta(seconds=1)
    prev_day = ma.usd_per_unit_as_of(t, "EUR", d, before)       # day D not recorded yet: falls back to D-1
    on_time = ma.usd_per_unit_as_of(t, "EUR", d, recorded)
    expected_prev = t[(t["currency"] == "EUR") & (t["valid_date"] == d - pd.Timedelta(days=1))].iloc[0]["usd_per_unit"]
    assert prev_day == pytest.approx(expected_prev)
    assert on_time == pytest.approx(t[(t["currency"] == "EUR") & (t["valid_date"] == d)].iloc[0]["usd_per_unit"])
    assert ma.usd_per_unit_as_of(t, "EUR", d, "2026-06-30") is None  # nothing known yet


def test_usd_is_one_and_to_usd_converts():
    t = fx()
    assert ma.usd_per_unit_as_of(t, "USD", "2026-08-01", "2026-08-01") == 1.0
    assert ma.to_usd(3.6725, "AED", t, "2026-08-01", "2026-08-02") == pytest.approx(1.0)


def test_rate_choice_by_purpose():
    kw = {"invoice_date": "2026-08-01", "period_end": "2026-08-31", "value_date": "2026-09-05"}
    assert ma.rate_date("invoice", **kw) == "2026-08-01"
    assert ma.rate_date("accrual", **kw) == "2026-08-31"
    assert ma.rate_date("settlement", **kw) == "2026-09-05"
    with pytest.raises(ValueError):
        ma.rate_date("settlement", invoice_date="2026-08-01")


# ---- prices ----

def walk(benchmark="Dubai", **over):
    args = dict(benchmark=benchmark, unit="USD/MT", start="2026-07-01", end="2026-09-30", anchor=440.0,
                annual_vol=0.3, as_of_ts="2026-10-01", seed=11)
    args.update(over)
    return ma.synthetic_price_walk(**args)


def test_walk_is_deterministic_anchored_business_days_and_differs_per_benchmark():
    a, b = walk(), walk()
    pd.testing.assert_frame_equal(a, b)
    assert a.iloc[-1]["price"] == pytest.approx(440.0)
    assert (a["valid_date"].dt.dayofweek < 5).all() and (a["price"] > 0).all()
    assert not walk("Other")["price"].equals(a["price"])
    assert set(a["price_source"]) == {"synthetic_walk"}


def test_price_as_of_ignores_prices_recorded_later():
    t = walk()
    day = t.iloc[20]
    just_before = day["recorded_at"] - pd.Timedelta(seconds=1)
    got = ma.price_as_of(t, "Dubai", day["valid_date"], just_before)
    assert got["valid_date"] < day["valid_date"]                       # the day's own price is not yet known
    assert ma.price_as_of(t, "Dubai", day["valid_date"], day["recorded_at"])["price"] == pytest.approx(day["price"])
    assert ma.price_as_of(t, "Dubai", "2026-01-01", "2026-12-31") is None
    assert ma.price_as_of(t, "Nope", "2026-08-01", "2026-12-31") is None


def test_splice_keeps_real_rows_and_scales_history_for_continuity():
    syn = walk(benchmark="Brent", unit="USD/BBL", anchor=75.0)
    real_days = pd.bdate_range("2026-09-01", "2026-09-30")
    real = pd.DataFrame({"benchmark": "Brent", "unit": "USD/BBL", "valid_date": real_days,
                         "price": 90.0 + 0.1 * pd.Series(range(len(real_days))).to_numpy(),
                         "recorded_at": real_days + pd.Timedelta(hours=18), "source": "dashboard_price_daily"})
    out, info = ma.splice_with_real(syn, real)
    assert info["spliced"] and set(out["price_source"]) == {"real_proxy", "synthetic_walk"}
    first_real = real_days[0]
    assert (out[out["valid_date"] >= first_real]["price_source"] == "real_proxy").all()
    assert (out[out["valid_date"] < first_real]["price_source"] == "synthetic_walk").all()
    assert out["valid_date"].is_monotonic_increasing and out["valid_date"].is_unique
    # continuity: the synthetic value on the splice day, scaled, equals the first real price
    syn_at = syn[syn["valid_date"] <= first_real].iloc[-1]["price"]
    assert syn_at * info["factor"] == pytest.approx(90.0)


def test_splice_edge_cases():
    syn = walk(benchmark="Brent", unit="USD/BBL", anchor=75.0)
    out, info = ma.splice_with_real(syn, pd.DataFrame())
    assert not info["spliced"] and len(out) == len(syn)
    early = pd.DataFrame({"benchmark": "Brent", "unit": "USD/BBL", "valid_date": [pd.Timestamp("2026-01-05")],
                          "price": [80.0], "recorded_at": [pd.Timestamp("2026-01-05 18:00")], "source": "x"})
    out2, info2 = ma.splice_with_real(syn, early)   # real history starts before any synthetic day
    assert not info2["spliced"] and set(out2["price_source"]) == {"real_proxy"}


def test_pricing_period_average_and_open_period():
    t = walk()
    bl = pd.Timestamp("2026-08-14")
    full = ma.pricing_period_average(t, "Dubai", bl, "2026-12-31")
    window = t[(t["valid_date"] >= bl - pd.Timedelta(days=2)) & (t["valid_date"] <= bl + pd.Timedelta(days=2))]
    assert full["average"] == pytest.approx(window["price"].mean()) and full["complete"] and full["n_observations"] == len(window)
    partial = ma.pricing_period_average(t, "Dubai", bl, bl)       # only prices up to B/L day are known
    assert not partial["complete"] and partial["n_observations"] < full["n_observations"]
    empty = ma.pricing_period_average(t, "Dubai", bl, "2026-01-01")
    assert empty["average"] is None and empty["n_observations"] == 0

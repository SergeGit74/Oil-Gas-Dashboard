"""Phase 4: first-release series, the seasonal gate, leakage and the narrowed model set. Hand-built series; no world is generated."""

# ruff: noqa: E501  (long docstring and report lines)
import numpy as np
import pandas as pd

from deal_finance.forecasting import backtest, metrics
from deal_finance.forecasting import models as M
from deal_finance.forecasting.series import build_first_release, cut_asof
from deal_finance.settings import load_yaml

CFG = load_yaml("forecasting.yaml")


def weekly(n, seed=0, noise=0.0):
    idx = pd.date_range("2026-09-01", periods=n, freq="D")
    base = np.array([1.0, 1.0, 1.1, 1.1, 1.0, 0.3, 0.25])
    rng = np.random.default_rng(seed)
    return pd.Series([100 * base[d.dayofweek] + rng.normal(0, noise) for d in idx], index=idx)


def frames():
    inv = pd.DataFrame({"invoice_no": ["I1", "I1", "I2"], "invoice_line": [1.0, 1.0, 1.0], "amount_usd": [100.0, 999.0, 50.0], "dq_use": True, "drop_kind": ["baseline", "batch", "baseline"], "payment_status": ["Open", "Paid", "Open"],
                        "recorded_at": [pd.Timestamp("2026-09-01").date(), pd.Timestamp("2026-09-05").date(), pd.Timestamp("2026-09-02").date()]})
    bank = pd.DataFrame({"bank_txn_id": ["B1"], "currency": ["USD"], "debit_credit": ["C"], "amount": [10.0], "dq_use": True, "drop_kind": ["baseline"], "recorded_at": [pd.Timestamp("2026-09-02").date()]})
    erp = pd.DataFrame({"document_no": ["J1", "J2"], "currency": ["USD", "EUR"], "amount": [-5.0, 7.0], "dq_use": True, "drop_kind": ["baseline", "baseline"],
                        "recorded_at": [pd.Timestamp("2026-09-01").date(), pd.Timestamp("2026-09-03").date()]})
    return {"invoices": inv, "bank": bank, "erp": erp}


def test_first_release_keeps_the_first_version_and_a_later_version_changes_no_earlier_day():
    s = build_first_release(frames())
    assert s.loc["2026-09-01", "inv_amount"] == 100.0 and s["inv_count"].sum() == 2          # the 999 update on 09-05 is a later version of I1
    cut = build_first_release(cut_asof(frames(), "2026-09-03"))
    pd.testing.assert_frame_equal(cut, s.loc[cut.index])                                      # the series cut at day 3 equals the full series on those days
    assert s.loc["2026-09-03", "erp_count"] == 1 and s.loc["2026-09-03", "erp_amount_usd"] == 0.0     # a EUR posting is counted, not summed


def test_the_seasonal_gate_needs_three_full_weekly_cycles():
    assert not M.seasonal_allowed(20, 3) and M.seasonal_allowed(21, 3)
    assert M.holt_winters(weekly(20), 7, min_cycles=3) is None
    out = M.holt_winters(weekly(21), 7, min_cycles=3)
    assert out is not None and len(out["pred"]) == 7


def test_baselines_on_a_weekly_series():
    y = weekly(28)
    sn = M.seasonal_naive(y, 7)["pred"]
    np.testing.assert_allclose(sn, y.iloc[-7:].to_numpy())                                    # next Monday = last Monday, and so on
    assert M.naive(y, 3)["pred"].tolist() == [float(y.iloc[-1])] * 3
    assert abs(M.drift(pd.Series([1.0, 2.0, 3.0], index=pd.date_range("2026-01-01", periods=3)), 2)["pred"][1] - 5.0) < 1e-9


def test_a_forecast_made_at_an_origin_does_not_change_when_later_data_change():
    y = weekly(60, noise=2.0)
    cfg = {**CFG, "first_origin_index": 30}
    a, _ = backtest.run(y, cfg)
    z = y.copy()
    z.iloc[45:] = z.iloc[45:] * 7 + 1000                                                      # damage everything after day 44
    b, _ = backtest.run(z, cfg)
    ka = a[(a["origin_index"] <= 37)][["model", "origin_index", "step", "pred"]].reset_index(drop=True)
    kb = b[(b["origin_index"] <= 37)][["model", "origin_index", "step", "pred"]].reset_index(drop=True)
    pd.testing.assert_frame_equal(ka, kb)                                                     # origins up to 37 only look at days <= 37 (targets <= 44)


def test_ridge_features_use_only_days_up_to_the_origin():
    y = np.arange(40, dtype=float)
    d = pd.date_range("2026-09-01", periods=40, freq="D")
    f1 = M.ridge_features(y, d, 25, 3)
    y2 = y.copy()
    y2[26:] = -999.0
    assert f1 == M.ridge_features(y2, d, 25, 3)


def test_the_backtest_gate_skips_the_seasonal_model_below_three_cycles_and_says_why():
    y = weekly(40, noise=1.0)
    fc, skips = backtest.run(y, {**CFG, "first_origin_index": 14})
    assert any(m == "holt_winters" and "needs 21" in why for m, _, why in skips)
    assert fc[fc["model"] == "holt_winters"]["origin_index"].min() >= 20


def test_the_selection_rule_takes_the_simplest_model_within_five_percent_of_the_best():
    board = pd.DataFrame({"model": ["ridge", "seasonal_naive", "holt_winters"], "sum7_wape": [10.0, 10.4, 20.0]})
    assert backtest.select(board, CFG)["selected"] == "seasonal_naive"
    board = pd.DataFrame({"model": ["ridge", "seasonal_naive"], "sum7_wape": [10.0, 10.6]})
    assert backtest.select(board, CFG)["selected"] == "ridge"


def test_the_seasonal_index_recovers_a_planted_weekly_pattern_and_metrics_basics():
    y = weekly(84, noise=1.0)
    idx = backtest.seasonal_index(y)
    true = np.array([1.0, 1.0, 1.1, 1.1, 1.0, 0.3, 0.25])
    true = true / true.mean()
    assert np.max(np.abs(idx - true)) < 0.1
    assert metrics.wape([10, 10], [9, 11]) == 10.0 and metrics.bias([1, 2], [2, 3]) == 1.0


def test_the_phase_4_rules_are_frozen():
    """Log row 51: frozen before any fresh-seed (51-53) world was generated."""
    c = load_yaml("forecasting.yaml")
    assert c["horizon_days"] == 7 and c["min_seasonal_cycles"] == 3 and c["first_origin_index"] == 20 and c["skip_drop_kinds"] == ["history"]
    assert c["world"]["baseline_days"] == 77 and c["world"]["daily_rows"] == 300
    assert c["series"] == ["inv_count", "inv_amount", "bank_count", "bank_in_usd", "bank_out_usd", "bank_net_usd", "erp_count", "erp_amount_usd"]
    assert c["interval"] == {"quantiles": [0.1, 0.9], "min_realised_errors": 10}
    assert c["selection"]["tolerance"] == 0.05 and c["selection"]["simplicity_order"][0] == "seasonal_naive" and c["selection"]["simplicity_order"][-2:] == ["holt_winters", "ridge"]
    a = c["acceptance"]
    r3 = a["R3_pattern_recovery"]
    assert r3["series"] == ["inv_count", "erp_count", "bank_count"] and r3["weekday_indices_within"] == 0.10 and r3["min_weekdays_within"] == 6
    assert r3["reference"] == "clean_world_same_series" and r3["profile"] == "realistic_rates"
    assert a["R4_interval_coverage"] == {"min": 0.70, "max": 0.90}
    assert a["R6_value_claim"]["min_improvement"] == 0.05 and a["R6_value_claim"]["profile"] == "realistic_rates"
    assert c["fresh_seeds"] == [51, 52, 53] and c["item_4a"]["fresh_seeds"] == [61, 62, 63]
    assert c["dev_worlds"][0]["seed"] == 11 and all(w["seed"] in (11, 20260101) for w in c["dev_worlds"])


def test_the_paid_series_counts_the_first_paid_version_and_cash_timing_uses_vendor_history(tmp_path):
    from deal_finance.forecasting import cash_timing, tracking
    s = build_first_release(frames())
    assert s.loc["2026-09-05", "inv_paid_count"] == 1                    # I1's second version is Paid and first recorded on 09-05
    day = lambda d: pd.Timestamp(d).date()                               # noqa: E731
    rows = []
    for i in range(6):                                                   # six invoices of one vendor, each paid 3 days after its first release
        rows.append({"invoice_no": f"P{i}", "invoice_line": 1.0, "vendor": "V", "deal_id": "DL-1", "amount_usd": 100.0, "payment_status": "Open", "dq_use": True, "drop_kind": "baseline", "recorded_at": day("2026-09-01")})
        rows.append({**rows[-1], "payment_status": "Paid", "recorded_at": day("2026-09-04")})
    rows.append({"invoice_no": "O1", "invoice_line": 1.0, "vendor": "V", "deal_id": "DL-2", "amount_usd": 500.0, "payment_status": "Open", "dq_use": True, "drop_kind": "baseline", "recorded_at": day("2026-09-05")})
    out = cash_timing.forecast(pd.DataFrame(rows), "2026-09-06", 7)
    assert abs(out["pred"].sum() - 500.0) < 1e-9 and abs(out["pred"][1] - 500.0) < 1e-9          # open since 09-05, age 1 day, vendor pays after 3 days: day 09-08 (step 2)
    assert out["explain"]["top_invoices"][0]["invoice_no"] == "O1"
    assert tracking.tracking_uri(tmp_path).startswith("file:")


def test_the_phase_4b_additions_are_frozen():
    """Log row 53: frozen before any fresh-seed world was generated."""
    c = load_yaml("forecasting.yaml")
    assert c["series_classes"] == {"counts": ["inv_count", "bank_count", "erp_count", "inv_paid_count"], "amounts": ["inv_amount", "erp_amount_usd", "inv_paid_amount"],
                                   "bank": ["bank_in_usd", "bank_out_usd", "bank_net_usd"]}
    assert c["ablation"]["compare"] == ["ridge", "ridge_ctx"] and c["ablation"]["context"] == ["benchmark_price_change_1d", "benchmark_price_change_7d"]
    assert "1.5 times" in c["robust_baseline_attribution"] and c["fresh_profile_scored"] == "realistic_rates"


def test_the_context_ridge_uses_only_context_up_to_the_origin_and_needs_it():
    from deal_finance.forecasting.series import build_context
    y = weekly(60, noise=2.0)
    assert M.ridge_ctx(y, 7) is None
    ctx = pd.DataFrame({"price_ret_1": np.linspace(0, 0.1, 60), "price_ret_7": np.linspace(0, 0.2, 60)}, index=y.index)
    a = M.ridge_ctx(y.iloc[:50], 7, ctx=ctx.iloc[:50])
    ctx2 = ctx.copy()
    ctx2.iloc[50:] = 9.0
    b = M.ridge_ctx(y.iloc[:50], 7, ctx=ctx2.iloc[:50])
    np.testing.assert_allclose(a["pred"], b["pred"])
    pf = pd.DataFrame({"dq_use": True, "curve_month": "M+0", "unit": "USD/MT", "price_usd_bbl_or_mt": [100.0, 110.0], "recorded_at": [pd.Timestamp("2026-09-01").date(), pd.Timestamp("2026-09-03").date()]})
    c = build_context({"price_feeds": pf}, pd.date_range("2026-09-01", periods=4, freq="D"))
    assert abs(c.loc["2026-09-03", "price_ret_1"] - 0.1) < 1e-9 and c.loc["2026-09-01", "price_ret_1"] == 0.0 and c.loc["2026-09-04", "price_ret_1"] == 0.0

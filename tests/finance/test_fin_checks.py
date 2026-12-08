"""The checks harness: every check is logged, failures raise, and a fanned-out join must fail."""
import pandas as pd
import pytest

from deal_finance.checks import (
    CheckFailure,
    CheckLog,
    assert_no_future_data,
    assert_rowcount,
    assert_unique_key,
    checked_merge,
    control_total,
    population_report,
)


def test_fanned_out_join_must_fail():
    deals = pd.DataFrame({"deal_id": ["A", "B"], "qty": [1, 2]})
    dup_costs = pd.DataFrame({"deal_id": ["A", "A", "B"], "cost": [1.0, 2.0, 3.0]})  # A appears twice: fan-out
    log = CheckLog()
    with pytest.raises(CheckFailure):
        checked_merge(deals, dup_costs, "deal_id", "deals_costs", log=log)
    assert not log.ok and log.failed[0]["check"] == "unique_key:deals_costs:right"


def test_clean_join_passes_and_is_logged():
    deals = pd.DataFrame({"deal_id": ["A", "B", "C"], "qty": [1, 2, 3]})
    costs = pd.DataFrame({"deal_id": ["A", "B"], "cost": [1.0, 2.0]})
    log = CheckLog()
    out = checked_merge(deals, costs, "deal_id", "deals_costs", log=log)
    assert len(out) == 3 and log.ok
    assert [r["check"] for r in log.results] == ["unique_key:deals_costs:right", "rowcount:deals_costs:after_join"]


def test_one_to_one_checks_the_left_side_too():
    left = pd.DataFrame({"k": [1, 1], "a": [1, 2]})
    right = pd.DataFrame({"k": [1], "b": [3]})
    with pytest.raises(CheckFailure):
        checked_merge(left, right, "k", "x", expect="one_to_one")


def test_unique_key_reports_nulls_and_duplicates():
    df = pd.DataFrame({"k": ["a", "a", None]})
    with pytest.raises(CheckFailure):
        assert_unique_key(df, "k", "t")
    ok = assert_unique_key(pd.DataFrame({"k": ["a", "b"]}), ["k"], "t")
    assert ok["status"] == "pass"


def test_rowcount_expected_range_and_tolerance():
    assert assert_rowcount("t", 10, expected=10)["status"] == "pass"
    with pytest.raises(CheckFailure):
        assert_rowcount("t", 11, expected=10)
    assert assert_rowcount("t", 11, expected=10, tolerance=1)["status"] == "pass"
    with pytest.raises(CheckFailure):
        assert_rowcount("t", 3, minimum=5)
    with pytest.raises(ValueError):
        assert_rowcount("t", 3)


def test_population_report_is_logged_and_never_fails():
    log = CheckLog()
    row = population_report("dropna on amount", 100, 97, log=log)
    assert row["detail"] == {"before": 100, "after": 97, "removed": 3}
    assert log.results[0]["status"] == "info" and log.ok


def test_no_future_data():
    df = pd.DataFrame({"d": ["2026-09-01", "2026-09-02"]})
    assert assert_no_future_data(df, "d", "2026-09-02", "t")["status"] == "pass"
    with pytest.raises(CheckFailure):
        assert_no_future_data(df, "d", "2026-09-01", "t")


def test_control_total_tolerances_come_from_config():
    assert control_total("t", 100.005, 100.0)["status"] == "pass"
    with pytest.raises(CheckFailure):
        control_total("t", 100.5, 100.0)
    assert control_total("t", 100.5, 100.0, abs_tol=1.0)["status"] == "pass"


def test_manifest_and_raise_if_failed():
    log = CheckLog()
    with pytest.raises(CheckFailure):
        assert_rowcount("t", 1, expected=2, log=log)
    manifest = log.to_manifest()
    assert manifest["n_checks"] == 1 and manifest["n_failed"] == 1
    with pytest.raises(CheckFailure):
        log.raise_if_failed()

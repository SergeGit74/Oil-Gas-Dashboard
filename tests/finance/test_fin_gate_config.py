"""Phase 6: the publish-gate thresholds are frozen (log row 59) before the first refresh was run."""

from deal_finance.settings import finance_config


def test_gate_thresholds_are_frozen():
    p = finance_config()["pipeline"]
    g = p["gate"]
    assert g["reconciliation_floor"] == {"L1": 0.60, "L3": 0.55, "L4": 0.45} and g["reconciliation_min_population"] == 20
    assert g["max_fan_out_one_to_one"] == 0 and g["max_uniqueness_repeats"] == 0
    for k in (
        "require_snapshot_regression",
        "require_no_future_data",
        "require_bridge_ran",
        "require_recon_to_gl_ran",
        "require_schema_valid_outputs",
    ):
        assert g[k] is True
    assert p["fx"] == {"seed": 7, "span_days": 900} and p["catch_up_max_days"] == 7 and p["basis"] == "v1"
    assert p["stages"][0] == "batch" and p["stages"][-1] == "publish"


def test_quality_mode_is_frozen_after_the_first_replay():
    """Log row 60: daily deltas left one-to-one L1 links duplicated across days (gate failed on 10 of 23 replay days); the refresh runs a full quality run each day while it is cheap."""
    q = finance_config()["pipeline"]["quality"]
    assert q == {"mode": "auto", "full_budget_seconds": 480}

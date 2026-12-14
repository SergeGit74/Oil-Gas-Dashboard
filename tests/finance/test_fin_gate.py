# ruff: noqa: E501
"""Phase 6: the publish gate on hand-built evidence (frozen thresholds, log row 59)."""
import copy

from deal_finance.pipeline import gate
from deal_finance.settings import finance_config

CFG = finance_config()["pipeline"]


def good():
    layers = [{"link_type": "L1", "population": 100, "matched": 80, "fan_out_one_to_one": 0}, {"link_type": "L2a", "population": 50, "matched": 20, "fan_out_one_to_one": 0},
              {"link_type": "L3", "population": 100, "matched": 70, "fan_out_one_to_one": 0}, {"link_type": "L4", "population": 100, "matched": 60, "fan_out_one_to_one": 0}]
    return {"layers": layers, "uniqueness": {"trade_line_key_repeats_after_latest": 0, "erp_document_repeats_after_unique": 0}, "snapshot_regression": True, "leaks": {},
            "control_totals_ok": True, "bridge_ran": True, "recon_gl_ran": True, "forecast_columns": gate.FORECAST_COLUMNS, "anomaly_columns": gate.ANOMALY_COLUMNS}


def test_a_sound_run_passes_and_the_walk_is_not_a_condition():
    v = gate.evaluate(good(), CFG)
    assert v["passed"] and v["reasons"] == []
    assert not any("walk" in c["check"] or "residual" in c["check"] for c in v["checks"])


def test_each_failure_is_named():
    cases = {
        "recon_floor_L1": lambda e: e["layers"][0].update(matched=59),
        "recon_floor_L3": lambda e: e["layers"][2].update(matched=54),
        "recon_floor_L4": lambda e: e["layers"][3].update(matched=44),
        "fan_out_L1": lambda e: e["layers"][0].update(fan_out_one_to_one=1),
        "keys_unique": lambda e: e["uniqueness"].update(erp_document_repeats_after_unique=2),
        "as_of_regression": lambda e: e.update(snapshot_regression=False),
        "no_future_data": lambda e: e.update(leaks={"trades": "2027-01-01"}),
        "control_totals": lambda e: e.update(control_totals_ok=False),
        "bridge_ran": lambda e: e.update(bridge_ran=False),
        "recon_to_gl_ran": lambda e: e.update(recon_gl_ran=False),
        "forecast_schema": lambda e: e.update(forecast_columns=["series"]),
        "anomaly_schema": lambda e: e.update(anomaly_columns=None),
    }
    for name, mutate in cases.items():
        e = copy.deepcopy(good())
        mutate(e)
        v = gate.evaluate(e, CFG)
        assert not v["passed"] and any(r.startswith(name) for r in v["reasons"]), (name, v["reasons"])


def test_a_thin_layer_is_reported_not_gated_and_l2a_is_not_gated():
    e = good()
    e["layers"][0].update(population=19, matched=0)
    e["layers"][1].update(population=500, matched=1)
    v = gate.evaluate(e, CFG)
    assert v["passed"] and any(c["check"] == "recon_floor_L1" and "not gated" in c["detail"] for c in v["checks"])

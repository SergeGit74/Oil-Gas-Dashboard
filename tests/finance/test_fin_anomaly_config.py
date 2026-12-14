"""Phase 5: the frozen detection settings and acceptance numbers (log row 56 freezes R1-R3 before the first dev look)."""
from deal_finance.settings import load_yaml


def test_r1_r2_r3_settings_and_acceptance_are_frozen():
    c = load_yaml("anomaly.yaml")
    r = c["rules"]
    assert r["r1_x1000_slip"] == {"band_log10": 0.05, "normal_log10": 0.35, "min_amount_usd": 1.0}
    assert r["r2_amount_vs_quantity_rate"] == {"tolerance_rel": 0.02} and r["r3_rate_vs_contract"] == {"tolerance_rel": 0.05}
    a = c["acceptance"]
    assert a["R1_x1000"]["recall_min"] == 0.80 and a["R1_x1000"]["false_flag_share_max"] == 0.05
    assert a["R2_amount_vs_qty_rate"]["recall_min"] == 0.90 and a["R2_amount_vs_qty_rate"]["precision_min"] == 0.90
    assert a["R3_rate_vs_contract"]["recall_min"] == 0.90 and a["R3_rate_vs_contract"]["precision_min"] == 0.90
    assert c["fresh_seeds"] == [71, 72, 73]


def test_r4_to_r8_settings_and_acceptance_are_frozen_after_the_dev_look():
    """Log row 57."""
    c = load_yaml("anomaly.yaml")
    r = c["rules"]
    assert r["r4_wrong_deal"] == {"quantity_tolerance_rel": 0.005, "rate_tolerance_rel": 0.01, "services_without_trade": ["Inspection", "Agency", "Storage", "Demurrage"], "min_days_between_same_service": 3, "candidate_window_days": 30}
    assert r["r5_wrong_period"] == {"max_days": 14, "amount_tolerance_rel": 0.005, "amount_tolerance_rel_foreign": 0.25}
    assert r["r6_duplicates"] == {"window_days": 5, "quantity_tolerance_rel": 0.005, "rate_tolerance_rel": 0.01}
    assert r["r7_reallocation"] == {"window_days": 2, "amount_tolerance_rel": 0.001}
    assert r["r8_related_party"] == {"related_parties": ["Tamarind Strait Petroleum"], "tolerance_rel": 0.05}
    assert r["statistical"] == {"modified_z_threshold": 3.5, "class_level_factor": 30, "class_level_min_usd": 1000000}
    assert c["priority"] == {"impact_high_usd": 1000000, "impact_medium_usd": 50000, "score_high": 0.25, "max_agreement_points": 2, "high_points": 3, "medium_points": 1}
    a = c["acceptance_r4_r8"]
    assert a["R4_wrong_deal"]["recall_min"] == 0.25 and a["R4_wrong_deal"]["explained_precision_min"] == 0.60
    assert (a["R5_wrong_period"]["recall_min"], a["R5_wrong_period"]["precision_min"]) == (0.35, 0.70)
    assert (a["R6_duplicates"]["recall_min"], a["R6_duplicates"]["precision_min"]) == (0.80, 0.70)
    assert (a["R7_reallocation"]["recall_min"], a["R7_reallocation"]["precision_min"]) == (0.80, 0.50)
    assert (a["R8_related_party"]["recall_min"], a["R8_related_party"]["precision_min"]) == (0.70, 0.50)
    assert a["impact_captured_min"] == 0.70

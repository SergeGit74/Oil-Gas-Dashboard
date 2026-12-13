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

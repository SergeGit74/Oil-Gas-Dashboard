"""Phase 3 settings are frozen before the first bridge is computed (docs/VERIFICATION_LOG.md row 33). A change needs a new dated row and both figures."""
from deal_finance.settings import load_yaml


def test_the_phase_3_settings_are_frozen():
    cfg = load_yaml("pnl.yaml")
    b = cfg["bridge"]
    assert b["attribution_order"] == ["price", "fx", "freight", "demurrage", "reallocation", "other"]
    assert b["tolerance_per_component_usd_mt"] == 0.15 and b["residual_tolerance_usd_mt"] == 0.25
    assert b["gate"] == "report_plainly" and b["scenario_deal_rule"] == "scenario_spec_match"
    assert cfg["as_of"]["rule"] == "recorded_at <= T"
    assert cfg["reconciliation"]["layers"] == ["trade_terminal", "trade_invoice", "invoice_erp", "erp_bank", "trade_price"]
    assert cfg["reconciliation"]["scan_only_rows"] == "unrecovered_until_checkpoint_4"
    assert cfg["allocation"]["default_basis"] == "v1"
    assert load_yaml("allocation_bases/v1.yaml")["rule"] == "by_volume" and load_yaml("allocation_bases/v2.yaml")["rule"] == "by_days"
    assert cfg["canonical"]["trade_line_deal"] == "modal_nonblank_over_versions"
    assert cfg["entry_view"]["known_lines"] == ["freight", "storage", "inspection", "agency"]
    assert cfg["entry_view"]["contingent_lines"] == ["demurrage", "claim", "fx", "reallocation"]
    assert cfg["canonical"]["tie_rule"] == "most_sibling_lines_same_date_and_counterparty_then_earliest"
    pl = cfg["canonical"]["plausibility"]
    assert pl["max_trade_quantity_mt"] == 1000000 and pl["max_trade_price_usd_mt"] == 10000 and pl["max_amount_usd"] == 1000000000


def test_the_l2_settings_are_frozen():
    l2 = load_yaml("quality.yaml")["linkage"]["l2"]
    assert l2["quantity_tolerance_mt"] == 1.0 and l2["accrual_window_days"] == 3 and l2["demurrage_l2b"] == "not_built"
    assert l2["pairing"] == "unique_by_deal_and_quantity_else_ordered_by_voyage_completion_date"


def test_the_line_level_repair_settings_are_frozen():
    ln = load_yaml("quality.yaml")["lines"]
    d, sc = ln["deal_id"], ln["scale"]
    assert d["sources_needed"] == 2 and d["profile_min_other_lines"] == 1 and d["confidence_two"] == 0.95 and d["confidence_three_or_more"] == 0.98
    assert sc["ratio_band"] == [0.2, 5.0] and sc["tolerance_rel"] == 0.01 and sc["sources_needed"] == 2 and sc["benchmark_band_rel"] == 0.5
    assert sc["confidence_two"] == 0.95 and sc["confidence_one"] == 0.5 and sc["confidence_none"] == 0.3


def test_the_recon_to_gl_trace_settings_are_frozen():
    r = load_yaml("pnl.yaml")["recon_to_gl"]
    assert r["dashboard_max_unexplained_share"] == 0.10 and r["offset_tolerance_rel"] == 0.01 and r["revenue_match_tolerance_rel"] == 0.25
    assert r["causes"][-1] == "unexplained" and "unbooked_purchase_cost" in r["causes"] and len(r["causes"]) == 11


def test_the_phase_3c_ablations_and_the_narrow_silent_failure_definition_are_frozen():
    """Log row 45: frozen before the new seeds 31-33 were scored. Both ablations were OFF until log row 46 switched them on after the acceptance rules were met."""
    ln = load_yaml("quality.yaml")["lines"]
    v2 = ln["deal_id"]["line_consistency"]
    assert v2["enabled"] is True and v2["quantity_tolerance_rel"] == 0.25      # default since log row 46 (acceptance met on 31-33)
    assert v2["acceptance"] == {"max_false_share_of_changes": 0.05, "min_right_repairs_share_of_v1": 0.90, "seeds": [31, 32, 33]}
    q = ln["scale"]["linked_quantity_second_source"]
    assert q["enabled"] is True and q["tolerance_rel"] == 0.001 and q["linked_sources"] == ["terminal", "invoice", "erp"] and q["confidence"] == 0.9
    assert q["acceptance"] == {"max_added_false_or_wrong_repairs": 0, "min_added_right_repairs": 1, "seeds": [31, 32, 33]}
    assert load_yaml("pnl.yaml")["silent_failure"]["narrow_flag_fields"] == [
        "deal_id", "quantity_mt", "price_usd_mt", "quantity", "amount", "contract_rate", "currency"]


def test_the_phase_3d_deal_level_scoring_is_frozen():
    """Log row 47: frozen before any deal-level error was computed."""
    p = load_yaml("pnl.yaml")
    d = p["phase3d"]["deal_level"]
    assert d["margin_per_tonne_tolerance_source"] == "bridge.residual_tolerance_usd_mt" and p["bridge"]["residual_tolerance_usd_mt"] == 0.25
    assert d["pnl_measure"] == "gross_margin_usd" and d["margin_measure"] == "margin_per_tonne"
    assert d["universe"] == "clean_world_deals_with_sale_quantity" and d["lost_deal_error"] == "absolute_clean_value"
    assert p["phase3d"]["clean_control_seeds"] == [11, 12, 13, 14, 20260101, 31, 32, 33]
    assert p["phase3d"]["fresh_seeds_if_a_definition_changes"] == [41, 42, 43]

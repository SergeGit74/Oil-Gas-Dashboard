"""Phase 4 item 4a: ERP accrual/reversal pairing and posting identity by content (config pnl.yaml erp_pairing, OFF by default). Hand-built frames."""
import datetime as dt

import pandas as pd

from deal_finance.pnl import erp_pairing
from deal_finance.pnl.deal_view import erp_lines
from deal_finance.settings import load_yaml


def row(sid, doc, day, dr_cr="D", amount=1000.0, desc="Freight accrual", deal="DL-1", gl="510200 Freight", cur="USD"):
    return {"source_id": sid, "document_no": doc, "deal_id": deal, "description": desc, "gl_account": gl, "currency": cur, "dr_cr": dr_cr, "amount": amount,
            "posting_date": dt.date(2026, 9, day), "recorded_at": dt.date(2026, 9, day), "dq_use": True, "vendor_customer": "V"}


def setup_function(_):
    erp_pairing.OVERRIDE = True


def teardown_function(_):
    erp_pairing.OVERRIDE = None


def test_the_switch_is_off_in_config_and_the_rules_are_frozen():
    """Log row 52: frozen before the fresh seeds 61-63 were generated."""
    c = load_yaml("pnl.yaml")["erp_pairing"]
    assert c["enabled"] is False and c["paired_descriptions"] == ["Freight accrual", "Storage", "Demurrage accrual", "Claim provision"]
    assert c["amount_tolerance_rel"] == 0.001 and c["amount_tolerance_usd"] == 1.0 and c["max_lag_days"] == 90 and c["identity"] == "document_no_and_content"
    assert c["acceptance"] == {"max_false_pair_share": 0.02, "max_clean_control_change": 0, "min_share_not_lower_in_worlds": "all", "seeds": [61, 62, 63]}


def test_a_number_pair_that_agrees_on_content_is_kept_and_a_reversal_without_its_suffix_is_paired_by_content():
    e = pd.DataFrame([row("a", "JE-1", 1), row("a-rev", "JE-1-REV", 5, "C"), row("b", "JE-2", 2, amount=500.0), row("b-r", "JE-9", 8, "C", 500.0)])
    by_number, by_content = erp_pairing.pairs(e)
    assert by_number == {"a-rev": "a"} and by_content == {"b-r": "b"}


def test_content_pairing_is_one_to_one_nearest_first_and_ignores_other_deals_amounts_and_the_lag_limit():
    e = pd.DataFrame([row("a1", "X1", 1), row("a2", "X2", 3), row("r1", "X3", 6, "C"), row("r2", "X4", 8, "C"),
                      row("o", "X5", 9, "C", amount=1000.0, deal="DL-2"), row("amt", "X6", 9, "C", amount=900.0), row("late", "X7", 29, "C")])
    _, by_content = erp_pairing.pairs(e)
    assert by_content == {"r1": "a2", "r2": "a1"}                      # nearest earlier accrual first; one to one; DL-2, 900 and the 120-day-late row stay unpaired


def test_erp_lines_drops_a_reversal_that_lost_its_suffix_and_its_accrual_only_with_the_switch_on():
    e = pd.DataFrame([row("a", "JE-1", 1, desc="Storage", gl="520100 Storage"), row("a-r", "JE-77", 5, "C", desc="Storage", gl="520100 Storage")])
    e["period"] = "2026-09"
    on = erp_lines(e, None, "2026-09-30")
    assert on.empty
    erp_pairing.OVERRIDE = False
    off = erp_lines(e, None, "2026-09-30")
    assert len(off) == 2 and abs(off["amount"].sum()) < 1e-9          # string rule: both rows counted, they net to zero

"""Checkpoint 2 end to end on a built world: ids, deals and names together. Bounds are the measured behaviour on this seed, written down
so a regression shows; they are not targets and say nothing about real data."""
import pytest

from deal_finance.evaluation.quality_eval_ids import evaluate_ids_deals_names
from deal_finance.quality.load import raw_checksum
from deal_finance.quality.run import run_quality


@pytest.fixture(scope="module")
def runs(built_no_scans):
    eng, _ = built_no_scans
    before = raw_checksum(eng.root)
    off = run_quality(eng.root, None, run_id="a")
    on = run_quality(eng.root, None, run_id="b", use_sequence=True)
    return eng, before, off, on


def test_the_raw_layer_is_untouched_and_corrected_ids_live_only_in_the_standardised_frame(runs):
    eng, before, off, _ = runs
    assert raw_checksum(eng.root) == before and off["summary"]["raw_unchanged"] is True
    ids_changed = [r for r in off["ledger"].rows if r["rule"] == "ids.group" and r["action"] in ("repair", "derive")]
    assert ids_changed
    for r in ids_changed[:50]:
        raw = off["raw"][r["table"]].set_index("source_id")[r["field"]]
        std = off["std"][r["table"]].set_index("source_id")[r["field"]]
        assert raw[r["source_id"]] == r["before"] and std[r["source_id"]] == r["after"]            # the raw id is still the damaged one


def test_a_ledger_row_for_an_id_repair_carries_candidates_runner_up_and_probability(runs):
    import json
    _, _, off, _ = runs
    for r in [x for x in off["ledger"].rows if x["rule"] == "ids.group"][:25]:
        ev = json.loads(r["evidence"])
        assert {"candidates", "runner_up", "probability", "support"} <= set(ev) and ev["probability"] >= 0.90


def test_the_ablation_switch_changes_the_result_and_the_headline_run_has_it_off(runs):
    _, _, off, on = runs
    assert off["summary"]["use_sequence"] is False and on["summary"]["use_sequence"] is True
    assert off["summary"]["stage_counts"]["ids"] != on["summary"]["stage_counts"]["ids"]


def test_a_second_run_gives_the_same_ids_and_ledger(runs, built_no_scans):
    eng, _, off, _ = runs
    again = run_quality(eng.root, None, run_id="a")
    assert again["ledger"].rows == off["ledger"].rows
    assert (again["std"]["ctrm_etrm_trades"]["trade_id"] == off["std"]["ctrm_etrm_trades"]["trade_id"]).all()


def test_measured_behaviour_on_this_world(runs):
    eng, _, off, _ = runs
    ev = evaluate_ids_deals_names(off, eng.root)
    ids, deals = ev["ids"], ev["deals"]
    assert ids["column:terminal_events.voyage_id"]["recall_exact"] >= 0.8                         # voyages: many rows per id
    assert ids["column:bank_statements.bank_txn_id"]["repaired_exact"] == 0                       # one row per movement: undetectable
    assert ids["false_repairs"]["on_undamaged_id_cells"] <= 6                                     # listed one by one in the report
    assert deals["false_repairs"]["on_undamaged_deal_cells"] == 0
    assert deals["bank_statements"]["repaired_exact"] == 0 and deals["erp_accounting"]["repaired_exact"] == 0     # wait for linkage
    for b in ids["calibration"].values():
        assert b["observed"] is None or b["observed"] >= 0.85                                    # stated 0.95+ should not be much worse
    assert ev["names"]["damaged_variants"]["error_rate_on_accepted"] == 0

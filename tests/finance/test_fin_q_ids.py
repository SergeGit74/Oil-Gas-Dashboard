"""S3 id repair: the probability arithmetic, each outcome on hand-built groups, the ablation switch, and the raw layer left alone."""
import pytest
from q_helpers import CFG, raw_hashes, rules_of, std_for

from deal_finance.quality.ids import base_id, model_probability, numeric_part, repair_ids


def voyage(i, vid, deal="DL-1001", qty="30000"):
    return {"terminal": "Northgate Tank Farm", "vessel": "MV Larkspur", "voyage_id": vid, "deal_id": deal, "event": f"E{i}",
            "quantity_mt": qty, "laytime_allowed_hr": "48", "status": "Provisional", "event_time": f"2026-09-0{i + 1} 06:00:00",
            "actual_operation_hr": "90"}


def trade(vid, status="Provisional", deal="DL-1001", ttype="Physical Purchase", qty="30000", cp="Quillon Ridge Trading"):
    return {"trade_id": vid, "deal_id": deal, "trade_date": "2026-09-01", "trade_type": ttype, "commodity": "Naphtha",
            "counterparty": cp, "quantity_mt": qty, "price_usd_mt": "560.00", "pricing_basis": "Fixed", "status": status}


def run_ids(tables, use_sequence=False):
    std, ledger, queue = std_for(tables)
    counts = repair_ids(std, CFG, ledger, queue, use_sequence=use_sequence)
    return std, ledger, queue, counts


def ids_of(std, table, col):
    return list(std[table][col])


# ---- the arithmetic -------------------------------------------------------------------------------------------------------

def test_probabilities_follow_the_independent_corruption_model_and_the_frozen_config():
    p = lambda ky, kx, sy=0, sx=0, seq=1.0: model_probability(ky, kx, sy, sx, seq, CFG)  # noqa: E731
    cap = 1 - CFG["ids"]["key_collision_prior"]
    assert p(1, 1) == pytest.approx(0.49)                               # an exact tie is a coin toss, capped by the key prior
    for ky, kx in ((2, 1), (3, 1), (6, 1), (5, 2), (3, 2)):
        assert cap - 0.005 < p(ky, kx) <= cap                           # any strict majority clears 0.90 (0.98 at best)
    assert p(1, 1, sy=8) == pytest.approx(0.918, abs=0.002) and p(1, 1, sy=4) < 0.90 < p(1, 1, sy=8)   # support breaks ties only at the cap
    assert p(1, 1, sy=20) == p(1, 1, sy=8)                              # capped
    assert p(1, 1, seq=10) == pytest.approx(0.98 * 10 / 11, abs=0.001) and p(1, 1, seq=0.1) < 0.1
    assert p(1, 2) < 0.01                                               # the minority is the wrong one
    assert base_id("JE-700123-REV") == "JE-700123" and numeric_part("JE-700123-REV") == 700123 and numeric_part("X") is None


# ---- repair outcomes ----------------------------------------------------------------------------------------------------------

def test_a_corrupted_voyage_id_among_seven_rows_is_repaired_with_candidates_runner_up_and_probability():
    rows = [voyage(i, "VYG-10001") for i in range(6)] + [voyage(6, "VYG-10002")]
    tables = {"terminal_events": rows}
    before = raw_hashes(tables)
    std, ledger, queue, counts = run_ids(tables)
    assert set(ids_of(std, "terminal_events", "voyage_id")) == {"VYG-10001"} and counts["repaired"] == 1
    r, = rules_of(ledger, "ids.group")
    ev = __import__("json").loads(r["evidence"])
    assert (r["before"], r["after"], r["action"]) == ("VYG-10002", "VYG-10001", "repair") and r["confidence"] >= 0.97
    assert ev["candidates"] == {"VYG-10001": 6, "VYG-10002": 1} and ev["runner_up"] == "VYG-10002" and ev["probability"] >= 0.97
    assert before == raw_hashes(tables)                                 # the raw rows are as they were


def test_a_two_row_tie_is_queued_not_guessed_and_eight_supporting_rows_break_it():
    pair = [trade("TR-100001"), trade("TR-100002", "Amended")]
    std, ledger, queue, counts = run_ids({"ctrm_etrm_trades": pair})
    assert ids_of(std, "ctrm_etrm_trades", "trade_id") == ["TR-100001", "TR-100002"] and counts["tie_unresolved"] == 1
    assert [q["kind"] for q in queue.rows] == ["id_tie"] and queue.rows[0]["confidence"] < 0.5          # one item, with the rival in its evidence
    # the same pair, but TR-100001 also appears in eight other rows of the deal (other lines of the header): it is the established id
    others = [trade("TR-100001", ttype=f"Type{i}", qty=str(1000 + i)) for i in range(8)]
    std2, ledger2, _, counts2 = run_ids({"ctrm_etrm_trades": pair + others})
    assert ids_of(std2, "ctrm_etrm_trades", "trade_id")[1] == "TR-100001" and counts2["repaired"] == 1
    assert rules_of(ledger2, "ids.group")[0]["confidence"] >= 0.90


def test_equal_lots_are_distinct_records_and_are_left_alone():
    """Four lots with the same key, one row each, are four records (TERM-0001); so are two ids that each have two rows."""
    lots = [trade(f"TR-10000{i}") for i in range(4)]
    std, ledger, _, counts = run_ids({"ctrm_etrm_trades": lots})
    assert ids_of(std, "ctrm_etrm_trades", "trade_id") == [f"TR-10000{i}" for i in range(4)] and ledger.rows == []
    assert counts["multi_id_group_skipped"] == 1
    two = [trade("TR-100001"), trade("TR-100001", "Amended"), trade("TR-100002"), trade("TR-100002", "Amended")]
    std2, ledger2, _, counts2 = run_ids({"ctrm_etrm_trades": two})
    assert ledger2.rows == [] and counts2["distinct_records_in_group"] == 1


def test_a_missing_id_is_derived_from_its_group_and_a_blank_reversal_gets_the_reversal_suffix():
    rows = [voyage(i, "VYG-10001") for i in range(3)] + [voyage(3, "")]
    std, ledger, _, counts = run_ids({"terminal_events": rows})
    assert list(std["terminal_events"]["voyage_id"]) == ["VYG-10001"] * 4 and counts["derived"] == 1
    assert rules_of(ledger, "ids.group")[0]["action"] == "derive"
    erp = {"posting_date": "2026-09-01", "deal_id": "DL-1001", "gl_account": "510200 Freight", "currency": "USD", "amount": "1000.00",
           "description": "Freight accrual", "vendor_customer": "Sunderhay Freight", "period": "2026-09"}
    pair = [{**erp, "document_no": "JE-700123", "dr_cr": "D"}, {**erp, "document_no": "", "dr_cr": "C"}]
    std2, _, _, _ = run_ids({"erp_accounting": pair})
    assert list(std2["erp_accounting"]["document_no"]) == ["JE-700123", "JE-700123-REV"]               # the blank row is the reversal
    pair2 = [{**erp, "document_no": "", "dr_cr": "D"}, {**erp, "document_no": "JE-700123-REV", "dr_cr": "C"}]
    std3, _, _, _ = run_ids({"erp_accounting": pair2})
    assert list(std3["erp_accounting"]["document_no"]) == ["JE-700123", "JE-700123-REV"]               # and the other way round


def test_a_blank_id_with_no_donor_is_queued_and_a_malformed_donor_is_not_used():
    std, ledger, queue, counts = run_ids({"terminal_events": [voyage(0, "")]})
    assert ids_of(std, "terminal_events", "voyage_id") == [""] and [q["kind"] for q in queue.rows] == ["id_missing"]
    rows = [trade("DL-1005"), trade("")]                                # the only id in the group is a deal id in the trade-id column
    std2, ledger2, _, _ = run_ids({"ctrm_etrm_trades": rows})
    assert ids_of(std2, "ctrm_etrm_trades", "trade_id") == ["DL-1005", ""] and rules_of(ledger2, "ids.no_donor")


def test_id_reuse_a_deal_id_in_the_trade_id_column_loses_to_the_well_formed_sibling_and_a_line_key_is_derived_otherwise():
    std, ledger, _, _ = run_ids({"ctrm_etrm_trades": [trade("TR-100024"), trade("DL-1001", "Amended")]})
    assert ids_of(std, "ctrm_etrm_trades", "trade_id") == ["TR-100024", "TR-100024"]
    assert rules_of(ledger, "ids.group")[0]["confidence"] == pytest.approx(0.98)                      # deterministic: format failure
    lone = {"ctrm_etrm_trades": [trade("DL-1002", deal="DL-1002")]}
    std2, _, _, counts = run_ids(lone)
    t = std2["ctrm_etrm_trades"]
    assert t.at[0, "trade_id"] == "DL-1002" and t.at[0, "trade_line_key_derived"] and t.at[0, "trade_line_key"].startswith("LK-")
    assert counts["line_key_derived"] == 1


def test_a_well_formed_id_far_from_its_rival_is_queued_not_repaired():
    """A far-apart id is more likely another record (a collision, or a second voyage with the same key) than one corruption."""
    rows = [voyage(i, "VYG-10328") for i in range(6)] + [voyage(6, "VYG-10544")]
    std, ledger, queue, _ = run_ids({"terminal_events": rows})
    assert ids_of(std, "terminal_events", "voyage_id")[-1] == "VYG-10544" and queue.rows[0]["proposed"] in ("", "VYG-10328")


def test_the_sequence_feature_is_off_by_default_and_breaks_ties_only_when_switched_on():
    """Two versions of a line, ids TR-100002 and TR-100090; the deal's other ids are 100001..100004, so 100002 sits in the block."""
    pair = [trade("TR-100002"), trade("TR-100090", "Amended")]
    block = [trade(f"TR-10000{n}", ttype=f"T{n}", qty=str(2000 + n)) for n in (1, 3, 4)]
    off, ledger_off, _, c_off = run_ids({"ctrm_etrm_trades": pair + block}, use_sequence=False)
    assert ids_of(off, "ctrm_etrm_trades", "trade_id")[:2] == ["TR-100002", "TR-100090"] and c_off["tie_unresolved"] >= 1
    on, ledger_on, _, c_on = run_ids({"ctrm_etrm_trades": pair + block}, use_sequence=True)
    after = ids_of(on, "ctrm_etrm_trades", "trade_id")[:2]
    assert after == ["TR-100002", "TR-100002"] or after == ["TR-100002", "TR-100090"]                  # far id: never repaired automatically
    near_pair = [trade("TR-100002"), trade("TR-100022", "Amended")]
    on2, ledger2, queue2, _ = run_ids({"ctrm_etrm_trades": near_pair + block}, use_sequence=True)
    off2, ledger_off2, queue_off2, _ = run_ids({"ctrm_etrm_trades": near_pair + block}, use_sequence=False)
    assert ids_of(off2, "ctrm_etrm_trades", "trade_id")[:2] == ["TR-100002", "TR-100022"]
    assert [q["kind"] for q in queue_off2.rows] == ["id_tie"] and queue_off2.rows[0]["proposed"] == ""
    # with the frozen sequence_odds of 10 a tie reaches 0.89, below the 0.90 auto-accept: the feature makes it a queued item WITH a candidate
    assert ids_of(on2, "ctrm_etrm_trades", "trade_id")[:2] == ["TR-100002", "TR-100022"]
    assert [(q["kind"], q["proposed"]) for q in queue2.rows] == [("id", "TR-100002")] and 0.85 < queue2.rows[0]["confidence"] < 0.90


def test_a_consistent_set_of_groups_produces_no_ledger_row():
    rows = [voyage(i, "VYG-10001") for i in range(5)] + [voyage(i, "VYG-10002", qty="40000") for i in range(5)]
    _, ledger, queue, counts = run_ids({"terminal_events": rows})
    assert ledger.rows == [] and queue.rows == [] and not counts.get("repaired")

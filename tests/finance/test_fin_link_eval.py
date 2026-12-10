"""The 3e scoring code, tested on tiny hand-built truths BEFORE any scoring run: a perfect linker, a useless one, a wrong one, one that damages a clean id."""
import datetime as dt

import pandas as pd
import pytest

from deal_finance.evaluation.link_eval import (Truth, day_of, diagnose_unlinked, findable_pairs, name_repetition, score_deal_ids, score_pairs,
                                               score_splits, score_veto, true_record_pairs)
from deal_finance.evaluation.veto_patterns import PATTERNS, classify_wrong_repair, inside_reach
from deal_finance.synthetic.truth import TruthWriter

TRUE = {("A1", "B1"), ("A2", "B2"), ("A3", "B3"), ("A4", "B4")}


def links(rows):
    return pd.DataFrame(rows, columns=["left_record", "right_record", "band", "p_used", "estimator"])


def test_a_perfect_linker_scores_one_on_precision_and_recall_with_the_counts_behind_the_rates():
    s = score_pairs(links([(a, b, "auto", 0.99, "EM") for a, b in sorted(TRUE)]), TRUE, TRUE)
    assert s["auto"] == {"n": 4, "true": 4, "precision": 1.0} and s["recall_auto"] == {"found": 4, "of": 4, "rate": 1.0}
    assert s["by_probability"]["p>=0.95"]["EM"] == {"n": 4, "true": 4, "precision": 1.0}


def test_a_useless_linker_finds_nothing_and_has_no_precision_to_report():
    s = score_pairs(links([]), TRUE, TRUE)
    assert s["auto"]["n"] == 0 and s["auto"]["precision"] is None and s["recall_auto"]["rate"] == 0.0 and s["by_probability"] == {}


def test_a_wrong_linker_has_zero_precision_and_a_mixed_one_is_counted_per_band_and_per_estimator():
    wrong = score_pairs(links([("A1", "B2", "auto", 0.97, "EM"), ("A2", "B1", "auto", 0.96, "EM")]), TRUE, TRUE)
    assert wrong["auto"] == {"n": 2, "true": 0, "precision": 0.0} and wrong["recall_auto"]["found"] == 0
    mixed = score_pairs(links([("A1", "B1", "auto", 0.97, "EM"), ("A2", "B9", "auto", 0.96, "fallback"), ("A3", "B3", "review", 0.7, "fallback"),
                               ("A4", "B8", "review", 0.2, "fallback")]), TRUE, TRUE)
    assert mixed["auto"]["precision"] == 0.5 and mixed["review"] == {"n": 2, "true": 1, "precision": 0.5}
    assert mixed["auto_review"] == {"n": 4, "true": 2, "precision": 0.5}
    assert mixed["recall_auto"]["found"] == 1 and mixed["recall_auto_review"]["found"] == 2
    bp = mixed["by_probability"]
    assert bp["p>=0.95"]["EM"]["n"] == 1 and bp["p>=0.95"]["fallback"]["n"] == 1 and bp["0.5<=p<0.95"]["fallback"] == {"n": 1, "true": 1, "precision": 1.0}
    assert bp["p<0.5"]["fallback"] == {"n": 1, "true": 0, "precision": 0.0}


def test_recall_counts_only_findable_pairs_and_a_pair_linked_twice_counts_once_with_its_best_band():
    findable = {("A1", "B1"), ("A2", "B2")}                                          # A3-B3 and A4-B4 are not in the candidate frames
    s = score_pairs(links([("A1", "B1", "review", 0.6, "EM"), ("A1", "B1", "auto", 0.99, "EM")]), TRUE, findable)
    assert s["auto"]["n"] == 1 and s["review"]["n"] == 0 and s["recall_auto"] == {"found": 1, "of": 2, "rate": 0.5} and s["true_pairs"] == 4


def test_split_shares_are_compared_with_the_truth_within_a_tolerance():
    s = score_splits([("P1", 0.6), ("P2", 0.41), ("P3", 1.0), ("P4", 0.5)], {"P1": 0.6, "P2": 0.4, "P3": 1.0})
    assert s == {"engine_split_parts": 3, "share_matches_truth": 2, "rate": 0.6667, "true_split_parts": 2}


# ---- reading a tiny truth store: as-of, the composed L4 truth and its coverage ----------------------------------------------------

L1_ = "invoice_settlement|INV-1-1|base|2026-09-01"
P1_ = "erp_accounting|JE-1|base:inv|2026-09-03"
B1_ = "bank_statements|B-1|base|2026-09-08"
L2_ = "invoice_settlement|INV-2-1|base|2026-09-02"          # a line with NO ERP posting


def member(lid, lt, uid, role, share=None):
    return {"link_id": lid, "link_type": lt, "uid": uid, "table": uid.split("|")[0], "role": role, "share": share, "deal_id": "DL-1001"}


@pytest.fixture
def tiny_truth(tmp_path):
    w = TruthWriter(tmp_path / "_truth")
    by_day = {
        dt.date(2026, 9, 1): ([member("L3|a", "L3", L1_, "invoice_line"), member("L4|b", "L4", L1_, "invoice_line", 1.0)], {L1_: {"file": "inv.csv", "row": 1}}),
        dt.date(2026, 9, 2): ([member("L4|c", "L4", L2_, "invoice_line", 1.0)], {L2_: {"file": "inv.csv", "row": 1}}),
        dt.date(2026, 9, 3): ([member("L3|a", "L3", P1_, "erp_invoice")], {P1_: {"file": "erp.csv", "row": 1}}),
        dt.date(2026, 9, 8): ([member("L4|b", "L4", B1_, "payment", 1.0), member("L4|c", "L4", "bank_statements|B-2|base|2026-09-08", "payment", 1.0)],
                              {B1_: {"file": "bank.csv", "row": 1}, "bank_statements|B-2|base|2026-09-08": {"file": "bank.csv", "row": 2}}),
    }
    for day, (members, loc) in by_day.items():
        w.write_drop(day, [], [], [], {}, [], {}, loc)
        w.write_links(day, members)
    return Truth(tmp_path)


R2R = {"invoice_settlement": {"2026-09-01/inv.csv:1": "INVL|INV-1|1", "2026-09-02/inv.csv:1": "INVL|INV-2|1"},
       "erp_accounting": {"2026-09-03/erp.csv:1": "ERP|JE-1"},
       "bank_statements": {"2026-09-08/bank.csv:1": "BANK|B-1", "2026-09-08/bank.csv:2": "BANK|B-2"}}


def test_the_truth_maps_uids_to_source_ids_and_the_l4_truth_is_composed_through_the_line_to_posting_truth(tiny_truth):
    assert day_of(L1_ + "#dupx1") == "2026-09-01" and tiny_truth.sid(L1_) == "2026-09-01/inv.csv:1"
    t = true_record_pairs(tiny_truth, R2R, "2026-09-30")
    assert t["L3"] == {("INVL|INV-1|1", "ERP|JE-1")}
    assert t["L4"] == {("BANK|B-1", "ERP|JE-1")}                                       # B-2 pays a line that has no ERP posting: it does not compose
    cov = t["l4_coverage"]
    assert cov == {"true_payment_line_pairs": 2, "line_has_an_erp_posting_asof": 1, "line_without_a_posting_asof": 1, "composed_record_pairs": 1, "rate": 0.5}
    assert t["l4_share"] == {"BANK|B-1": 1.0, "BANK|B-2": 1.0}


def test_scoring_is_as_of_a_pair_counts_only_if_both_rows_were_recorded_by_the_day(tiny_truth):
    early = true_record_pairs(tiny_truth, R2R, "2026-09-05")
    assert early["L3"] == {("INVL|INV-1|1", "ERP|JE-1")} and early["L4"] == set() and early["l4_coverage"]["true_payment_line_pairs"] == 0
    assert true_record_pairs(tiny_truth, R2R, "2026-09-02")["L3"] == set()               # the posting is recorded on the 3rd


def test_findable_pairs_need_both_records_in_the_engines_frames():
    true = {"L3": {("a", "b"), ("c", "d")}, "L4": set(), "L6": set(), "L1": set()}
    frames = {"lines": {"a", "c"}, "postings": {"b"}, "payments": set(), "settlements": set(), "trades": set(), "voyages": set()}
    assert findable_pairs(true, frames)["L3"] == {("a", "b")}


# ---- what the unexplained is ----------------------------------------------------------------------------------------------------------

def test_unexplained_records_get_the_first_cause_that_fits():
    rights_of = {"p_none": set(), "p_frame": {"x_missing"}, "p_split": {"x1"}, "p_amt": {"x2"}, "p_lag": {"x3"}, "p_taken": {"x4"}, "p_other": {"x5"}}
    left = {r: (1000, 100.0) for r in rights_of}
    left["p_split"], left["p_amt"] = (600, 100.0), (999, 100.0)
    right = {"x1": (1000, 95.0), "x2": (1000, 95.0), "x3": (1000, 60.0), "x4": (1000, 95.0), "x5": (1000, 95.0)}
    d = diagnose_unlinked(list(rights_of), rights_of, left, right, taken={"x4"}, band=(-7, 12), true_share={"p_split": 0.6})
    assert d["n"] == 7 and d["by_cause"] == {"no_true_counterpart_asof": 1, "counterpart_not_in_candidate_frame": 1, "split_part_not_recognised": 1,
                                             "amount_differs": 1, "counterpart_off_lag_band": 1, "counterpart_taken_by_another_link": 1, "other": 1}


# ---- the veto and the pattern rules (fixed before scoring) ------------------------------------------------------------------------------

REAL = {"INV-1", "INV-2", "INV-3"}


def test_the_pattern_rules_put_each_wrong_repair_in_exactly_one_bucket_in_the_documented_order():
    c = lambda before, written, clean, table="invoice_settlement": classify_wrong_repair(before, written, clean, table, REAL)  # noqa: E731
    assert c("DL-1029", "TR-100674", "TR-100672", "ctrm_etrm_trades") == "P4_id_replaced_by_deal_id"
    assert c("INV-1", "INV-2", "INV-1") == "P2_overwrote_a_correct_id"                  # the row was fine
    assert c("", "INV-2", "INV-1") == "P1_blank_filled_from_other"
    assert c("INV-9", "INV-77", "INV-1") == "P3_donor_damaged"                          # the written id is nobody's id
    assert c("", "INV-77", "INV-1") == "P3_donor_damaged"
    assert c("INV-9", "INV-2", "INV-1") == "other"                                      # a damaged id repaired onto another record's real id
    assert set(PATTERNS) == {"P4_id_replaced_by_deal_id", "P2_overwrote_a_correct_id", "P1_blank_filled_from_other", "P3_donor_damaged", "other"}
    assert inside_reach("invoice_settlement") and inside_reach("terminal_events") and inside_reach("ctrm_etrm_trades", "Physical Sale")
    assert not inside_reach("erp_accounting") and not inside_reach("ctrm_etrm_trades", "Freight") and not inside_reach("ctrm_etrm_trades", "Paper Hedge")


def d(table, outcome, written, clean, before="INV-9", state="CONFIRM", trade_type=None):
    return {"table": table, "trade_type": trade_type, "state": state, "outcome": outcome, "written": written, "clean": clean, "before": before, "real_ids": REAL}


def test_the_veto_score_counts_prevented_wrongly_vetoed_not_seen_and_the_reach_and_a_repair_that_damages_a_clean_id():
    s = score_veto([
        d("invoice_settlement", "applied", "INV-1", "INV-1"),                                       # applied, right
        d("invoice_settlement", "applied", "INV-2", "INV-1", before="INV-1"),                       # applied, wrong, damages a CLEAN id: P2, not seen
        d("terminal_events", "vetoed", "INV-2", "INV-1", before=""),                                # vetoed and the repair WAS wrong: prevented, P1
        d("terminal_events", "vetoed", "INV-1", "INV-1", state="VETO"),                             # vetoed but the repair was right: wrongly vetoed
        d("erp_accounting", "applied", "INV-77", "INV-1", state="NO EVIDENCE"),                     # OUTSIDE reach, wrong: P3
        d("ctrm_etrm_trades", "applied", "TR-5", "TR-6", before="TR-1", trade_type="Freight"),      # OUTSIDE reach (Freight)
        d("invoice_settlement", "strict_review", "INV-1", "INV-1", state="NO EVIDENCE"),
    ])
    ins, out = s["inside"], s["outside"]
    assert ins["counts"] == {"applied_right": 1, "applied_wrong_not_seen": 1, "vetoed_wrong_prevented": 1, "vetoed_right_wrongly": 1, "strict_review_right": 1}
    assert ins["wrong_by_pattern"]["P2_overwrote_a_correct_id"] == 1 and ins["wrong_by_pattern"]["P1_blank_filled_from_other"] == 1
    assert out["counts"] == {"applied_wrong_not_seen": 2} and out["wrong_by_pattern"]["P3_donor_damaged"] == 2


def test_deal_id_scoring_classifies_each_conflict_by_the_truth():
    s = score_deal_ids(derived=[("DL-1", "DL-1"), ("DL-2", "DL-3")],
                       conflicts=[{"own": "DL-1", "linked": "DL-2", "true": "DL-1", "link_right": False},
                                  {"own": "DL-1", "linked": "DL-2", "true": "DL-1", "link_right": True},
                                  {"own": "DL-9", "linked": "DL-1", "true": "DL-1", "planted_wrong_deal": True},
                                  {"own": "DL-9", "linked": "DL-1", "true": "DL-1"}, {"own": "DL-9", "linked": "DL-2", "true": "DL-1"}],
                       proposals=[("DL-1", "DL-1"), ("DL-2", "DL-1")])
    assert s["derived"] == {"n": 2, "right": 1, "rate": 0.5} and s["review_proposals"] == {"n": 2, "right": 1, "rate": 0.5}
    assert s["conflicts_flagged"] == {"n": 5, "by_truth": {"own_id_right_link_wrong": 1, "own_id_right_source_damaged": 1, "planted_wrong_deal": 1,
                                                           "own_id_damaged_link_right": 1, "both_differ_from_truth": 1}}


def test_name_repetition_counts_strings_that_return_on_another_day():
    r = name_repetition([("d1", "Acme"), ("d2", "Acme"), ("d1", "Beta"), ("d3", "Cora"), ("d3", "Cora")])
    assert r == {"items": 5, "distinct_strings": 3, "strings_on_two_or_more_days": 1, "items_of_those_strings": 2, "share_of_items": 0.4}


def test_scan_only_rows_are_counted_and_the_share_of_true_pairs_that_depends_on_them_is_the_uplift_ceiling(tmp_path):
    from deal_finance.evaluation.link_eval import scan_only_link_coverage
    w = TruthWriter(tmp_path / "_truth")
    scan_inv = "invoice_settlement|INV-9-1|base|2026-09-01"
    erp = "erp_accounting|JE-9|base:inv|2026-09-03"
    bank_scan = "bank_statements|B-9|base|2026-09-08"
    plain_inv, plain_erp = "invoice_settlement|INV-1-1|base|2026-09-01", "erp_accounting|JE-1|base:inv|2026-09-03"
    day1 = [member("L3|s", "L3", scan_inv, "invoice_line"), member("L3|p", "L3", plain_inv, "invoice_line"), member("L4|s", "L4", scan_inv, "invoice_line", 1.0)]
    day3 = [member("L3|s", "L3", erp, "erp_invoice"), member("L3|p", "L3", plain_erp, "erp_invoice")]
    day8 = [member("L4|s", "L4", bank_scan, "payment", 1.0)]
    w.write_drop(dt.date(2026, 9, 1), [], [], [], {}, [], {}, {scan_inv: {"scan": "inv_9.png"}, plain_inv: {"file": "inv.csv", "row": 1}})
    w.write_drop(dt.date(2026, 9, 3), [], [], [], {}, [], {}, {erp: {"file": "erp.csv", "row": 1}, plain_erp: {"file": "erp.csv", "row": 2}})
    w.write_drop(dt.date(2026, 9, 8), [], [], [], {}, [], {}, {bank_scan: {"scan": "bank_9.png"}})
    for day, m in ((dt.date(2026, 9, 1), day1), (dt.date(2026, 9, 3), day3), (dt.date(2026, 9, 8), day8)):
        w.write_links(day, m)
    r = scan_only_link_coverage(Truth(tmp_path))
    assert r["scan_only_rows"] == 2 and r["by_table"] == {"invoice_settlement": 1, "bank_statements": 1} and r["with_link_members"] == 2
    assert r["true_pairs_all_types"] == 3 and r["pairs_involving_a_scan_only_row"] == 2 and r["share_of_true_pairs"] == 0.6667
    assert r["counterpart_is_in_the_structured_files"] == 1                       # the scanned invoice's ERP posting is in the files; the scanned payment's line is a scan too
    assert r["by_link_type"] == {"L3": {"pairs": 2, "involving_a_scan": 1}, "L4": {"pairs": 1, "involving_a_scan": 1}}

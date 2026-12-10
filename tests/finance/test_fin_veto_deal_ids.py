"""Checkpoint 3d: the id veto (multiplicity evidence, frozen policy) and the deal ids derived from links (one hop, after linking)."""
import json

import pandas as pd
import pytest
from q_helpers import CFG, std_for

from deal_finance.linkage.deal_ids import derive_deal_ids
from deal_finance.linkage.engine import run_linkage
from deal_finance.linkage.veto import Veto, build_veto
from deal_finance.quality.ids import repair_ids
from deal_finance.quality.ledger import Ledger
from deal_finance.quality.review import ReviewQueue

FX = pd.DataFrame({"currency": "EUR", "valid_date": pd.date_range("2026-06-01", periods=400), "usd_per_unit": 1.2})


def inv(no, amount, date="2026-09-01", status="Open", deal="DL-1001", vendor="Acme Freight", line=1):
    return {"invoice_date": date, "invoice_no": no, "vendor": vendor, "deal_id": deal, "invoice_line": str(line), "service": "Freight",
            "quantity": "30000", "unit": "MT", "rate": "60.00", "amount_usd": f"{amount:.2f}", "contract_rate": "60.00", "payment_status": status}


def post(doc, amount, vendor="Acme Freight", deal="DL-1001", date="2026-09-03", ccy="USD", desc="Final freight invoice"):
    return {"posting_date": date, "document_no": doc, "deal_id": deal, "gl_account": "510200 Freight", "cost_center": "OPS01",
            "vendor_customer": vendor, "currency": ccy, "amount": f"{amount:.2f}", "dr_cr": "D", "period": date[:7], "description": desc}


def pay(txn, amount, party="Acme Freight", date="2026-09-08", deal="DL-1001", ccy="USD"):
    return {"value_date": date, "bank_txn_id": txn, "account": f"{ccy}-OPER", "currency": ccy, "debit_credit": "D", "amount": f"{amount:.2f}",
            "counterparty": party, "reference": "INV settlement", "deal_id": deal}


def settle(txn, amount, party="Buyer Co", date="2026-09-12", deal="DL-1001"):
    return {"value_date": date, "bank_txn_id": txn, "account": "USD-OPER", "currency": "USD", "debit_credit": "C", "amount": f"{amount:.2f}",
            "counterparty": party, "reference": "Deal settlement", "deal_id": deal}


def trade_row(tid, qty, price, party="Buyer Co", ttype="Physical Sale", deal="DL-1001", date="2026-09-01"):
    return {"trade_id": tid, "deal_id": deal, "trade_date": date, "trade_type": ttype, "commodity": "Naphtha", "counterparty": party,
            "quantity_mt": str(qty), "price_usd_mt": f"{price:.2f}", "pricing_basis": "Fixed", "status": "Settled"}


def run_ids(tables, mode="positive"):
    """repair_ids with the veto built from the same frames (before any repair); mode None = checkpoint 2."""
    std, _, _ = std_for(tables)
    veto = build_veto(std, CFG, FX, mode) if mode else None
    ledger, queue = Ledger("t"), ReviewQueue("t")
    counts = repair_ids(std, CFG, ledger, queue, veto=veto)
    return std, ledger, queue, counts


ORIG = [inv("INV-200500", 1000.00), inv("INV-200500", 1000.00, status="Paid")]     # the original, with its Paid update (2 rows)
DUP = [inv("INV-200504", 1000.00)]                                                  # same key, same day, another number, 1 row


def invoice_ids(std):
    return list(std["invoice_settlement"]["invoice_no"])


# ---- the veto's evidence ----------------------------------------------------------------------------------------------------------

def test_the_evidence_rule_veto_confirm_and_no_evidence_follow_the_frozen_definition():
    v = Veto({"t": {"k2": 2, "k1": 1, "k0": 0, "kn": None, "k3": 3}})
    assert v.evidence("t", "k2", {"a", "b"}, False) == ("VETO", 2, 2)
    assert v.evidence("t", "k3", {"a"}, True) == ("VETO", 3, 2)                       # a blank-id row counts as a potential record
    assert v.evidence("t", "k1", {"a", "b"}, False) == ("CONFIRM", 1, 2)
    assert v.evidence("t", "k0", {"a", "b"}, False) == ("NO EVIDENCE", 0, 2)
    assert v.evidence("t", "kn", {"a", "b"}, False)[0] == "NO EVIDENCE"               # no counterpart type
    assert v.evidence("t", "missing-key", {"a", "b"}, False)[0] == "NO EVIDENCE"      # a key never seen (a date unknown)
    assert v.evidence("t", "k2", {"a"}, False)[0] == "NO EVIDENCE"                    # one potential record: nothing to decide
    assert not v.strict and Veto({}, "strict").strict


def test_two_counterparts_veto_the_merge_keep_both_ids_and_flag_a_possible_duplicate_kept_as_two():
    std, ledger, queue, counts = run_ids({"invoice_settlement": ORIG + DUP, "erp_accounting": [post("JE-1", 1000.00), post("JE-2", 1000.00)]})
    assert invoice_ids(std) == ["INV-200500", "INV-200500", "INV-200504"] and counts["vetoed"] == 1
    veto_row, = [r for r in ledger.rows if r["rule"] == "ids.veto"]
    ev = json.loads(veto_row["evidence"])
    assert ev["veto_state"] == "VETO" and ev["counterparts"] == 2 and ev["potential_records"] == 2 and ev["proposed"] == "INV-200500"
    dup, = [r for r in ledger.rows if r["rule"] == "ids.possible_duplicate"]
    assert json.loads(dup["evidence"])["kept_as_two"] is True and "INV-200504" in json.loads(dup["evidence"])["numbers"]
    kinds = {q["kind"] for q in queue.rows}
    assert {"id_veto", "id_possible_duplicate"} <= kinds                       # (the two ERP postings with one key also tie: outside the veto's reach)


def test_one_counterpart_confirms_the_merge_and_it_is_still_flagged_as_a_possible_duplicate():
    std, ledger, queue, counts = run_ids({"invoice_settlement": ORIG + DUP, "erp_accounting": [post("JE-1", 1000.00)]})
    assert invoice_ids(std) == ["INV-200500"] * 3 and counts["repaired"] == 1 and counts["veto_confirm"] == 1
    rep, = [r for r in ledger.rows if r["rule"] == "ids.group"]
    assert json.loads(rep["evidence"])["veto_state"] == "CONFIRM" and rep["before"] == "INV-200504"          # the number as delivered is named
    dup, = [r for r in ledger.rows if r["rule"] == "ids.possible_duplicate"]
    assert json.loads(dup["evidence"])["kept_as_two"] is False


def test_no_visible_counterpart_leaves_the_checkpoint_2_behaviour_and_strict_mode_sends_it_to_review():
    tables = {"invoice_settlement": ORIG + DUP, "erp_accounting": []}
    std, ledger, _, counts = run_ids(tables, "positive")
    assert invoice_ids(std) == ["INV-200500"] * 3 and counts["veto_no_evidence"] == 1                      # as checkpoint 2
    std_s, ledger_s, queue_s, counts_s = run_ids(tables, "strict")
    assert invoice_ids(std_s) == ["INV-200500", "INV-200500", "INV-200504"] and counts_s["strict_review"] == 1
    assert [r["rule"] for r in ledger_s.rows if r["rule"].startswith("ids.")] == ["ids.strict_review"]
    assert "id" in {q["kind"] for q in queue_s.rows}
    # strict mode still repairs when the evidence CONFIRMS
    std_c, _, _, counts_c = run_ids({**tables, "erp_accounting": [post("JE-1", 1000.00)]}, "strict")
    assert invoice_ids(std_c) == ["INV-200500"] * 3 and counts_c["repaired"] == 1


def test_veto_off_is_exactly_the_checkpoint_2_behaviour():
    tables = {"invoice_settlement": ORIG + DUP, "erp_accounting": [post("JE-1", 1000.00), post("JE-2", 1000.00)]}
    std, ledger, _, counts = run_ids(tables, None)
    assert invoice_ids(std) == ["INV-200500"] * 3 and "vetoed" not in counts
    assert not [r for r in ledger.rows if r["rule"] in ("ids.veto", "ids.strict_review")]


def test_the_count_is_deal_aware_a_conflicting_counterpart_is_not_evidence_and_a_blank_deal_id_is_missing():
    conflicting = {"invoice_settlement": ORIG + DUP, "erp_accounting": [post("JE-1", 1000.00), post("JE-2", 1000.00, deal="DL-9999")]}
    std, _, _, counts = run_ids(conflicting)
    assert counts["veto_confirm"] == 1 and invoice_ids(std) == ["INV-200500"] * 3           # the other-deal posting does not count: c = 1
    blank = {"invoice_settlement": ORIG + DUP, "erp_accounting": [post("JE-1", 1000.00), post("JE-2", 1000.00, deal="")]}
    std2, _, _, counts2 = run_ids(blank)
    assert counts2["vetoed"] == 1 and invoice_ids(std2) == ["INV-200500", "INV-200500", "INV-200504"]    # missing counts as a counterpart


def test_erp_documents_are_outside_the_veto_reach_and_keep_the_checkpoint_2_behaviour():
    erp_rows = [{**post("JE-700123", 500.00, desc="Freight accrual"), "dr_cr": "D"}, {**post("JE-700123-REV", 500.00, desc="Freight accrual"), "dr_cr": "C"},
                {**post("JE-700123-REV", 500.00, desc="Freight accrual"), "dr_cr": "C"}, {**post("JE-700129", 500.00, desc="Freight accrual"), "dr_cr": "D"}]
    std, ledger, _, counts = run_ids({"erp_accounting": erp_rows})
    assert counts.get("vetoed", 0) == 0 and all(json.loads(r["evidence"]).get("veto_state") in (None, "NO EVIDENCE") for r in ledger.rows)


def test_the_original_ids_stay_in_the_raw_layer_and_the_ledger_under_the_veto():
    from q_helpers import raw_frame
    rows = ORIG + DUP
    raw = raw_frame("invoice_settlement", rows)
    before = list(raw["invoice_no"])
    _, ledger, _, _ = run_ids({"invoice_settlement": rows, "erp_accounting": [post("JE-1", 1000.00)]})
    assert list(raw["invoice_no"]) == before == ["INV-200500", "INV-200500", "INV-200504"]
    assert any(r["before"] == "INV-200504" for r in ledger.rows)


# ---- deal ids from links -----------------------------------------------------------------------------------------------------------

EST = {"DL-1001", "DL-1002"}


def linked(tables, est=EST):
    std, _, _ = std_for(tables)
    ledger, queue = Ledger("t"), ReviewQueue("t")
    res = run_linkage(std, CFG, ledger, queue, FX)
    return std, ledger, queue, res


def derive(tables, est=EST):
    std, ledger, queue, res = linked(tables)
    out = derive_deal_ids(std, CFG, res["links"], est, ledger, queue)
    return std, ledger, queue, res, out


def test_an_erp_posting_with_a_blank_deal_id_takes_the_deal_of_its_auto_linked_invoice_line_one_hop_from_the_original():
    std, ledger, queue, res, out = derive({"invoice_settlement": [inv("INV-1", 1000.00, deal="DL-1001")], "erp_accounting": [post("JE-1", 1000.00, deal="")]})
    assert list(std["erp_accounting"]["deal_id"]) == ["DL-1001"] and out["counts"]["L3_derived"] == 1
    row, = [r for r in ledger.rows if r["rule"] == "deals.link"]
    ev = json.loads(row["evidence"])
    assert (row["action"], row["before"], row["after"]) == ("derive", "", "DL-1001") and ev["one_hop_from_original_ids"] and ev["bands"] == ["auto"]


def test_a_payment_takes_the_unanimous_established_deal_of_its_postings_and_disagreement_derives_nothing():
    ok = derive({"erp_accounting": [post("JE-1", 400.00), post("JE-2", 600.00)], "bank_statements": [pay("B-1", 1000.00, deal="")]})
    assert list(ok[0]["bank_statements"]["deal_id"]) == ["DL-1001"] and ok[4]["counts"]["L4_derived"] == 1
    split = derive({"erp_accounting": [post("JE-1", 400.00, deal="DL-1001"), post("JE-2", 600.00, deal="DL-1002")],
                    "bank_statements": [pay("B-1", 1000.00, deal="")]})
    assert list(split[0]["bank_statements"]["deal_id"]) == [""] and split[4]["counts"]["L4_sources_disagree"] == 1
    assert "deal" in {q["kind"] for q in split[2].rows}


def test_a_settlement_takes_the_deal_of_its_trade_line():
    std, _, _, _, out = derive({"ctrm_etrm_trades": [trade_row("TR-1", 1000, 500.00, deal="DL-1002")],
                                "bank_statements": [settle("S-1", 500000.00, deal="")]})
    assert list(std["bank_statements"]["deal_id"]) == ["DL-1002"] and out["counts"]["L6_derived"] == 1


def test_an_established_deal_id_that_conflicts_with_the_link_is_flagged_and_never_changed():
    std, ledger, queue, _, out = derive({"invoice_settlement": [inv("INV-1", 1000.00, deal="DL-1001")],
                                         "erp_accounting": [post("JE-1", 1000.00, deal="DL-1002")]})
    assert list(std["erp_accounting"]["deal_id"]) == ["DL-1002"] and out["counts"]["L3_conflict_flagged"] == 1
    assert [r["rule"] for r in ledger.rows if r["rule"].startswith("deals.")] == ["deals.link_conflict"]
    assert not [r for r in ledger.rows if r["action"] == "derive"]


def test_a_derived_deal_id_is_never_the_source_of_another_derivation():
    """The line knows DL-1001; the posting is blank (it will derive from the line); the payment is blank too. The payment must NOT take the id
    the posting derives in the same pass: it stays unresolved (one hop, original ids only)."""
    tables = {"invoice_settlement": [inv("INV-1", 1000.00, deal="DL-1001")], "erp_accounting": [post("JE-1", 1000.00, deal="")],
              "bank_statements": [pay("B-1", 1000.00, deal="")]}
    std, _, _, _, out = derive(tables)
    assert list(std["erp_accounting"]["deal_id"]) == ["DL-1001"] and list(std["bank_statements"]["deal_id"]) == [""]
    assert out["counts"]["L3_derived"] == 1 and out["counts"]["L4_no_established_source"] == 1


def test_a_review_link_proposes_a_deal_id_and_changes_nothing():
    tables = {"invoice_settlement": [inv("INV-1", 900.00, deal="DL-1001")], "erp_accounting": [post("JE-1", 900.00, deal=""), post("JE-2", 900.00, deal="")]}
    std, _, queue, _, out = derive(tables)
    assert list(std["erp_accounting"]["deal_id"]) == ["", ""] and out["counts"].get("L3_review_proposed") == 1
    assert any(q["kind"] == "deal" and q["proposed"] == "DL-1001" for q in queue.rows)


def test_linking_is_identical_before_and_after_the_derived_ids_are_applied_and_the_inputs_are_not_touched_by_linking():
    tables = {"invoice_settlement": [inv("INV-1", 1000.00, deal="DL-1001"), inv("INV-2", 700.00, deal="DL-1002", vendor="Beta Agency")],
              "erp_accounting": [post("JE-1", 1000.00, deal=""), post("JE-2", 700.00, vendor="Beta Agency", deal="")],
              "bank_statements": [pay("B-1", 1000.00, deal=""), pay("B-2", 700.00, party="Beta Agency", deal="")]}
    std, _, _ = std_for(tables)
    h = {t: int(pd.util.hash_pandas_object(df.astype(str), index=False).sum()) for t, df in std.items()}
    res1 = run_linkage(std, CFG, Ledger("t"), ReviewQueue("t"), FX)
    assert h == {t: int(pd.util.hash_pandas_object(df.astype(str), index=False).sum()) for t, df in std.items()}     # linking wrote nothing
    out = derive_deal_ids(std, CFG, res1["links"], EST, Ledger("t"), ReviewQueue("t"))
    # the two postings derive from their lines; the two payments do NOT (their postings' ORIGINAL deal ids are blank: one hop only)
    assert out["counts"]["L3_derived"] == 2 and out["counts"]["L4_no_established_source"] == 2 and "L4_derived" not in out["counts"]
    res2 = run_linkage(std, CFG, Ledger("t"), ReviewQueue("t"), FX)
    pairs = lambda r: {(x.left_record, x.right_record) for x in r["links"].itertuples() if x.band == "auto"}  # noqa: E731
    assert pairs(res1) == pairs(res2) and len(pairs(res1)) >= 4


def test_fx_revaluation_rows_are_never_derived_and_the_unresolved_ones_are_listed():
    fx_rows = [{**post("JE-FX1", 12.34, vendor="", deal="", desc="FX revaluation")}, {**post("JE-FX2", 5.00, vendor="", deal="DL-1001", desc="FX revaluation")}]
    std, _, queue, _, out = derive({"erp_accounting": fx_rows})
    assert list(std["erp_accounting"]["deal_id"]) == ["", "DL-1001"] and out["counts"]["fx_rows"] == 2 and out["counts"]["fx_rows_unresolved"] == 1
    assert list(out["fx_unresolved"]["source_id"]) == [std["erp_accounting"].iloc[0]["source_id"]]
    assert "fx_unresolved_deal" in {q["kind"] for q in queue.rows}


def test_derivation_only_changes_deal_id_cells():
    tables = {"invoice_settlement": [inv("INV-1", 1000.00, deal="DL-1001")], "erp_accounting": [post("JE-1", 1000.00, deal="")]}
    std0, _, _ = std_for(tables)
    std, _, _, _, out = derive(tables)
    assert out["counts"]["L3_derived"] == 1
    for t in std:
        changed = [c for c in std[t].columns if not std[t][c].equals(std0[t][c])]
        assert changed == (["deal_id"] if t == "erp_accounting" else [])


def test_a_conflicting_deal_id_that_is_not_established_makes_the_link_review_so_it_proposes_and_derives_nothing():
    tables = {"invoice_settlement": [inv("INV-1", 1000.00, deal="DL-1001")], "erp_accounting": [post("JE-1", 1000.00, deal="DL-ZZZZ")]}
    std, _, queue, _, out = derive(tables)
    assert list(std["erp_accounting"]["deal_id"]) == ["DL-ZZZZ"] and out["counts"].get("L3_review_proposed") == 1 and "L3_derived" not in out["counts"]
    assert any(q["kind"] == "deal" and q["proposed"] == "DL-1001" for q in queue.rows)


# ---- on a real run ------------------------------------------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def veto_run(built_no_scans, tmp_path_factory):
    from deal_finance.quality.run import run_quality
    eng, _ = built_no_scans
    out = tmp_path_factory.mktemp("veto_out")
    res = run_quality(eng.root, out, run_id="v", stages=("names", "ids", "deals", "links", "link_deals"), veto="positive")
    return eng, res, out


def test_a_real_run_reports_the_veto_and_deal_id_stages_the_fx_reference_and_leaves_the_raw_layer_alone(veto_run):
    _, res, out = veto_run
    stages = [s["stage"] for s in res["manifest"]["stages"]]
    assert stages[3:9] == ["s3_names", "s3_veto_evidence", "s3_ids", "s3_deals", "s4_linkage", "s5_deal_ids"]
    assert all(s["seconds"] >= 0 and s["rows_out"] is not None for s in res["manifest"]["stages"])
    assert res["summary"]["raw_unchanged"] is True and res["summary"]["veto"] == "positive"
    assert res["summary"]["fx_reference"]["source"] == "default" and isinstance(res["summary"]["fx_reference"]["seed"], int)
    ids = res["summary"]["stage_counts"]["ids"]
    assert ids["veto_confirm"] + ids.get("veto_veto", 0) + ids.get("veto_no_evidence", 0) == ids.get("repaired", 0) + ids.get("derived", 0) + ids.get("vetoed", 0)
    assert (out / "run_manifest.json").exists()


def test_every_vetoed_group_keeps_its_ids_and_every_possible_duplicate_is_in_the_phase_5_view(veto_run):
    from deal_finance.quality.ids import possible_duplicates
    _, res, out = veto_run
    vetoes = [r for r in res["ledger"].rows if r["rule"] == "ids.veto"]
    std = {t: df.set_index("source_id") for t, df in res["std"].items()}
    for r in vetoes:
        assert std[r["table"]].at[r["source_id"], r["field"]] == r["before"]            # the id was NOT changed
        ev = json.loads(r["evidence"])
        assert ev["veto_state"] == "VETO" and ev["counterparts"] >= ev["potential_records"] >= 2
    view = possible_duplicates(res["ledger"])
    flags = [r for r in res["ledger"].rows if r["rule"] == "ids.possible_duplicate"]
    in_view = [r for r in flags if r["table"] in ("invoice_settlement", "ctrm_etrm_trades")]
    assert len(flags) > len(in_view)                      # the LEDGER flag is on every table (voyage ids and ERP documents too)
    assert len(view) == len(in_view) and set(view["table"]) <= {"invoice_settlement", "ctrm_etrm_trades"}      # the Phase 5 VIEW is restricted
    assert (out / "dq_possible_duplicates.parquet").exists() == (len(view) > 0)
    # the flag names the number as delivered: it is the ledger's `before`, and the raw frame still holds a value for that row
    for r in flags[:30]:
        assert r["before"] != "" and res["raw"][r["table"]].set_index("source_id").at[r["source_id"], r["field"]] != ""


def test_deal_ids_from_links_touch_only_blank_or_not_established_ids_and_name_the_link(veto_run):
    _, res, _ = veto_run
    derived = [r for r in res["ledger"].rows if r["rule"] == "deals.link"]
    assert derived and all(r["action"] == "derive" for r in derived)
    for r in derived:
        ev = json.loads(r["evidence"])
        assert ev["one_hop_from_original_ids"] and ev["bands"] == ["auto"] and ev["link_ids"]
        assert r["after"] != r["before"] and r["after"] != ""
    conflicts = [r for r in res["ledger"].rows if r["rule"] == "deals.link_conflict"]
    std = {t: df.set_index("source_id") for t, df in res["std"].items()}
    for r in conflicts:
        assert std[r["table"]].at[r["source_id"], "deal_id"] == r["before"]            # an established conflicting id is never changed
    assert res["summary"]["stage_counts"]["link_deals"]["fx_rows"] > 0


def test_with_the_veto_off_a_real_run_is_the_checkpoint_2_run_and_the_new_stages_do_not_change_it(built_no_scans, veto_run):
    from deal_finance.quality.run import run_quality
    eng, _ = built_no_scans
    base = run_quality(eng.root, None, run_id="b")
    off = run_quality(eng.root, None, run_id="b", veto=None)
    key = lambda r: (r["table"], r["source_id"], r["field"], r["rule"], r["action"], r["after"])  # noqa: E731
    assert [key(r) for r in base["ledger"].rows] == [key(r) for r in off["ledger"].rows]
    assert base["summary"]["veto"] is None and off["summary"]["veto"] is None        # the config default is "off" (log row 31)


def test_one_missing_event_time_does_not_make_a_whole_voyage_group_undated():
    """Regression (found by comparing the build with step 0): the group's earliest date ignores a missing time."""
    from deal_finance.linkage.veto import _first_date
    assert _first_date(pd.Series(["2026-09-05", "", "2026-09-03"])) == pd.Timestamp("2026-09-03").to_datetime64().astype("datetime64[D]").astype("int64")
    assert pd.isna(_first_date(pd.Series(["", ""])))


def test_the_phase_5_view_leaves_out_voyage_and_erp_flags_but_the_ledger_keeps_them():
    from deal_finance.quality.ids import possible_duplicates

    def voyage(i, vid):
        return {"terminal": "Northgate Tank Farm", "vessel": "MV Larkspur", "voyage_id": vid, "deal_id": "DL-1001", "event": f"E{i}", "quantity_mt": "30000",
                "laytime_allowed_hr": "48", "status": "Provisional", "event_time": f"2026-09-0{i + 1} 06:00:00", "actual_operation_hr": "90"}
    rows = [voyage(i, "VYG-10001") for i in range(6)] + [voyage(6, "VYG-10002")]
    std, _, _ = std_for({"terminal_events": rows})
    ledger, queue = Ledger("t"), ReviewQueue("t")
    repair_ids(std, CFG, ledger, queue)
    assert [r["rule"] for r in ledger.rows if r["rule"] == "ids.possible_duplicate"] == ["ids.possible_duplicate"]       # the ledger flag exists
    assert len(possible_duplicates(ledger)) == 0 and len(possible_duplicates(ledger, tables=("terminal_events",))) == 1   # the view is restricted


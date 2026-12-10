"""The planted duplicate invoice (DUP-0001: a second invoice number for the same lines) must not be silently merged by the id repair, and the
original ids must stay visible from the raw layer for the Phase 5 duplicate detector.

FINDING (2026-12-10, log row 26): checkpoint 2 merged an identical-key duplicate onto the original's number when the original had more
rows (its "Paid" update), even when the duplicate was dated days later. FIXED: the invoice date joined the invoice group key, so a duplicate
dated later is its own group (case C); and any repair that merges two WELL-FORMED, different ids writes an `ids.possible_duplicate` flag
naming both numbers (case B, the same-day identical-key duplicate that the key alone cannot tell from a damaged id). Cases B and C were strict
expected failures and are now plain acceptance tests.
"""
from q_helpers import CFG, std_for

from deal_finance.quality.ids import repair_ids
from deal_finance.quality.ledger import Ledger
from deal_finance.quality.review import ReviewQueue


def inv(no, amount, date, status="Open", deal="DL-1001"):
    return {"invoice_date": date, "invoice_no": no, "vendor": "Cobalt Strait Shipping", "deal_id": deal, "invoice_line": "1", "service": "Freight",
            "quantity": "30000", "unit": "MT", "rate": "60.00", "amount_usd": f"{amount:.2f}", "contract_rate": "60.00", "payment_status": status}


def run(rows):
    std, _, _ = std_for({"invoice_settlement": rows})
    ledger, queue = Ledger("t"), ReviewQueue("t")
    repair_ids(std, CFG, ledger, queue)
    return list(std["invoice_settlement"]["invoice_no"]), ledger, queue


ORIGINAL = [inv("INV-200500", 1824800.00, "2026-09-07"), inv("INV-200500", 1824800.00, "2026-09-07", "Paid")]


def test_a_the_shape_of_the_generated_duplicate_is_not_merged():
    """Rate varied by 0.1%: a different amount, a different group, the dup keeps its own number and no id rule touches it."""
    ids, ledger, queue = run(ORIGINAL + [inv("INV-200504", 1826392.00, "2026-09-10")])
    assert ids == ["INV-200500", "INV-200500", "INV-200504"] and ledger.rows == [] and queue.rows == []


def test_d_two_invoices_with_one_row_each_dated_apart_are_two_records_and_the_same_day_pair_is_a_flagged_tie():
    ids, ledger, queue = run([inv("INV-200500", 1824800.00, "2026-09-07"), inv("INV-200504", 1824800.00, "2026-09-10")])
    assert ids == ["INV-200500", "INV-200504"] and ledger.rows == [] and queue.rows == []          # the date separates them: no group, no rule
    ids2, ledger2, queue2 = run([inv("INV-200500", 1824800.00, "2026-09-07"), inv("INV-200504", 1824800.00, "2026-09-07")])
    assert ids2 == ["INV-200500", "INV-200504"]                                                      # same day, same key: a tie, never merged
    assert [r["rule"] for r in ledger2.rows] == ["ids.tie"] and [q["kind"] for q in queue2.rows] == ["id_tie"]


def test_c_a_duplicate_dated_later_with_an_identical_key_stays_a_separate_record():
    ids, ledger, queue = run(ORIGINAL + [inv("INV-200504", 1824800.00, "2026-09-10")])
    assert ids == ["INV-200500", "INV-200500", "INV-200504"] and ledger.rows == [] and queue.rows == []


def test_b_a_same_day_identical_key_duplicate_is_never_merged_silently():
    """The key alone cannot tell it from a damaged id, so the repair may stand, but it is FLAGGED with both numbers, visible to Phase 5."""
    ids, ledger, queue = run(ORIGINAL + [inv("INV-200504", 1824800.00, "2026-09-07")])
    merged = ids[-1] == "INV-200500"
    flags = [r for r in ledger.rows if r["rule"] == "ids.possible_duplicate"]
    assert (not merged) or flags
    assert flags and json_numbers(flags[0]) == ["INV-200500", "INV-200504"]
    assert [q["kind"] for q in queue.rows if q["kind"] == "id_possible_duplicate"] == ["id_possible_duplicate"]
    from deal_finance.quality.ids import possible_duplicates
    view = possible_duplicates(ledger)
    assert list(view["numbers"]) == ["INV-200500 / INV-200504"] and list(view["number_as_delivered"]) == ["INV-200504"] and not view["kept_as_two"].any()


def json_numbers(row):
    import json
    return json.loads(row["evidence"])["numbers"]


def test_the_original_ids_stay_visible_from_the_raw_layer_and_the_ledger_after_a_repair():
    """For Phase 5: whatever the repair does to the standardised frame, the raw frame still holds the number as delivered and the ledger row
    names the number it replaced."""
    rows = ORIGINAL + [inv("INV-200504", 1824800.00, "2026-09-10")]
    std, ledger, queue = std_for({"invoice_settlement": rows})
    from q_helpers import raw_frame
    raw = raw_frame("invoice_settlement", rows)
    before = list(raw["invoice_no"])
    repair_ids(std, CFG, ledger, queue)
    assert list(raw["invoice_no"]) == before == ["INV-200500", "INV-200500", "INV-200504"]       # the raw frame is untouched
    merged = [r for r in ledger.rows if r["rule"] == "ids.group"]
    assert all(r["before"] in before for r in merged)                                            # each repair names the number it replaced


def test_on_a_real_run_every_id_repair_can_be_traced_to_the_number_as_delivered(built_no_scans):
    from deal_finance.quality.run import run_quality
    eng, _ = built_no_scans
    res = run_quality(eng.root, None, run_id="dup")
    s1 = {(r["table"], r["source_id"], r["field"]): r["before"] for r in res["ledger"].rows if r["action"] == "standardise"}
    repairs = [r for r in res["ledger"].rows if r["rule"] == "ids.group" and r["action"] in ("repair", "derive")]
    assert len(repairs) > 20
    for r in repairs:
        raw_val = res["raw"][r["table"]].set_index("source_id").at[r["source_id"], r["field"]]
        delivered = s1.get((r["table"], r["source_id"], r["field"]), r["before"])
        assert raw_val == delivered, (r["table"], r["source_id"], raw_val, delivered)

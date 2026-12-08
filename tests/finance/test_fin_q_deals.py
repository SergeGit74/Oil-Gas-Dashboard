"""S3b deal resolution: a repair needs the row to fit the deal's profile; a new deal is never repaired onto its neighbour."""
import json

import pytest
from q_helpers import CFG, rules_of, std_for

from deal_finance.quality.deals import Profiles, resolve_deals, row_facts

PARTIES = ["Quillon Ridge Trading", "Halvorsen Basin Energy", "Tamarind Strait Petroleum"]


def trade(deal, i, cp, commodity, qty, date, status="Provisional", ttype="Physical Purchase"):
    return {"trade_id": f"TR-{100000 + i}", "deal_id": deal, "trade_date": date, "trade_type": ttype, "commodity": commodity,
            "counterparty": cp, "quantity_mt": str(qty), "price_usd_mt": "500.00", "pricing_basis": "Fixed", "status": status}


def established(deal, cp, commodity, qty, date, start=1):
    """Four trade rows (two lots, two versions each): enough rows for `established_min_rows`."""
    return [trade(deal, start + n, cp, commodity, qty, date, "Provisional" if n % 2 == 0 else "Amended") for n in range(4)]


def base_rows():
    return (established("DL-1005", PARTIES[0], "Naphtha", 30000, "2026-09-01", 1) +
            established("DL-1020", PARTIES[1], "Jet A1", 45000, "2026-09-03", 10))


def run(trades, extra=None):
    tables = {"ctrm_etrm_trades": trades}
    tables.update(extra or {})
    std, ledger, queue = std_for(tables)
    counts = resolve_deals(std, CFG, ledger, queue)
    return std, ledger, queue, counts


def deal_col(std, table="ctrm_etrm_trades"):
    return list(std[table]["deal_id"])


def test_a_blank_deal_id_is_derived_when_the_row_fits_exactly_one_deals_profile():
    row = trade("", 50, PARTIES[0], "Naphtha", 30000, "2026-09-01")
    std, ledger, queue, counts = run(base_rows() + [row])
    assert deal_col(std)[-1] == "DL-1005" and counts["derived"] == 1
    r, = rules_of(ledger, "deals.profile")
    ev = json.loads(r["evidence"])
    assert (r["before"], r["after"], r["action"]) == ("", "DL-1005", "derive") and ev["top"][0] == {"deal": "DL-1005", "fields": 4}
    assert ev["top"][1]["fields"] < 4                                      # the runner-up fits worse


def test_a_corrupted_deal_id_next_to_an_established_one_is_repaired_only_with_a_matching_profile():
    row = trade("DL-1055", 50, PARTIES[0], "Naphtha", 30000, "2026-09-01")               # one edit from DL-1005, profile fits it
    std, ledger, _, counts = run(base_rows() + [row])
    assert deal_col(std)[-1] == "DL-1005" and counts["repaired"] == 1
    off = trade("DL-1055", 51, PARTIES[2], "Fuel Oil 180", 12000, "2026-09-12")           # same one-edit neighbour, profile disagrees
    std2, ledger2, queue2, counts2 = run(base_rows() + [off])
    assert deal_col(std2)[-1] == "DL-1055" and counts2.get("repaired", 0) == 0 and rules_of(ledger2, "deals.profile") == []


def test_a_genuinely_new_deal_numbered_next_to_an_existing_one_is_not_repaired_onto_its_neighbour():
    """The user's case: DL-1006 is new (two rows, fewer than established_min_rows) and sits next to the established DL-1005, but its
    counterparty, commodity, quantity and dates all disagree with DL-1005's profile. Repairing it would be a false repair."""
    new = [trade("DL-1006", 60, PARTIES[2], "Diesel 10ppm", 22000, "2026-09-20", "Provisional"),
           trade("DL-1006", 61, PARTIES[2], "Diesel 10ppm", 22000, "2026-09-20", "Provisional", "Physical Sale")]
    std, ledger, queue, counts = run(base_rows() + new)
    assert deal_col(std)[-2:] == ["DL-1006", "DL-1006"]
    assert rules_of(ledger, "deals.profile") == [] and counts["new_deal_left_alone"] == 2 and queue.rows == []
    one = [trade("DL-1006", 62, PARTIES[2], "Diesel 10ppm", 22000, "2026-09-20")]            # a lone row of a new deal: still not repaired
    std2, ledger2, queue2, _ = run(base_rows() + one)
    assert deal_col(std2)[-1] == "DL-1006" and rules_of(ledger2, "deals.profile") == []
    assert [q["kind"] for q in queue2.rows] == ["deal"]                                       # it is queued for a person, not changed


def test_a_new_deal_that_agrees_on_only_two_fields_is_not_repaired_either():
    two = trade("DL-1006", 70, PARTIES[0], "Naphtha", 22000, "2027-01-15")               # same party and commodity, other quantity; date beyond the 90-day window
    std, ledger, _, _ = run(base_rows() + [two])
    assert deal_col(std)[-1] == "DL-1006" and rules_of(ledger, "deals.profile") == []


def test_an_established_deal_id_that_does_not_fit_the_row_is_flagged_with_a_proposal_never_changed():
    """A row booked on DL-1005 that fits DL-1020 is either a wrong id or a cost reallocation (a planted anomaly): not ours to repair."""
    wrong = trade("DL-1005", 80, PARTIES[1], "Jet A1", 45000, "2026-09-03")
    std, ledger, queue, counts = run(base_rows() + [wrong])
    assert deal_col(std)[-1] == "DL-1005" and counts["conflict_flagged"] == 1 and counts.get("repaired", 0) == 0
    r, = rules_of(ledger, "deals.conflict")
    assert r["action"] == "flag" and json.loads(r["evidence"])["proposed"] == "DL-1020"
    assert [(q["kind"], q["proposed"]) for q in queue.rows] == [("deal", "DL-1020")]
    assert json.loads(r["evidence"])["reason"].startswith("an established deal id whose profile")


def test_rows_that_need_linked_amounts_are_deferred_not_guessed():
    bank = {"value_date": "2026-09-09", "bank_txn_id": "BNK-900001", "account": "USD-OPER", "currency": "USD", "amount": "5.00",
            "counterparty": "Quillon Ridge Trading", "deal_id": ""}
    std, ledger, queue, counts = run(base_rows(), {"bank_statements": [bank]})
    assert counts["deferred_to_linkage"] == 1 and std["bank_statements"].at[0, "deal_id"] == ""
    assert rules_of(ledger, "deals.deferred")[0]["action"] == "flag"


def test_the_profile_is_built_only_from_established_deals_and_facts_ignore_blanks():
    std, _, _ = std_for({"ctrm_etrm_trades": base_rows() + [trade("DL-1006", 90, PARTIES[2], "Diesel 10ppm", 1, "2026-09-20")]})
    prof = Profiles(std, CFG)
    assert prof.established == {"DL-1005", "DL-1020"} and "DL-1006" not in prof.p
    assert row_facts("ctrm_etrm_trades", std["ctrm_etrm_trades"].iloc[0])["party"] == PARTIES[0]
    assert prof.agree("DL-1005", {"party": PARTIES[0], "commodity": "Naphtha", "quantity": 30000.0}) == (3, 3)
    assert prof.agree("DL-1005", {"party": PARTIES[0]}, own=True) == (1, 1)                 # three other rows still say so
    assert prof.agree("DL-1005", {"commodity": "Naphtha", "party": "X"}, own=True)[0] == 1
    assert prof.agree("DL-1005", {"party": PARTIES[1]}) == (0, 1) and prof.agree("DL-9999", {"party": PARTIES[0]}) == (0, 1)


@pytest.mark.parametrize("trades", [base_rows()])
def test_consistent_data_produces_no_ledger_row(trades):
    _, ledger, queue, counts = run(trades)
    assert ledger.rows == [] and queue.rows == [] and not counts.get("repaired")


def _combined(baseline_rows, batch_rows):
    """Two drops, standardised separately and stacked as the store holds them: the baseline, then a later daily batch."""
    import datetime as dt

    import pandas as pd
    from q_helpers import raw_frame

    from deal_finance.quality.ledger import Ledger
    from deal_finance.quality.review import ReviewQueue
    from deal_finance.quality.standardise import standardise_table
    from deal_finance.schemas.sources import SOURCE_CONTRACTS
    ledger, queue = Ledger("t"), ReviewQueue("t")
    t = "ctrm_etrm_trades"
    parts = [standardise_table(t, raw_frame(t, rows, drop=d), CFG, ledger, queue)
             for rows, d in ((baseline_rows, dt.date(2026, 9, 10)), (batch_rows, dt.date(2026, 9, 24)))]
    std = {t: pd.concat(parts, ignore_index=True)}
    for other in SOURCE_CONTRACTS:
        if other != t:
            std[other] = standardise_table(other, raw_frame(other, []), CFG, ledger, queue)
    return std, ledger, queue


def test_in_the_daily_batch_a_new_deal_next_to_an_established_one_is_not_repaired_but_a_real_typo_is():
    """The false-repair case in the batch setting: DL-1006 appears for the first time in the day's drop, one number from the established
    DL-1005, with a different counterparty, commodity, quantity and dates. It must keep its id. A genuine one-digit typo of DL-1005, whose
    profile fits, in the same batch is repaired."""
    new_deal = [trade("DL-1006", 60, PARTIES[2], "Diesel 10ppm", 22000, "2026-09-24"),
                trade("DL-1006", 61, PARTIES[2], "Diesel 10ppm", 22000, "2026-09-24", "Provisional", "Physical Sale")]
    typo = [trade("DL-1055", 62, PARTIES[0], "Naphtha", 30000, "2026-09-02")]
    std, ledger, queue = _combined(base_rows(), new_deal + typo)
    counts = resolve_deals(std, CFG, ledger, queue)
    col = list(std["ctrm_etrm_trades"]["deal_id"])
    assert col[-3:-1] == ["DL-1006", "DL-1006"], "a new deal was repaired onto its neighbour (a false repair)"
    assert col[-1] == "DL-1005" and counts["repaired"] == 1
    assert [r["before"] for r in rules_of(ledger, "deals.profile")] == ["DL-1055"]

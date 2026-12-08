"""S1: formats only. A clean row produces no ledger row; nothing is inferred from another field."""
import pytest
from q_helpers import CFG, s1

from deal_finance.quality.standardise import cell_text


def bank_row(**over):
    row = {"value_date": "2026-09-09", "bank_txn_id": "BNK-900123", "account": "EUR-OPER", "currency": "EUR", "debit_credit": "D",
           "amount": "412345.67", "counterparty": "Sunderhay Freight", "reference": "INV settlement", "deal_id": "DL-1042"}
    row.update(over)
    return row


def test_a_clean_row_produces_no_ledger_row_and_typed_values():
    std, ledger, queue = s1("bank_statements", [bank_row()])
    assert ledger.rows == [] and queue.rows == []
    r = std.iloc[0]
    assert r["value_date"].isoformat() == "2026-09-09" and r["amount"] == 412345.67 and r["deal_id"] == "DL-1042"
    assert std["amount"].dtype == "float64" and r["dq_use"] and r["dq_flags"] == ""


def test_formats_are_standardised_and_each_change_has_a_ledger_row_with_before_and_after():
    std, ledger, _ = s1("bank_statements", [bank_row(value_date="09 Sep 2026", amount="1,234.50", deal_id="dl-1042",
                                                      counterparty="  Sunderhay   Freight ")])
    r = std.iloc[0]
    assert r["value_date"].isoformat() == "2026-09-09" and r["amount"] == 1234.5 and r["deal_id"] == "DL-1042"
    assert r["counterparty"] == "Sunderhay Freight"
    by_field = {x["field"]: x for x in ledger.rows}
    assert by_field["value_date"]["before"] == "09 Sep 2026" and by_field["value_date"]["after"] == "2026-09-09"
    assert by_field["amount"]["before"] == "1,234.50" and by_field["amount"]["after"] == "1234.5"
    assert by_field["deal_id"]["before"] == "dl-1042" and by_field["deal_id"]["after"] == "DL-1042"
    assert by_field["counterparty"]["rule"] == "std.text"
    assert {x["action"] for x in ledger.rows} == {"standardise"} and all(x["confidence"] == 1.0 for x in ledger.rows)


def test_account_and_currency_are_never_derived_from_each_other_in_s1():
    """The user's rule: a mismatch is resolved in S2 from the counterparty's billing currency and linked records."""
    std, ledger, _ = s1("bank_statements", [bank_row(account="USD-OPER", currency="EUR"), bank_row(account="EUR-OPER", currency="")])
    assert list(std["account"]) == ["USD-OPER", "EUR-OPER"] and list(std["currency"]) == ["EUR", ""]
    assert ledger.rows == []


def test_ambiguous_and_unparseable_values_are_flagged_queued_and_left_empty():
    std, ledger, queue = s1("bank_statements", [bank_row(amount="1,234", value_date="31/02/2026")])
    assert std.iloc[0]["amount"] != std.iloc[0]["amount"] and std.iloc[0]["value_date"] is None
    assert {x["action"] for x in ledger.rows} == {"flag"} and len(queue.rows) == 2
    assert "amount:ambiguous" in std.iloc[0]["dq_flags"] and "value_date:unparseable" in std.iloc[0]["dq_flags"]


def test_an_id_with_the_wrong_prefix_is_flagged_not_repaired():
    std, ledger, _ = s1("ctrm_etrm_trades", [{"trade_id": "DL-1005", "deal_id": "DL-1005", "trade_date": "2026-09-09"}])
    assert std.iloc[0]["trade_id"] == "DL-1005" and "trade_id:id_format" in std.iloc[0]["dq_flags"]
    assert [x["rule"] for x in ledger.rows] == ["std.id_format"] and ledger.rows[0]["action"] == "flag"


def test_zero_padding_is_repaired_only_when_the_column_has_a_trusted_width():
    rows = [{"deal_id": f"DL-{1000 + i}", "trade_id": f"TR-{100000 + i}"} for i in range(CFG["id_min_group"])]
    std, ledger, _ = s1("ctrm_etrm_trades", rows + [{"deal_id": "DL-01005", "trade_id": "TR-100999"}])
    assert std.iloc[-1]["deal_id"] == "DL-1005" and [x["evidence"] for x in ledger.rows] == ['{"applied": ["zero_padding"]}']
    few, ledger2, _ = s1("ctrm_etrm_trades", [{"deal_id": "DL-01005", "trade_id": "TR-100999"}])
    assert few.iloc[0]["deal_id"] == "DL-01005" and ledger2.rows == []          # width unknown: left alone


def test_cell_text_is_the_ledger_form_of_every_type():
    import datetime as dt
    assert cell_text(dt.date(2026, 9, 9)) == "2026-09-09" and cell_text(15.5) == "15.5" and cell_text(None) == ""
    assert cell_text(float("nan")) == "" and cell_text(dt.datetime(2026, 9, 9, 8, 30)) == "2026-09-09 08:30:00"
    assert cell_text(465000.0) == "465000" and cell_text("x") == "x"


@pytest.mark.parametrize("table", ["ctrm_etrm_trades", "erp_accounting", "invoice_settlement", "bank_statements", "terminal_events",
                                   "price_feeds"])
def test_every_table_standardises_an_empty_input(table):
    std, ledger, queue = s1(table, [])
    assert len(std) == 0 and ledger.rows == [] and "dq_use" in std.columns

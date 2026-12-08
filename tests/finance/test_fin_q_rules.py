"""S2 rules, one at a time, on hand-built frames with known answers."""
import datetime as dt

from q_helpers import CFG, ctx_for, rules_of

from deal_finance.quality import rules


def trade(i, **over):
    row = {"trade_id": f"TR-{100000 + i}", "deal_id": f"DL-{1000 + i}", "trade_date": "2026-09-01", "trade_type": "Physical Sale",
           "commodity": "Naphtha", "counterparty": "Quillon Ridge Trading", "quantity_mt": "40000", "price_usd_mt": "560.00",
           "pricing_basis": "Fixed", "pricing_start": "2026-09-01", "pricing_end": "2026-09-01", "incoterm": "FOB",
           "laytime_hours": "48", "status": "Confirmed"}
    row.update(over)
    return row


def value(c, table, idx, col):
    return c.std[table].at[idx, col]


# ---- duplicates -----------------------------------------------------------------------------------------------------------

def test_exact_and_near_duplicates_are_flagged_not_used_and_distinct_rows_are_kept():
    rows = [trade(1), trade(1), trade(2), trade(2, counterparty="QUILLON RIDGE TRADING"), trade(3, quantity_mt="40001")]
    c, ledger, _ = ctx_for({"ctrm_etrm_trades": rows})
    rules.rule_dedupe(c)
    df = c.std["ctrm_etrm_trades"]
    assert list(df["dq_use"]) == [True, False, True, False, True]
    assert df.at[1, "dq_dup_of"] == df.at[0, "row_key"]
    assert [r["rule"] for r in ledger.rows] == ["dedupe.exact", "dedupe.near"] and {r["action"] for r in ledger.rows} == {"flag"}


def test_identical_rows_in_different_drops_are_not_duplicates():
    from q_helpers import raw_frame
    from deal_finance.quality.ledger import Ledger
    from deal_finance.quality.review import ReviewQueue
    from deal_finance.quality.standardise import standardise_table
    import pandas as pd
    a = raw_frame("ctrm_etrm_trades", [trade(1)], dt.date(2026, 9, 10))
    b = raw_frame("ctrm_etrm_trades", [trade(1)], dt.date(2026, 9, 11))
    b["source_id"], b["row_key"] = "other", "other"
    ledger, queue = Ledger("t"), ReviewQueue("t")
    std = {"ctrm_etrm_trades": standardise_table("ctrm_etrm_trades", pd.concat([a, b], ignore_index=True), CFG, ledger, queue)}
    c = rules.Ctx(std, CFG, ledger, queue)
    rules.rule_dedupe(c)
    assert list(std["ctrm_etrm_trades"]["dq_use"]) == [True, True]


# ---- units, benchmark, period, precision, window ------------------------------------------------------------------------------

def price(day, bench="Argus Gasoil", product="Diesel 10ppm", unit="USD/MT", px="610.00", curve="M+0", **over):
    row = {"timestamp": day, "benchmark": bench, "product": product, "price_usd_bbl_or_mt": px, "currency": "USD", "unit": unit,
           "source": "Argus", "assessment_type": "Official", "curve_month": curve, "quality_flag": "OK"}
    row.update(over)
    return row


def test_price_unit_follows_the_benchmarks_native_unit_and_the_value_is_left_alone():
    c, ledger, _ = ctx_for({"price_feeds": [price("2026-09-01", unit="USD/BBL"), price("2026-09-02"),
                                            price("2026-09-03", bench="Brent", product="Crude Oil", unit="USD/MT", px="75.00"),
                                            price("2026-09-04", bench="Brent", product="Crude Oil", unit="USD/BBL", px="75.50")]})
    rules.rule_price_unit(c)
    df = c.std["price_feeds"]
    assert list(df["unit"]) == ["USD/MT", "USD/MT", "USD/BBL", "USD/BBL"] and list(df["price_usd_bbl_or_mt"]) == [610, 610, 75, 75.5]
    assert len(rules_of(ledger, "rule.unit_price")) == 2


def test_invoice_unit_follows_the_majority_for_the_service_and_needs_a_clear_majority():
    def inv(i, unit, service="Freight"):
        return {"invoice_no": f"INV-{200000 + i}", "invoice_line": "1", "service": service, "unit": unit, "quantity": "100", "rate": "10",
                "amount_usd": "1000.00", "contract_rate": "10"}
    rows = [inv(i, "MT") for i in range(9)] + [inv(10, "DAY")] + [inv(20 + i, "DAY", "Storage") for i in range(3)] + [
        inv(30 + i, "LS", "Storage") for i in range(3)]
    c, ledger, _ = ctx_for({"invoice_settlement": rows})
    rules.rule_invoice_unit(c)
    df = c.std["invoice_settlement"]
    assert df.at[9, "unit"] == "MT" and list(df["unit"][10:]) == ["DAY"] * 3 + ["LS"] * 3        # the 50/50 service is not touched
    r, = rules_of(ledger, "rule.unit_invoice")
    assert r["before"] == "DAY" and r["after"] == "MT" and r["confidence"] <= 0.9


def test_unknown_benchmark_is_read_from_the_product_and_an_unmapped_product_is_queued():
    c, ledger, queue = ctx_for({"price_feeds": [price("2026-09-01", bench="UNKNOWN"), price("2026-09-02", bench="UNKNOWN", product="Jet A1"),
                                                price("2026-09-03", bench="UNKNOWN", product="Mystery")]})
    rules.rule_price_benchmark(c)
    assert list(c.std["price_feeds"]["benchmark"]) == ["Argus Gasoil", "JET CIF Med", "UNKNOWN"] and len(queue.rows) == 1


def test_period_is_the_month_of_the_posting_date():
    row = {"posting_date": "2026-09-30", "document_no": "JE-700001", "deal_id": "DL-1001", "gl_account": "510200 Freight",
           "currency": "USD", "amount": "100.00", "dr_cr": "D", "description": "Freight accrual"}
    c, ledger, _ = ctx_for({"erp_accounting": [{**row, "period": "2026-10"}, {**row, "document_no": "JE-700002", "period": "2026-09"}]})
    rules.rule_period(c)
    assert list(c.std["erp_accounting"]["period"]) == ["2026-09", "2026-09"] and len(rules_of(ledger, "rule.period")) == 1


def test_float_noise_is_rounded_but_a_real_extra_decimal_is_kept():
    base = {"invoice_no": "INV-200001", "invoice_line": "1", "service": "Freight", "unit": "MT", "amount_usd": "1.00"}
    c, ledger, _ = ctx_for({"invoice_settlement": [{**base, "quantity": "100", "rate": "15.500000000000030", "contract_rate": "15.5"},
                                                   {**base, "invoice_no": "INV-200002", "quantity": "100", "rate": "15.50004",
                                                    "contract_rate": "15.5"}]})
    rules.rule_precision(c)
    assert list(c.std["invoice_settlement"]["rate"]) == [15.5, 15.50004] and len(rules_of(ledger, "rule.precision")) == 1


def test_an_inverted_pricing_window_is_swapped_back():
    c, ledger, _ = ctx_for({"ctrm_etrm_trades": [trade(1, pricing_start="2026-09-16", pricing_end="2026-09-12"), trade(2)]})
    rules.rule_window(c)
    df = c.std["ctrm_etrm_trades"]
    assert (df.at[0, "pricing_start"], df.at[0, "pricing_end"]) == (dt.date(2026, 9, 12), dt.date(2026, 9, 16))
    assert len(rules_of(ledger, "rule.window")) == 2 and df.at[1, "pricing_start"] == dt.date(2026, 9, 1)


# ---- scale and sign ------------------------------------------------------------------------------------------------------------

def test_a_thousandfold_value_is_flagged_with_the_proposed_value_when_only_one_piece_of_evidence_exists():
    """Regression: a group of one column was looked up as a bare value but keyed as a 1-tuple (pandas 3), so nothing was ever found."""
    rows = [trade(i, quantity_mt=str(30000 + 1000 * i)) for i in range(12)] + [trade(50, quantity_mt="40000000")]
    c, ledger, queue = ctx_for({"ctrm_etrm_trades": rows})
    rules.rule_scale(c)
    df = c.std["ctrm_etrm_trades"]
    assert df.at[12, "quantity_mt"] == 40000000                   # kept: one piece of evidence is not enough to change it
    flag, = [r for r in rules_of(ledger, "rule.scale") if r["field"] == "quantity_mt"]
    assert flag["action"] == "flag" and '"proposed": "40000"' in flag["evidence"]
    assert any(q["kind"] == "scale" and q["proposed"] == "40000" for q in queue.rows)


def test_two_pieces_of_evidence_correct_an_invoice_amount():
    def inv(i, amount="1000000.00"):
        return {"invoice_no": f"INV-{200000 + i}", "invoice_line": "1", "service": "Freight", "unit": "MT", "quantity": "100000",
                "rate": "10", "contract_rate": "10", "amount_usd": amount}
    rows = [inv(i, str(1000000 + 5000 * i) + ".00") for i in range(10)] + [inv(99, "1020000000.00")]
    for r in rows[:10]:
        r["quantity"] = str(int(float(r["amount_usd"]) / 10))
    rows[10]["quantity"] = "102000"
    c, ledger, _ = ctx_for({"invoice_settlement": rows})
    rules.rule_scale(c)
    assert c.std["invoice_settlement"].at[10, "amount_usd"] == 1020000.0
    r, = [x for x in rules_of(ledger, "rule.scale") if x["action"] == "repair"]
    assert r["confidence"] >= 0.95 and "amount vs quantity x rate" in r["evidence"]


def test_a_too_small_value_in_a_wide_group_is_not_flagged_on_one_piece_of_evidence():
    """Partial payments and adjustments are ordinary small amounts where the group spans two orders of magnitude."""
    def erp(i, amount):
        return {"posting_date": "2026-09-01", "document_no": f"JE-{700000 + i}", "deal_id": "DL-1001", "gl_account": "410100 Revenue",
                "currency": "USD", "amount": amount, "dr_cr": "C", "period": "2026-09", "description": "Revenue"}
    wide = [erp(i, str(100000 * 2 ** i)) for i in range(10)] + [erp(50, "2000.00")]       # q95/q05 is about 270
    c, ledger, _ = ctx_for({"erp_accounting": wide})
    rules.rule_scale(c)
    assert [r for r in rules_of(ledger, "rule.scale") if r["source_id"].endswith(":11")] == []       # the small value: no flag
    narrow = [erp(i, str(100000 + 1000 * i)) for i in range(10)] + [erp(50, "105.00")]
    c2, ledger2, _ = ctx_for({"erp_accounting": narrow})
    rules.rule_scale(c2)
    flagged = rules_of(ledger2, "rule.scale")
    assert [r["source_id"].endswith(":11") for r in flagged] == [True]     # the same small value in a narrow group is flagged


def test_a_clean_group_produces_no_scale_flags():
    c, ledger, _ = ctx_for({"ctrm_etrm_trades": [trade(i, quantity_mt=str(20000 + 3000 * i)) for i in range(15)]})
    rules.rule_scale(c)
    assert ledger.rows == []


def test_negative_amounts_are_flagged_and_an_invoice_amount_is_repaired_when_it_ties_to_quantity_times_rate():
    inv = {"invoice_no": "INV-200001", "invoice_line": "1", "service": "Freight", "unit": "MT", "quantity": "1000", "rate": "15.5",
           "contract_rate": "15.5", "amount_usd": "-15500.00"}
    bank = {"value_date": "2026-09-09", "bank_txn_id": "BNK-900001", "account": "USD-OPER", "currency": "USD", "amount": "-500.00"}
    c, ledger, queue = ctx_for({"invoice_settlement": [inv], "bank_statements": [bank]})
    rules.rule_sign(c)
    assert c.std["invoice_settlement"].at[0, "amount_usd"] == 15500.0 and c.std["bank_statements"].at[0, "amount"] == -500.0
    assert [r["action"] for r in rules_of(ledger, "rule.sign")] == ["repair", "flag"] and queue.rows[0]["proposed"] == "500"


# ---- labels, flags, terminal, bank ------------------------------------------------------------------------------------------------

def test_internal_snapshot_cannot_be_official_and_a_missing_quality_flag_is_flagged_only():
    c, ledger, _ = ctx_for({"price_feeds": [price("2026-09-01", source="Internal snapshot"), price("2026-09-02", source="Internal snapshot",
                                                                                                    assessment_type="Indicative"),
                                            price("2026-09-03", quality_flag="MISSING")]})
    rules.rule_internal_snapshot(c)
    rules.rule_quality_flag(c)
    df = c.std["price_feeds"]
    assert list(df["assessment_type"]) == ["Unverified", "Indicative", "Official"] and df.at[2, "quality_flag"] == "MISSING"
    assert [r["action"] for r in ledger.rows] == ["downgrade", "flag"]


def test_negative_hours_and_blank_event_times_are_flagged_and_queued():
    ev = {"terminal": "T", "vessel": "V", "voyage_id": "VYG-10001", "deal_id": "DL-1001", "event": "Arrival", "quantity_mt": "30000",
          "laytime_allowed_hr": "48", "status": "Final"}
    c, ledger, queue = ctx_for({"terminal_events": [{**ev, "event_time": "2026-09-01 06:00:00", "actual_operation_hr": "-90"},
                                                    {**ev, "event_time": "", "actual_operation_hr": "90"}]})
    rules.rule_terminal(c)
    assert sorted(q["kind"] for q in queue.rows if q["kind"] != "date") == ["blank_time", "negative_hours"]


def bank_row(i, cp, account, currency):
    return {"value_date": "2026-09-01", "bank_txn_id": f"BNK-{900000 + i}", "account": account, "currency": currency, "debit_credit": "D",
            "amount": "1000.00", "counterparty": cp, "reference": "INV settlement", "deal_id": "DL-1001"}


def test_account_currency_mismatch_is_settled_by_the_counterpartys_billing_currency():
    good = [bank_row(i, "Sunderhay Freight", "EUR-OPER", "EUR") for i in range(6)] + [bank_row(10 + i, "Lowfield Storage Partners",
                                                                                              "USD-OPER", "USD") for i in range(6)]
    rows = good + [bank_row(20, "Sunderhay Freight Ltd", "USD-OPER", "EUR"),          # the account is wrong
                   bank_row(21, "Sunderhay Freight", "EUR-OPER", "USD"),               # the currency is wrong
                   bank_row(22, "Unknown Newcomer", "USD-OPER", "EUR")]               # nothing settles it
    c, ledger, queue = ctx_for({"bank_statements": rows})
    rules.rule_account_currency(c)
    df = c.std["bank_statements"]
    assert (df.at[12, "account"], df.at[12, "currency"]) == ("EUR-OPER", "EUR")
    assert (df.at[13, "account"], df.at[13, "currency"]) == ("EUR-OPER", "USD")      # the currency column is flagged, never rewritten
    assert (df.at[14, "account"], df.at[14, "currency"]) == ("USD-OPER", "EUR")
    assert [(q["kind"], q["field"], q["proposed"]) for q in queue.rows] == [("account_currency", "currency", "EUR"),
                                                                          ("account_currency", "account", "")]


def test_no_rule_changes_a_clean_world_row():
    """A set of ordinary rows passes through every rule with no ledger row at all."""
    rows = [trade(i, quantity_mt=str(20000 + 2000 * i), price_usd_mt=str(500 + 7 * i)) for i in range(14)]
    c, ledger, _ = ctx_for({"ctrm_etrm_trades": rows})
    for rule in rules.ALL_RULES:
        rule(c)
    assert ledger.rows == []


def test_a_group_wider_than_a_thousandfold_never_flags_on_one_piece_of_evidence():
    """Regression: two legitimate FX revaluations (one the planted 96,000 loss) were flagged as scale slips in a clean world,
    because the FX group runs from single digits to tens of thousands."""
    def erp(i, amount):
        return {"posting_date": "2026-09-01", "document_no": f"JE-{700000 + i}", "deal_id": "DL-1001", "gl_account": "530100 FX",
                "currency": "USD", "amount": amount, "dr_cr": "D", "period": "2026-09", "description": "FX revaluation"}
    fx = [erp(i, str(10 * 3 ** i)) for i in range(10)] + [erp(50, "96000.00")]                      # q95/q05 is well over 1000
    c, ledger, _ = ctx_for({"erp_accounting": fx})
    rules.rule_scale(c)
    assert rules_of(ledger, "rule.scale") == []

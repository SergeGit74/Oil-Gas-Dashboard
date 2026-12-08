"""Mess operators: each logs exactly what it changes, changes a cell at most once, and produces the right kind of damage."""
import datetime as dt
import difflib
import re

import numpy as np
import pytest

from deal_finance.schemas.names import load_vocabulary
from deal_finance.synthetic import mess
from deal_finance.synthetic.spec import load_spec

DAY = dt.date(2026, 9, 10)


def bank_rows(n=400):
    return [{"value_date": "2026-09-10", "bank_txn_id": f"BNK-{900000 + i}", "account": "USD-OPER", "currency": "USD",
             "debit_credit": "D", "amount": f"{1000 + i}.00", "counterparty": "Quillon Ridge Trading", "reference": "INV settlement",
             "deal_id": f"DL-{1001 + i % 50}", "_uid": f"bank_statements|BNK-{900000 + i}|base|2026-09-10", "_rec": DAY,
             "_deal": "x", "_kind": "base"} for i in range(n)]


def only(rates: dict, profile="realistic_rates"):
    """A spec where every mess rate is zero except the given ones."""
    spec = load_spec(use_env=False).without_defects()
    for k, v in rates.items():
        spec.raw["profiles"][profile]["mess"][k] = v
    return spec


def run(rates, rows=None, table="bank_statements", seed=1):
    raw = {table: rows if rows is not None else bank_rows()}
    log = mess.apply_mess(raw, only(rates), seed, DAY)
    return raw, log


def test_corrupted_ids_are_plausible_digit_edits_of_all_five_kinds():
    rng = np.random.default_rng(0)
    seen = set()
    for i in range(400):
        old = f"INV-{200000 + i * 7}"
        new, kind = mess.corrupt_id(old, rng)
        seen.add(kind)
        assert new != old and new.startswith("INV-") and re.fullmatch(r"INV-\d{4,7}", new)
        assert difflib.SequenceMatcher(None, old, new).ratio() > 0.6
    assert seen == {"substitution", "transposition", "dropped_digit", "inserted_digit", "trailing"}


def test_malformed_ids_normalise_back_to_the_original():
    rng = np.random.default_rng(0)
    kinds = set()
    for i in range(300):
        old = f"DL-{1001 + i * 11}"
        new, kind = mess.malform_id(old, rng)
        kinds.add(kind)
        assert new != old
        norm = re.sub(r"[\s-]", "", new.upper().replace("O", "0"))
        assert re.sub(r"^DL0*", "DL", norm) == re.sub(r"^DL0*", "DL", old.replace("-", ""))
    assert {"lowercase", "no_hyphen", "extra_zero", "space", "letter_O"} <= kinds


def test_name_variants_stay_recognisable_and_never_become_another_known_name():
    rng = np.random.default_rng(0)
    vocab = load_vocabulary()
    names = vocab["counterparties"] + vocab["vendors"]
    kinds = set()
    for n in names:
        for _ in range(40):
            new, kind = mess.vary_name(n, rng)
            kinds.add(kind)
            assert new != n
            assert difflib.SequenceMatcher(None, n.lower(), new.lower()).ratio() >= 0.55, (n, new, kind)
    assert len(kinds) >= 6
    # through the operator: a variant is never another entity's exact name, even where two names differ by one letter
    rows = [{"counterparty": n, "_uid": f"u{i}-{j}", "_rec": DAY, "_deal": "", "_kind": "base"}
            for i, n in enumerate(names) for j in range(40)]
    raw = {"bank_statements": rows}
    log = mess.apply_mess(raw, only({"name_variant": 1.0}), 3, DAY)
    changed = [e["corrupted"] for e in log.rows if e["operator"] == "name_variant"]
    assert len(changed) > 0.9 * len(rows) and not set(changed) & set(names)


def test_missing_id_blanks_every_eligible_cell_and_logs_each_once():
    raw, log = run({"missing_id": 1.0})
    assert all(r["bank_txn_id"] == "" and r["deal_id"] == "" for r in raw["bank_statements"])
    assert len(log.rows) == 2 * 400 and {r["operator"] for r in log.rows} == {"missing_id"}
    keys = [(r["row_uid"], r["column"]) for r in log.rows]
    assert len(keys) == len(set(keys))


def test_a_cell_is_changed_by_at_most_one_operator():
    raw, log = run({"missing_id": 1.0, "malformed_id": 1.0, "corrupted_id": 1.0, "scale_1000": 0.5, "date_format": 1.0,
                    "number_format": 1.0, "sign_error": 0.5})
    cells = [(r["table"], r["row_uid"], r["column"]) for r in log.rows if r["column"] != "*"]
    assert len(cells) == len(set(cells))
    assert {r["operator"] for r in log.rows} >= {"corrupted_id", "date_format", "number_format"}


def test_every_logged_change_matches_the_cell_and_original_is_recoverable():
    original = {r["_uid"]: dict(r) for r in bank_rows()}
    raw, log = run({"corrupted_id": 0.3, "name_variant": 0.3, "date_format": 0.3, "account_currency_mismatch": 0.3,
                    "scale_1000": 0.1})
    now = {r["_uid"]: r for r in raw["bank_statements"]}
    assert log.rows
    for e in log.rows:
        assert now[e["row_uid"]][e["column"]] == e["corrupted"]
        assert original[e["row_uid"]][e["column"]] == e["original"]
    changed = {(u, c) for u, r in now.items() for c in r if not c.startswith("_") and r[c] != original[u][c]}
    assert changed == {(e["row_uid"], e["column"]) for e in log.rows}        # no unlogged change


def test_id_reuse_copies_the_deal_id_into_the_trade_id():
    rows = [{"trade_id": f"TR-{i}", "deal_id": f"DL-{1000 + i}", "trade_date": "2026-09-10", "trade_type": "Physical Sale",
             "commodity": "Naphtha", "counterparty": "Quillon Ridge Trading", "quantity_mt": "1000", "price_usd_mt": "500.00",
             "pricing_basis": "Fixed", "pricing_start": "2026-09-10", "pricing_end": "2026-09-10", "incoterm": "FOB",
             "laytime_hours": "48", "status": "Confirmed", "_uid": f"t{i}", "_rec": DAY, "_deal": "", "_kind": "base"}
            for i in range(50)]
    raw, log = run({"id_reuse": 1.0}, rows=rows, table="ctrm_etrm_trades")
    assert all(r["trade_id"] == r["deal_id"] for r in raw["ctrm_etrm_trades"]) and len(log.rows) == 50


def test_collisions_pick_another_valid_id_from_the_same_table():
    spec = only({"corrupted_id": 1.0, "corrupted_collision_share": 1.0})
    rows = bank_rows(60)
    ids = {r["bank_txn_id"] for r in rows}
    raw = {"bank_statements": rows}
    log = mess.apply_mess(raw, spec, 2, DAY)
    mine = [e for e in log.rows if e["column"] == "bank_txn_id"]
    assert mine and all(e["detail"] == "collision" and e["corrupted"] in ids and e["corrupted"] != e["original"] for e in mine)


def test_account_currency_mismatch_uses_a_different_currency_account():
    raw, log = run({"account_currency_mismatch": 1.0})
    assert all(not r["account"].startswith(r["currency"]) for r in raw["bank_statements"])


def test_sample_rates_profile_hits_the_observed_bank_mismatch_rate():
    spec = load_spec(overrides={"profile": "sample_rates"}, use_env=False).without_defects()
    spec.raw["profiles"]["sample_rates"]["mess"]["account_currency_mismatch"] = 0.56
    raw = {"bank_statements": bank_rows(1500)}
    mess.apply_mess(raw, spec, 3, DAY)
    rate = sum(not r["account"].startswith(r["currency"]) for r in raw["bank_statements"]) / 1500
    assert rate == pytest.approx(0.56, abs=0.04)


def test_scaling_and_sign_errors_change_magnitude_and_sign():
    raw, log = run({"scale_1000": 1.0})
    assert raw["bank_statements"][0]["amount"] == "1000000.00"
    raw, log = run({"sign_error": 1.0})
    assert raw["bank_statements"][0]["amount"] == "-1000.00"


def test_inverted_window_swaps_start_and_end_and_logs_both_cells():
    rows = [{"pricing_start": "2026-09-01", "pricing_end": "2026-09-05", "trade_id": "T", "deal_id": "D", "status": "Confirmed",
             "pricing_basis": "Fixed", "counterparty": "Quillon Ridge Trading", "trade_date": "2026-09-01", "_uid": "u",
             "_rec": DAY, "_deal": "", "_kind": "base"}]
    raw, log = run({"inverted_pricing_window": 1.0}, rows=rows, table="ctrm_etrm_trades")
    assert (rows[0]["pricing_start"], rows[0]["pricing_end"]) == ("2026-09-05", "2026-09-01") and len(log.rows) == 2


def test_duplicates_come_last_exact_copies_equal_the_damaged_original():
    spec = only({"missing_id": 1.0, "exact_duplicate": 1.0})
    rows = [r for r in bank_rows(5)]
    raw = {"ctrm_etrm_trades": [], "invoice_settlement": [
        {"invoice_no": f"INV-{i}", "deal_id": "DL-1", "vendor": "Pellmere Port Services", "_uid": f"i{i}", "_rec": DAY,
         "_deal": "", "_kind": "base"} for i in range(5)], "bank_statements": rows}
    log = mess.apply_mess(raw, spec, 4, DAY)
    inv = raw["invoice_settlement"]
    assert len(inv) == 10 and all(inv[2 * k]["invoice_no"] == "" == inv[2 * k + 1]["invoice_no"] for k in range(5))
    assert [e for e in log.rows if e["operator"] == "exact_duplicate" and e["column"] == "*"]


def test_mixed_date_formats_all_parse_back_to_the_same_day():
    raw, log = run({"date_format": 1.0})
    for e in log.rows:
        parsed = None
        for fmt in mess.DATE_FORMATS:
            try:
                parsed = dt.datetime.strptime(e["corrupted"], fmt).date()
                break
            except ValueError:
                continue
        assert parsed == dt.date.fromisoformat(e["original"]), e


def test_mess_is_deterministic_for_a_seed_and_differs_across_seeds():
    a, _ = run({"corrupted_id": 0.2, "name_variant": 0.2}, seed=5)
    b, _ = run({"corrupted_id": 0.2, "name_variant": 0.2}, seed=5)
    c, _ = run({"corrupted_id": 0.2, "name_variant": 0.2}, seed=6)
    assert a == b and a != c


def test_an_operator_that_would_not_change_a_cell_logs_nothing():
    """Regression: number_format logged a 'change' for amounts under 1,000 where a thousands separator changes nothing."""
    rows = bank_rows(40)
    for r in rows:
        r["amount"] = "500.00"
    raw, log = run({"number_format": 1.0}, rows=rows)
    for e in log.rows:
        assert e["original"] != e["corrupted"]
    changed = [r for r in raw["bank_statements"] if r["amount"] != "500.00"]
    assert len(changed) == len(log.rows) < 40                      # only the swapped-separator variant ("500,00") changes it

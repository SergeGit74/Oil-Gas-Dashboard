"""Phase 3E: re-linking an orphan trade version to its line (config quality.yaml lines.relink). Hand-built frames."""

import copy

import pandas as pd

from deal_finance.quality.ledger import Ledger
from deal_finance.quality.lines import relink_lines
from deal_finance.quality.review import ReviewQueue
from deal_finance.settings import load_yaml

CFG = copy.deepcopy(load_yaml("quality.yaml"))


def row(key, day, deal="DL-1", kind="Freight", qty=30000.0, price=15.0, cp="Cobalt Strait Shipping", date="2026-09-02", sid=None):
    return {
        "trade_line_key": key,
        "deal_id": deal,
        "trade_type": kind,
        "quantity_mt": qty,
        "price_usd_mt": price,
        "counterparty": cp,
        "trade_date": date,
        "recorded_at": pd.Timestamp(day),
        "dq_use": True,
        "source_id": sid or f"{day}/{key}",
        "row_key": key,
    }


def run(rows):
    t = pd.DataFrame(rows)
    std = {"ctrm_etrm_trades": t}
    led, q = Ledger("t"), ReviewQueue("t")
    out = relink_lines(std, CFG, led, q)
    return out, std["ctrm_etrm_trades"], led, q


def test_an_orphan_version_takes_the_key_of_its_line_and_the_change_is_a_ledger_row():
    out, t, led, _ = run([row("TR-100001", "2026-09-02"), row("LK-abcdef0123", "2026-09-10", price=15.5)])
    assert out == {"relinked": 1} and set(t["trade_line_key"]) == {"TR-100001"}
    r = led.rows[0]
    assert (r["rule"], r["action"], r["field"], r["before"], r["after"]) == (
        "lines.relink",
        "repair",
        "trade_line_key",
        "LK-abcdef0123",
        "TR-100001",
    )
    assert r["confidence"] == 0.95


def test_two_well_formed_keys_of_one_line_merge_to_the_earliest_and_the_confidence_is_the_rival_one():
    out, t, led, _ = run([row("TR-100001", "2026-09-02"), row("TR-100009", "2026-09-10")])
    assert out == {"relinked": 1} and set(t["trade_line_key"]) == {"TR-100001"} and led.rows[0]["confidence"] == 0.85


def test_identical_lots_are_not_merged_and_a_later_version_joins_the_one_line_without_a_row_that_day():
    lots = [row(f"TR-10000{i}", "2026-09-02") for i in range(1, 4)]
    lots += [
        row("TR-100001", "2026-09-14", price=15.5),
        row("TR-100002", "2026-09-14", price=15.5),
        row("LK-0123456789", "2026-09-14", price=15.5),
    ]
    out, t, led, _ = run(lots)
    assert out == {"relinked": 1} and led.rows[0]["after"] == "TR-100003" and led.rows[0]["confidence"] == 0.8
    assert t["trade_line_key"].nunique() == 3


def test_several_free_lines_and_no_price_evidence_flag_and_do_not_link():
    lots = [row(f"TR-10000{i}", "2026-09-02") for i in range(1, 3)] + [row("LK-0123456789", "2026-09-14", price=17.0)]
    out, t, led, q = run(lots)
    assert out == {"flagged_ambiguous": 1} and led.rows[0]["action"] == "flag" and len(q.rows) == 1
    assert "LK-0123456789" in set(t["trade_line_key"])


def test_a_row_of_another_deal_trade_date_or_quantity_is_never_merged_and_a_collision_key_is_not_chosen():
    rows = [
        row("TR-100001", "2026-09-02"),
        row("LK-0123456789", "2026-09-10", deal="DL-2"),
        row("LK-1123456789", "2026-09-10", date="2026-09-03"),
        row("LK-2123456789", "2026-09-10", qty=31000.0),
    ]
    out, t, _, _ = run(rows)
    assert out == {} and t["trade_line_key"].nunique() == 4
    # K is also carried by a row of another cluster (a collision): the line takes its other key
    rows = [
        row("TR-100001", "2026-09-02"),
        row("TR-100005", "2026-09-10"),
        row("TR-100005", "2026-09-02", deal="DL-3", date="2026-08-01", sid="x"),
    ]
    out, t, led, _ = run(rows)
    assert len(led.rows) == 1 and led.rows[0]["after"] == "TR-100001"
    assert t.set_index("source_id").at["x", "trade_line_key"] == "TR-100005"


def test_the_relink_settings_are_frozen_and_on_since_the_acceptance_rules_were_met():
    """Log row 49: frozen before the new seeds 41-43 were scored. Log row 50: switched on after the rules were met there."""
    r = load_yaml("quality.yaml")["lines"]["relink"]
    assert r["enabled"] is True
    assert r["quantity_tolerance_mt"] == 0.5 and r["counterparty_similarity_min"] == 0.85 and r["price_tolerance_rel"] == 0.001
    assert (r["confidence_one_line"], r["confidence_rival_keys"], r["confidence_no_well_formed_key"]) == (0.95, 0.85, 0.9)
    assert (r["confidence_by_price"], r["confidence_only_free_line"], r["confidence_ambiguous"], r["auto_min_confidence"]) == (
        0.9,
        0.8,
        0.5,
        0.8,
    )
    assert r["acceptance"] == {
        "max_false_merge_share_of_changes": 0.05,
        "min_right_share_of_orphans_with_a_line": 0.80,
        "max_added_lost_deals": 0,
        "seeds": [41, 42, 43],
    }

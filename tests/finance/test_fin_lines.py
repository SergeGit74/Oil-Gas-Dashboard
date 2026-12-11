"""Phase 3B step 1: line-level repair of trade rows (deal id by independent views; scale slips by agreeing sources). Hand-built frames."""
import pandas as pd
import pytest

from deal_finance.quality.ledger import Ledger
from deal_finance.quality.lines import repair_deal_ids, repair_scale
from deal_finance.quality.review import ReviewQueue
from deal_finance.settings import load_yaml

CFG = load_yaml("quality.yaml")


def trade(key, deal, kind="Physical Sale", qty=30000.0, price=575.0, cp="Acme", date="2026-09-02", sid=None):
    return {"trade_line_key": key, "deal_id": deal, "trade_type": kind, "quantity_mt": qty, "price_usd_mt": price, "counterparty": cp, "commodity": "Diesel 10ppm",
            "trade_date": date, "dq_use": True, "source_id": sid or f"d/{key}", "row_key": key}


def world(trades, terminal=(), invoices=(), erp=(), feeds=None):
    tcols = ["dq_use", "voyage_id", "deal_id", "event", "quantity_mt", "source_id", "row_key"]
    icols = ["dq_use", "service", "deal_id", "quantity", "contract_rate", "source_id", "row_key"]
    ecols = ["dq_use", "description", "deal_id", "amount", "source_id", "row_key"]
    feeds = feeds if feeds is not None else pd.DataFrame({"dq_use": [True], "curve_month": ["M+0"], "unit": ["USD/MT"], "product": ["Diesel 10ppm"],
                                                          "price_usd_bbl_or_mt": [600.0]})
    return {"ctrm_etrm_trades": pd.DataFrame(trades), "terminal_events": pd.DataFrame(list(terminal), columns=tcols),
            "invoice_settlement": pd.DataFrame(list(invoices), columns=icols), "erp_accounting": pd.DataFrame(list(erp), columns=ecols), "price_feeds": feeds}


def links(*pairs):
    return pd.DataFrame([{"link_type": "L1", "inherited": False, "left_record": f"TRD|{a}", "right_record": f"VOY|{b}"} for a, b in pairs],
                        columns=["link_type", "inherited", "left_record", "right_record"])


def voyage_events(voy, deal):
    return {"dq_use": True, "voyage_id": voy, "deal_id": deal, "event": "Loading complete", "quantity_mt": 30000.0, "source_id": f"t/{voy}", "row_key": voy}


def run(fn, std, lk, *extra):
    led, q = Ledger("t"), ReviewQueue("t")
    out = fn(std, lk, CFG, led, q, *extra)
    return out, led, q


def deal_world():
    lots = [trade(f"L{i}", "DL-1") for i in range(1, 5)]
    lots.append(trade("X", "DL-9"))                                    # a single-version line with a damaged (but existing) deal id, same date, party and commodity
    term = [voyage_events("V1", "DL-1")]
    return world(lots, term), links(("X", "V1"))


def test_two_agreeing_views_repair_a_single_version_trade_line_and_write_a_ledger_row():
    std, lk = deal_world()
    out, led, q = run(repair_deal_ids, std, lk, {"DL-1", "DL-9"})
    assert out == {"repaired": 1} and std["ctrm_etrm_trades"].set_index("trade_line_key").at["X", "deal_id"] == "DL-1"
    row = led.rows[0]
    assert (row["rule"], row["action"], row["before"], row["after"], row["confidence"]) == ("lines.deal", "repair", "DL-9", "DL-1", 0.95)
    assert set(__import__("json").loads(row["evidence"])["views"]) == {"voyage", "profile"}
    assert not q.rows


def test_one_view_only_flags_with_the_proposal_and_changes_nothing():
    std, _ = deal_world()
    out, led, q = run(repair_deal_ids, std, links(), {"DL-1", "DL-9"})                                  # no voyage link: only the profile view proposes DL-1
    assert out == {"flagged": 1} and std["ctrm_etrm_trades"].set_index("trade_line_key").at["X", "deal_id"] == "DL-9"
    assert led.rows[0]["action"] == "flag" and q.rows[0]["proposed"] == "DL-1" and q.rows[0]["kind"] == "line"


def test_a_proposal_for_a_deal_that_is_not_established_is_never_used():
    std, lk = deal_world()
    out, led, _ = run(repair_deal_ids, std, lk, {"DL-9"})
    assert out == {} and not led.rows


def test_a_blank_deal_id_is_derived_when_two_views_agree():
    std, lk = deal_world()
    std["ctrm_etrm_trades"].loc[std["ctrm_etrm_trades"]["trade_line_key"] == "X", "deal_id"] = ""
    out, led, _ = run(repair_deal_ids, std, lk, {"DL-1"})
    assert out == {"derived": 1} and led.rows[0]["action"] == "derive"


def test_a_clean_world_gets_no_change():
    lots = [trade(f"L{i}", "DL-1") for i in range(1, 5)]
    std = world(lots, [voyage_events("V1", "DL-1")])
    out, led, _ = run(repair_deal_ids, std, links(("L1", "V1")), {"DL-1"})
    assert out == {} and not led.rows


def scale_world(bad_qty=30_000_000.0):
    lots = [trade(f"L{i}", "DL-1", price=575.0 + i) for i in range(1, 4)] + [trade("S", "DL-1", qty=bad_qty)]
    lots += [trade(f"O{i}", f"DL-{i + 5}", qty=30000.0 + i) for i in range(4)]
    return world(lots, [voyage_events("V1", "DL-1")]), links(("S", "V1"))


def test_a_quantity_slip_is_repaired_when_two_independent_sources_agree():
    std, lk = scale_world()
    out, led, _ = run(repair_scale, std, lk)
    t = std["ctrm_etrm_trades"].set_index("trade_line_key")
    assert out == {"repaired": 1} and t.at["S", "quantity_mt"] == 30000.0
    ev = __import__("json").loads(led.rows[0]["evidence"])
    assert set(ev["agree"]) == {"siblings", "terminal"} and led.rows[0]["rule"] == "lines.scale" and led.rows[0]["confidence"] == 0.95


def test_a_quantity_slip_with_one_source_is_flagged_with_the_proposal_not_repaired():
    std, lk = scale_world()
    out, led, q = run(repair_scale, std, links())                                                       # no voyage link: only the siblings agree
    assert out == {"flagged_one_source": 1} and std["ctrm_etrm_trades"].set_index("trade_line_key").at["S", "quantity_mt"] == 30_000_000.0
    assert float(q.rows[0]["proposed"]) == 30000.0 and led.rows[0]["action"] == "flag"


def test_a_value_that_is_large_but_not_a_thousandfold_slip_is_left_alone():
    std, lk = scale_world(bad_qty=90000.0)                                                              # 3x the usual lot: inside the band
    out, led, _ = run(repair_scale, std, lk)
    assert out == {} and not led.rows
    std2, _ = scale_world(bad_qty=30000.0 * 50)                                                          # 50x: outside the band, but /1000 is not a plausible lot either
    assert run(repair_scale, std2, lk)[0] == {}


def test_a_price_slip_is_repaired_with_the_siblings_and_the_benchmark_level():
    lots = [trade(f"L{i}", "DL-1", price=575.0 + i) for i in range(1, 4)] + [trade("P", "DL-1", price=575_000.0)]
    lots += [trade(f"O{i}", f"DL-{i + 5}", price=570.0 + i) for i in range(4)]
    std = world(lots)
    out, led, _ = run(repair_scale, std, links())
    assert out == {"repaired": 1} and std["ctrm_etrm_trades"].set_index("trade_line_key").at["P", "price_usd_mt"] == pytest.approx(575.0)
    assert set(__import__("json").loads(led.rows[0]["evidence"])["agree"]) == {"siblings", "benchmark"}


# ---- Phase 3C ablations (config lines.deal_id.line_consistency, lines.scale.linked_quantity_second_source) -----------------------------------

def _cfg_with(path, **kw):
    import copy
    c = copy.deepcopy(CFG)
    node = c["lines"]
    for p in path[:-1]:
        node = node[p]
    node[path[-1]].update(kw)
    return c


def _run_cfg(cfg, fn, std, lk, *extra):
    led, q = Ledger("t"), ReviewQueue("t")
    return fn(std, lk, cfg, led, q, *extra), led, q


def _collision_world():
    """Line K has two true versions (DL-1); a damaged id made a row of ANOTHER trade (other date and counterparty, true deal DL-7) carry K's key."""
    lots = [trade("K", "DL-1"), trade("K", "DL-1", sid="d/K2"), trade("L1", "DL-1"), trade("L2", "DL-1")]
    lots.append(trade("K", "DL-7", cp="Other", date="2026-09-05", sid="d/F"))
    return world(lots), links()


def test_the_3b_rule_falsely_repairs_a_row_of_another_trade_that_collided_with_a_line_key_and_v2_does_not():
    std, lk = _collision_world()
    v1 = _cfg_with(("deal_id", "line_consistency"), enabled=False)
    out, led, _ = _run_cfg(v1, repair_deal_ids, std, lk, {"DL-1", "DL-7"})
    assert out == {"repaired": 1} and led.rows[0]["source_id"] == "d/F"                                  # the 3B rule: versions and profile both say DL-1
    std2, lk2 = _collision_world()
    v2 = _cfg_with(("deal_id", "line_consistency"), enabled=True)
    out2, led2, _ = _run_cfg(v2, repair_deal_ids, std2, lk2, {"DL-1", "DL-7"})
    assert out2 == {} and not led2.rows
    assert std2["ctrm_etrm_trades"].set_index("source_id").at["d/F", "deal_id"] == "DL-7"


def test_v2_leaves_a_clean_world_and_a_genuine_repair_unchanged():
    std, lk = deal_world()
    v2 = _cfg_with(("deal_id", "line_consistency"), enabled=True)
    out, led, _ = _run_cfg(v2, repair_deal_ids, std, lk, {"DL-1", "DL-9"})
    assert out == {"repaired": 1} and led.rows[0]["after"] == "DL-1"


def _one_source_world():
    lots = [trade("S", "DL-1", qty=30_000_000.0)] + [trade(f"O{i}", f"DL-{i + 5}", qty=30000.0 + i) for i in range(4)]
    return world(lots, [voyage_events("V1", "DL-1")]), links(("S", "V1"))


def test_the_linked_quantity_ablation_repairs_a_one_source_quantity_slip_only_when_switched_on():
    std, lk = _one_source_world()
    off = _cfg_with(("scale", "linked_quantity_second_source"), enabled=False)
    out, _, _ = _run_cfg(off, repair_scale, std, lk)
    assert out == {"flagged_one_source": 1}
    std2, lk2 = _one_source_world()
    on = _cfg_with(("scale", "linked_quantity_second_source"), enabled=True)
    out2, led, _ = _run_cfg(on, repair_scale, std2, lk2)
    assert out2 == {"repaired_linked_quantity": 1} and std2["ctrm_etrm_trades"].set_index("trade_line_key").at["S", "quantity_mt"] == 30000.0
    assert led.rows[0]["confidence"] == 0.9 and "linked_quantity_second_source" in led.rows[0]["evidence"]


def test_the_linked_quantity_ablation_does_not_touch_a_slip_whose_linked_quantity_is_not_the_exact_corrected_value():
    std, lk = _one_source_world()
    std["terminal_events"]["quantity_mt"] = 30100.0                                                     # 0.33% off: agrees within the 1% scale tolerance, not within 0.1%
    on = _cfg_with(("scale", "linked_quantity_second_source"), enabled=True)
    out, _, _ = _run_cfg(on, repair_scale, std, lk)
    assert out == {"flagged_one_source": 1}

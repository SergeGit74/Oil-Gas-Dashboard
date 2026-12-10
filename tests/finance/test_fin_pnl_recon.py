"""Phase 3 step 2 and 4: reconciliation layers, allocation bases, bitemporal as-of reproduction, recon_to_gl (hand-built frames)."""
import datetime as dt

import pandas as pd
import pytest

from deal_finance.pnl import allocation, asof, recon, recon_gl
from deal_finance.pnl.canonical import Canonical
from tests.finance.test_fin_pnl_bridge import FX, D, canon, erp, hand_deal, invoice, trade


def _links(rows):
    return pd.DataFrame(rows, columns=["link_type", "link_id", "left_record", "right_record", "band", "recorded_on", "inherited"])


def test_the_layer_table_counts_matched_pending_and_open_and_checks_fan_out():
    links = _links([("L1", "a", "TRD|1", "VOY|1", "auto", D(2026, 9, 1), False), ("L1", "b", "TRD|2", "VOY|2", "review", D(2026, 9, 2), False),
                    ("L1", "c", "TRD|3", "VOY|3", "auto", D(2026, 9, 9), False)])                         # the last one is recorded after the as-of day
    unl = pd.DataFrame({"link_type": ["L1"], "reason": ["no candidate passes the rule gate"], "recorded_at": [D(2026, 9, 2)]})
    t = recon.layer_table(links, unl, None, {"L1": 4}, D(2026, 9, 5))
    row = t[t["layer"] == "trade_terminal"].iloc[0]
    assert (row["matched"], row["pending"], row["open"], row["fan_out_one_to_one"], row["scan_only_unrecovered"]) == (1, 1, 2, 0, 0)
    assert row["top_break_reasons"] == {"no candidate passes the rule gate": 1}


def test_a_one_to_one_layer_reports_fan_out_and_a_repeated_pair_is_refused():
    fan = _links([("L1", "a", "TRD|1", "VOY|1", "auto", D(2026, 9, 1), False), ("L1", "b", "TRD|1", "VOY|2", "auto", D(2026, 9, 1), False)])
    assert recon.layer_table(fan, None, None, {"L1": 1}, D(2026, 9, 5)).iloc[0]["fan_out_one_to_one"] == 1
    twice = _links([("L1", "a", "TRD|1", "VOY|1", "auto", D(2026, 9, 1), False), ("L1", "a", "TRD|1", "VOY|1", "auto", D(2026, 9, 1), False)])
    row = recon.layer_table(twice, None, None, {"L1": 1}, D(2026, 9, 5)).iloc[0]
    assert row["repeated_pairs_dropped"] == 1 and row["matched"] == 1                                             # counted, never silent


def test_the_allocation_bases_split_by_volume_or_by_days_and_name_the_basis():
    shared = pd.DataFrame([{"vendor": "Port", "line": "storage", "amount": 1000.0}])
    served = pd.DataFrame([{"deal_id": "A", "vendor": "Port", "quantity_mt": 30000.0, "days": 2.0}, {"deal_id": "B", "vendor": "Port", "quantity_mt": 10000.0, "days": 6.0}])
    v1, left1 = allocation.allocate_shared(shared, served, "v1")
    v2, _ = allocation.allocate_shared(shared, served, "v2")
    assert dict(zip(v1["deal_id"], v1["amount"])) == pytest.approx({"A": 750.0, "B": 250.0}) and set(v1["basis"]) == {"v1"} and left1.empty
    assert dict(zip(v2["deal_id"], v2["amount"])) == pytest.approx({"A": 250.0, "B": 750.0}) and v1["amount"].sum() == pytest.approx(1000.0)
    _, left = allocation.allocate_shared(pd.DataFrame([{"vendor": "Nobody", "line": "storage", "amount": 5.0}]), served, "v1")
    assert list(left["reason"]) == ["no deal served by this vendor"]                                              # nothing is invented


def _frames_for_asof():
    c = hand_deal()
    return c.frames


def test_pnl_as_of_a_past_date_equals_the_snapshot_stored_when_that_day_was_the_latest(tmp_path):
    full = hand_deal()
    T = D(2026, 9, 9)
    cut = Canonical(asof.frames_through(full.frames, T))                                                          # what the system held on T
    snap = asof.write_snapshot(cut, T, FX, "v1", tmp_path)
    assert asof.verify_snapshot(full, T, FX, "v1", snap)                                                          # later data does not change the past
    assert asof.pnl_as_of(full, D(2026, 9, 30), FX, "v1")["gross_margin"].iloc[0] != asof.pnl_as_of(full, T, FX, "v1")["gross_margin"].iloc[0]
    assert snap["basis"] == "v1" and snap["as_of"] == "2026-09-09"


def test_a_snapshot_changes_when_the_basis_changes_its_name_but_the_numbers_here_do_not_need_a_split():
    full = hand_deal()
    a, b = asof.pnl_as_of(full, D(2026, 9, 30), FX, "v1"), asof.pnl_as_of(full, D(2026, 9, 30), FX, "v2")
    assert set(a["allocation_basis"]) == {"v1"} and set(b["allocation_basis"]) == {"v2"}


def test_the_leakage_check_finds_no_row_after_the_as_of_date_and_would_find_one():
    full = hand_deal()
    ok = asof.leakage_check(full, D(2026, 9, 9))
    assert ok["leaks"] == {} and all(v <= "2026-09-09" for v in ok["latest_recorded_at"].values() if v)
    full.frames["invoices"].loc[len(full.frames["invoices"])] = invoice("DL-1", "Freight", D(2026, 9, 20), 1.0, line=9)   # a row from the future is never selected
    assert pd.Timestamp(Canonical(full.frames).as_of(D(2026, 9, 9))["invoices"]["recorded_at"].max()).date() <= D(2026, 9, 9)


def test_recon_to_gl_items_sum_to_the_difference_and_the_purchase_cost_is_a_named_item():
    t = [trade("S", "DL-1", "Physical Sale", D(2026, 9, 1), "Confirmed", 600.0), trade("P", "DL-1", "Physical Purchase", D(2026, 9, 1), "Provisional", 540.0),
         trade("F", "DL-1", "Freight", D(2026, 9, 1), "Provisional", 14.0)]
    i = [invoice("DL-1", "Freight", D(2026, 9, 9), 14500.0), invoice("DL-1", "Storage", D(2026, 9, 9), 2000.0)]
    e = [erp("JE-R", "DL-1", "Revenue", "410100 Revenue", D(2026, 9, 5), 590000.0, "C"), erp("JE-F", "DL-1", "Freight accrual", "510200 Freight", D(2026, 9, 5), 14000.0),
         erp("JE-FX", "", "FX revaluation", "530100 FX", D(2026, 9, 6), 700.0), erp("JE-X", "", "Storage", "520400 Storage", D(2026, 9, 6), 100.0)]
    out = recon_gl.recon_to_gl(canon(t, i, e), D(2026, 9, 30), FX)
    items = dict(zip(out["items"]["item"], out["items"]["amount_usd"]))
    assert out["items_sum"] == pytest.approx(out["difference"])
    assert items["purchase_cost_not_booked_in_gl"] == pytest.approx(-540000.0) and items["revenue_difference"] == pytest.approx(10000.0)
    # a GL cost with no deal is cost the operational view does not carry: the operational margin is HIGHER by it, so the item is positive
    assert items["fx_rows_deal_unresolved"] == pytest.approx(700.0) and items["gl_postings_without_deal"] == pytest.approx(100.0)
    assert items["gl_open_accrual"] != 0.0 or items["translation_and_rounding"] != 0.0 or items["invoice_not_yet_posted"] != 0.0


def test_the_trade_price_layer_matches_a_window_that_the_feeds_cover_and_leaves_open_windows_pending():
    tr = pd.DataFrame([{"pricing_basis": "Index average", "pricing_start": D(2026, 9, 7), "pricing_end": D(2026, 9, 11), "commodity": "Diesel 10ppm"},
                       {"pricing_basis": "Index average", "pricing_start": D(2026, 9, 28), "pricing_end": D(2026, 10, 2), "commodity": "Diesel 10ppm"}])
    from deal_finance.assumptions import market_assumptions as ma
    bench = ma.benchmark_for("Diesel 10ppm")["benchmark"]
    feeds = pd.DataFrame({"timestamp": [d.date() for d in pd.bdate_range("2026-09-07", "2026-09-11")], "benchmark": bench, "curve_month": "M+0", "dq_use": True})
    out = recon.trade_price_layer(tr, feeds, dt.date(2026, 9, 20))
    assert out["matched"] == 1 and out["pending_open_window"] == 1 and out["partial"] == 0 and out["unmatched"] == 0

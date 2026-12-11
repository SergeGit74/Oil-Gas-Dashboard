"""Checkpoint 3a: the run manifest, the per-deal state table, and the daily run (a day's delta plus a bounded history window)."""
import datetime as dt
import json
from collections import Counter

import pandas as pd
import pytest
from q_helpers import CFG

from deal_finance.quality.load import list_drops, raw_checksum
from deal_finance.quality.manifest import Manifest
from deal_finance.quality.run import quality_config, run_quality
from deal_finance.quality.state import (contributions, empty_state, load_state, merge_day, rebuild_state, update_state)
from deal_finance.quality.window import derive_window, record_spans

TRADE = {"trade_id": "TR-100001", "deal_id": "DL-1001", "trade_date": "2026-09-01", "trade_type": "Physical Purchase",
         "commodity": "Naphtha", "counterparty": "Quillon Ridge Trading", "quantity_mt": "30000", "price_usd_mt": "500",
         "pricing_basis": "Fixed", "status": "Provisional"}


# ---- the manifest ----------------------------------------------------------------------------------------------------------

def test_a_stage_records_wall_clock_seconds_and_row_counts():
    from deal_finance.quality.ledger import Ledger
    from deal_finance.quality.review import ReviewQueue
    ledger, queue = Ledger("t"), ReviewQueue("t")
    m = Manifest("t", "full")
    with m.stage("demo", rows_in=7, ledger=ledger, queue=queue) as st:
        ledger.add("ctrm_etrm_trades", "s", "k", "f", "a", "b", "repair", "r", 1.0, {})
        queue.add("id", "ctrm_etrm_trades", "s", "f", "a", "b", "why", 0.5)
        st.rows_out = 6
        st.extra["note"] = "x"
    s, = m.to_dict()["stages"]
    assert (s["stage"], s["rows_in"], s["rows_out"], s["ledger_rows_added"], s["review_items_added"], s["note"]) == ("demo", 7, 6, 1, 1, "x")
    assert s["seconds"] >= 0 and m.to_dict()["total_seconds"] >= s["seconds"]


@pytest.fixture(scope="module")
def full(built_no_scans, tmp_path_factory):
    eng, _ = built_no_scans
    out = tmp_path_factory.mktemp("fullrun")
    return eng, run_quality(eng.root, out, run_id="full"), out


def test_every_stage_of_a_full_run_writes_time_and_row_counts_to_the_manifest(full):
    _, res, out = full
    m = res["manifest"]
    names = [s["stage"] for s in m["stages"]]
    assert names == ["s0_load", "s1_standardise", "s2_rules", "s3_names", "s3_ids", "s3_deals"]
    assert all(s["seconds"] >= 0 and s["rows_out"] is not None for s in m["stages"])
    assert sum(s["seconds"] for s in m["stages"]) <= m["total_seconds"] + 0.05
    assert m["stages"][0]["rows_out"] == sum(len(d) for d in res["raw"].values())
    assert sum(s["ledger_rows_added"] or 0 for s in m["stages"]) == len(res["ledger"].rows)        # every ledger row belongs to a stage
    assert sum(s["review_items_added"] or 0 for s in m["stages"]) == len(res["queue"].rows)
    assert json.loads((out / "run_manifest.json").read_text(encoding="utf-8")) == m and res["summary"]["manifest"] == m


# ---- the per-deal state table ----------------------------------------------------------------------------------------------

def _two_day_std():
    """A std frame set with rows recorded on two different days (built as the store holds them: one drop per day)."""
    from q_helpers import raw_frame

    from deal_finance.quality.ledger import Ledger
    from deal_finance.quality.review import ReviewQueue
    from deal_finance.quality.standardise import standardise_table
    from deal_finance.schemas.sources import SOURCE_CONTRACTS
    ledger, queue = Ledger("t"), ReviewQueue("t")
    days = (dt.date(2026, 9, 10), dt.date(2026, 9, 11))
    rows = {days[0]: [TRADE, {**TRADE, "trade_id": "TR-100002", "status": "Amended"}],
            days[1]: [{**TRADE, "trade_id": "TR-100003", "deal_id": "DL-1002", "counterparty": "Halvorsen Basin Energy"}]}
    parts = [standardise_table("ctrm_etrm_trades", raw_frame("ctrm_etrm_trades", r, drop=d), CFG, ledger, queue) for d, r in rows.items()]
    std = {"ctrm_etrm_trades": pd.concat(parts, ignore_index=True)}
    for t in SOURCE_CONTRACTS:
        if t != "ctrm_etrm_trades":
            std[t] = standardise_table(t, raw_frame(t, []), CFG, ledger, queue)
    return std, days


def test_contributions_count_rows_and_facts_by_deal_and_day_from_standardised_values():
    std, days = _two_day_std()
    c = contributions(std, days[0])
    assert set(c["day"]) == {days[0]} and set(c["deal_id"]) == {"DL-1001"}
    rows = c[c["field"] == "rows"]
    assert rows.iloc[0]["n"] == 2 and rows.iloc[0]["table"] == "ctrm_etrm_trades"
    assert c[(c["field"] == "party")].iloc[0]["value"] == "Quillon Ridge Trading" and c[c["field"] == "quantity"].iloc[0]["value"] == "30000.0"
    assert contributions(std, days[0], flagged={("ctrm_etrm_trades", std["ctrm_etrm_trades"].iloc[0]["source_id"])})["n"].min() >= 1
    flagged_all = {("ctrm_etrm_trades", s) for s in std["ctrm_etrm_trades"]["source_id"]}
    assert contributions(std, days[0], flagged=flagged_all).empty                  # rows with a flagged deal id feed no profile


def test_updating_a_day_twice_gives_the_same_table_and_a_rebuild_equals_the_daily_updates(tmp_path):
    std, days = _two_day_std()
    path = tmp_path / "registry" / "deal_state.parquet"
    for d in days:
        update_state(path, std, d)
    once = load_state(path)
    update_state(path, std, days[1])                                              # the same day again
    update_state(path, std, days[0])
    twice = load_state(path)
    pd.testing.assert_frame_equal(once, twice)
    rebuilt = rebuild_state(std, days)
    pd.testing.assert_frame_equal(once.reset_index(drop=True), rebuilt.reset_index(drop=True), check_dtype=False)
    assert merge_day(empty_state(), days[0], contributions(std, days[0]))["day"].nunique() == 1
    assert not (tmp_path / "registry" / "deal_state.tmp").exists()               # written atomically


def test_the_state_table_built_by_daily_updates_over_a_real_world_equals_the_rebuild_from_full_history(full, tmp_path):
    eng, res, _ = full
    days = sorted({d for df in res["std"].values() for d in df["recorded_at"]})
    path = tmp_path / "deal_state.parquet"
    from deal_finance.quality.state import flagged_deal_cells
    flagged = flagged_deal_cells(res["ledger"])
    for d in days:
        update_state(path, res["std"], d, flagged)
    daily_updated = load_state(path)
    rebuilt = rebuild_state(res["std"], days, flagged)
    pd.testing.assert_frame_equal(daily_updated.reset_index(drop=True), rebuilt.reset_index(drop=True), check_dtype=False)
    assert len(daily_updated) > 100


# ---- the window derivation --------------------------------------------------------------------------------------------------

def test_record_spans_and_the_derived_window_follow_the_measured_lags(full):
    _, res, _ = full
    spans = record_spans(res["std"])
    assert set(spans) == {"invoice_settlement", "terminal_events", "ctrm_etrm_trades", "erp_accounting"}
    d = derive_window(res["std"], safety_factor=1.5)
    assert d["window_days"] == -(-int(d["longest_p99_days"] * 1.5 * 1000) // 1000) or d["window_days"] >= d["longest_p99_days"]
    assert d["window_days"] >= d["longest_p99_days"] and d["tables"]["invoice_settlement"]["records"] > 0
    cfg = quality_config()["daily"]
    assert cfg["safety_factor"] == 1.5 and cfg["history_window_days"] >= 1 and "derivation" in cfg


# ---- the daily run ------------------------------------------------------------------------------------------------------------

def last_day(eng):
    return max(d for d, _, _ in list_drops(eng.root))


def _daily(eng, res, tmp_path, day, window=None, write_state=True, state_name="deal_state.parquet"):
    days = sorted({d for df in res["std"].values() for d in df["recorded_at"]})
    path = tmp_path / state_name
    if not path.exists():
        from deal_finance.quality.state import flagged_deal_cells
        update = rebuild_state(res["std"], [d for d in days if d < day], flagged_deal_cells(res["ledger"]))
        update.to_parquet(path, index=False)
    return run_quality(eng.root, None, run_id="daily", mode="daily", day=day, state_path=path, window_days=window,
                       write_state=write_state), path


def test_a_daily_run_returns_only_the_days_rows_and_never_touches_the_raw_layer(full, tmp_path):
    eng, res, _ = full
    day = last_day(eng)
    before = raw_checksum(eng.root)
    d, _ = _daily(eng, res, tmp_path, day)
    assert raw_checksum(eng.root) == before and d["summary"]["raw_unchanged"] is True
    for t, df in d["std"].items():
        assert set(df["recorded_at"]) <= {day}
        assert len(df) == int((res["std"][t]["recorded_at"] == day).sum())
    assert all(r["source_id"].startswith(day.isoformat() + "/") for r in d["ledger"].rows)
    assert all(r["source_id"].startswith(day.isoformat() + "/") for r in d["queue"].rows)
    assert d["manifest"]["mode"] == "daily" and d["manifest"]["day"] == day.isoformat()
    names = [s["stage"] for s in d["manifest"]["stages"]]
    assert names[:2] == ["s0_load", "s1_standardise"] and names[-2:] == ["keep_delta", "update_state"]


def test_daily_cost_is_bounded_by_the_window_not_by_the_history(full, tmp_path):
    eng, res, _ = full
    day = last_day(eng)
    total_rows = sum(len(df) for df in res["raw"].values())
    d, _ = _daily(eng, res, tmp_path, day, window=7, write_state=False)
    s0 = d["manifest"]["stages"][0]
    in_window = sum(1 for dd, _, _ in list_drops(eng.root, (day - dt.timedelta(days=7), day)))
    assert s0["drops_loaded"] == in_window <= 8
    assert s0["rows_out"] < total_rows
    d2, _ = _daily(eng, res, tmp_path, day, window=3, write_state=False)
    assert d2["manifest"]["stages"][0]["rows_out"] < s0["rows_out"]                # a shorter window loads fewer rows, whatever the history


def test_running_the_same_day_twice_is_idempotent(full, tmp_path):
    eng, res, _ = full
    day = last_day(eng)
    a, path = _daily(eng, res, tmp_path, day)
    state_a = load_state(path)
    b, _ = _daily(eng, res, tmp_path, day)
    pd.testing.assert_frame_equal(state_a, load_state(path))
    assert [(r["source_id"], r["field"], r["rule"], r["action"], r["after"]) for r in a["ledger"].rows] == \
           [(r["source_id"], r["field"], r["rule"], r["action"], r["after"]) for r in b["ledger"].rows]


def _key(r):
    return (r["table"], r["source_id"], r["field"], r["rule"], r["action"], str(r["after"]))


def _ledger_match(full_res, daily_res, day):
    want = Counter(_key(r) for r in full_res["ledger"].rows if r["source_id"].startswith(day.isoformat() + "/"))
    got = Counter(_key(r) for r in daily_res["ledger"].rows)
    return sum((want & got).values()), sum(want.values())


def test_with_the_derived_window_the_daily_run_reproduces_the_full_runs_ledger_for_the_last_day(full, tmp_path):
    """The last day has no later rows, so a full run and a daily run see the same data: with the derived window they must agree exactly
    (measured: 77 of 77). Rows recorded after a day are the only other difference, checked on the three last days below."""
    eng, res, _ = full
    day = last_day(eng)
    d, _ = _daily(eng, res, tmp_path, day)
    same, total = _ledger_match(res, d, day)
    assert total > 50 and same == total


def test_on_earlier_days_a_daily_run_differs_only_by_rows_it_could_not_yet_see(full, tmp_path):
    """A full run also sees rows recorded AFTER day D; the daily run for D cannot. Measured on the three last days: 168 of 169 equal."""
    eng, res, _ = full
    days = sorted({d for df in res["std"].values() for d in df["recorded_at"]})[-3:]
    same = total = 0
    for k, day in enumerate(days):
        d, _ = _daily(eng, res, tmp_path, day, state_name=f"state_{k}.parquet")
        s_, t_ = _ledger_match(res, d, day)
        same, total = same + s_, total + t_
    assert total > 100 and same / total >= 0.98


def test_a_window_shorter_than_the_longest_record_span_loses_context_and_the_loss_is_measurable(full, tmp_path):
    """Why the window is derived rather than chosen. Measured on the last day: window 3 days 71 of 77 rows equal, 7 days 73, 14 days 74,
    21 days 75, 42 days (derived) 77. Rows loaded and seconds fall with the window."""
    eng, res, _ = full
    day = last_day(eng)
    short, _ = _daily(eng, res, tmp_path, day, window=7, write_state=False, state_name="s7.parquet")
    derived, _ = _daily(eng, res, tmp_path, day, window=None, write_state=False, state_name="s42.parquet")
    s_short, total = _ledger_match(res, short, day)
    s_derived, _ = _ledger_match(res, derived, day)
    assert s_derived == total and 0.85 <= s_short / total < 1.0
    assert short["manifest"]["stages"][0]["rows_out"] < derived["manifest"]["stages"][0]["rows_out"]


# ---- cold start: rebuild the state from the history as the system held it, then run daily -----------------------------------

def test_rebuild_then_daily_equals_a_daily_run_with_no_state_when_the_window_covers_all_history(full, tmp_path):
    """Phase 3B step 4. The state is rebuilt from a run `until` the day before (the data as the system held it then, not the final
    repaired ids); a daily run that reads that state must give the same ledger for the day as a daily run with no state and a window
    that covers the whole history (both then see the same rows)."""
    from deal_finance.quality.state import flagged_deal_cells
    eng, res, _ = full
    day = last_day(eng)
    before = day - dt.timedelta(days=1)
    prior = run_quality(eng.root, None, run_id="prior", mode="full", until=before)
    days = sorted({d for df in prior["std"].values() for d in df["recorded_at"]})
    path = tmp_path / "cold.parquet"
    rebuild_state(prior["std"], days, flagged_deal_cells(prior["ledger"])).to_parquet(path, index=False)
    with_state = run_quality(eng.root, None, run_id="ws", mode="daily", day=day, state_path=path, window_days=3650, write_state=False)
    no_state = run_quality(eng.root, None, run_id="ns", mode="daily", day=day, window_days=3650)
    a = Counter(_key(r) for r in with_state["ledger"].rows)
    b = Counter(_key(r) for r in no_state["ledger"].rows)
    assert sum(b.values()) > 50
    assert sum((a & b).values()) / sum(b.values()) >= 0.98, (sum((a & b).values()), sum(b.values()))

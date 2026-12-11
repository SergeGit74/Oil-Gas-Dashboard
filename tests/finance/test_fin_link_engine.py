"""The linkage engine (checkpoint 3c): fitting, FX tolerance, subset-sum, each rule on hand-built records, and a real run."""
import datetime as dt

import numpy as np
import pandas as pd
import pytest
from q_helpers import CFG, std_for

from deal_finance.linkage import fs
from deal_finance.linkage.assign import subset_sum, truncate_nearest
from deal_finance.linkage.engine import run_linkage
from deal_finance.linkage.fx import derive_tolerance, ref_rates
from deal_finance.quality.ledger import CHANGING, Ledger
from deal_finance.quality.review import ReviewQueue

FXC = CFG["linkage"]["fx"]


# ---- Fellegi-Sunter -------------------------------------------------------------------------------------------------------------

def test_codes_round_trip_and_the_fallback_priors_follow_the_config():
    levels = (3, 2, 2, 3)
    arrays = [np.array([[2, 0]]), np.array([[1, 1]]), np.array([[0, 1]]), np.array([[2, 1]])]
    code = fs.codes_from_levels(arrays, levels)
    assert [fs.decode(int(c), levels) for c in code.ravel()] == [(2, 1, 0, 2), (0, 1, 1, 1)]
    m = fs.fallback_m(["amount", "name", "date", "deal"], levels, CFG["linkage"]["fallback_priors"], (0.6, 0.4))
    assert m[0].tolist() == pytest.approx([0.95 * 0.6, 0.95 * 0.4, 0.05]) and m[3].tolist() == [0.90, 0.07, 0.03]


def _synthetic_patterns(n_pairs=60000, n_true=300, seed=3):
    """Two independent agreeing features, true pairs agree with 0.95, non-matches with 0.02 and 0.05."""
    rng = np.random.default_rng(seed)
    truth = np.zeros(n_pairs, bool)
    truth[:n_true] = True
    a = np.where(truth, rng.random(n_pairs) > 0.95, rng.random(n_pairs) > 0.02).astype(int)
    b = np.where(truth, rng.random(n_pairs) > 0.90, rng.random(n_pairs) > 0.05).astype(int)
    pats, counts = np.unique(np.stack([a, b], axis=1), axis=0, return_counts=True)
    return pats, counts.astype(float)


def test_em_recovers_independent_features_and_passes_its_own_sanity_check():
    pats, counts = _synthetic_patterns()
    fit = fs.fit_and_choose(pats, counts, (2, 2), ["amount", "name"], 300, CFG)
    # EM is not claimed to be exact: with 300 true pairs among 60,000 it recovered m(agree) = 0.83 for a true 0.95 (a known bias)
    assert fit["estimator"] == "EM" and fit["ratio"] == pytest.approx(1.0, abs=0.35)
    assert fit["m_em"][0][0] > 0.75 > 0.05 > fit["u_em"][0][0] and fit["m_em"][1][0] > 0.75


def test_em_is_replaced_by_the_fallback_when_it_implies_far_more_links_than_there_are_records():
    pats, counts = _synthetic_patterns()
    fit = fs.fit_and_choose(pats, counts, (2, 2), ["amount", "name"], 40, CFG)          # 300 implied links for 40 left rows
    assert fit["estimator"] == "fallback" and "fallback priors used" in fit["why"] and fit["ratio"] > 1.5


# ---- FX -------------------------------------------------------------------------------------------------------------------------

def test_the_fx_tolerance_is_robust_to_damaged_amounts_and_floors_at_the_config_value():
    rng = np.random.default_rng(1)
    clean = rng.normal(0.002, 0.004, 200)
    damaged = np.array([18.7, 6.3, -0.999, 0.29])                  # scale slips and mis-pairs: the tail a p99 rule would measure
    t = derive_tolerance(np.concatenate([clean, damaged]), FXC)
    assert t["bias"] == pytest.approx(0.002, abs=0.002) and 0.005 < t["tolerance"] < 0.05
    assert derive_tolerance(np.zeros(50), FXC)["tolerance"] == FXC["tolerance_floor"]
    assert derive_tolerance(np.array([]), FXC) == {"bias": 0.0, "spread": 0.0, "tolerance": FXC["tolerance_floor"], "n": 0}


def test_reference_rates_are_an_as_of_lookup_and_usd_is_one():
    days = pd.date_range("2026-09-01", periods=5)
    tbl = pd.DataFrame({"currency": "EUR", "valid_date": days, "usd_per_unit": [1.1, 1.2, 1.3, 1.4, 1.5]})
    assert ref_rates(tbl, "EUR", [dt.date(2026, 9, 3), dt.date(2026, 9, 5)]).tolist() == [1.3, 1.5]
    assert np.isnan(ref_rates(tbl, "EUR", [dt.date(2026, 8, 1)])[0]) and ref_rates(tbl, "USD", [1, 2]).tolist() == [1.0, 1.0]


# ---- subset sum -----------------------------------------------------------------------------------------------------------------

def test_subset_sum_finds_unique_ambiguous_and_missing_sums():
    assert subset_sum([10000, 25050, 30000], 55050) == [(1, 2)]
    assert subset_sum([20000, 30000, 10000, 40000], 50000, 2) == [(0, 1), (2, 3)] or len(subset_sum([20000, 30000, 10000, 40000], 50000, 2)) == 2
    assert subset_sum([10000, 20000], 12345) == [] and subset_sum([], 100) == []
    assert subset_sum([5, 5, 5], 10, 5) and len(subset_sum([5, 5, 5], 10, 5)) == 3          # three equal pairs


def test_a_long_candidate_list_is_truncated_to_the_nearest_in_time_and_the_truncation_is_reported():
    kept, cut = truncate_nearest(list(range(25)), [abs(k - 12) for k in range(25)], 20)
    assert cut and len(kept) == 20 and 12 in kept and 0 not in kept and 24 not in kept
    assert truncate_nearest([1, 2, 3], [0, 0, 0], 20) == ([1, 2, 3], False)


# ---- the rules, on hand-built records --------------------------------------------------------------------------------------------

def inv(no, vendor, amount, deal="DL-1001", date="2026-09-01", line=1):
    return {"invoice_date": date, "invoice_no": no, "vendor": vendor, "deal_id": deal, "invoice_line": str(line), "service": "Freight",
            "quantity": "1", "unit": "MT", "rate": str(amount), "amount_usd": f"{amount:.2f}", "contract_rate": str(amount),
            "payment_status": "Open"}


def post(doc, vendor, amount, ccy="USD", deal="DL-1001", date="2026-09-03"):
    return {"posting_date": date, "document_no": doc, "deal_id": deal, "gl_account": "510200 Freight", "cost_center": "OPS01",
            "vendor_customer": vendor, "currency": ccy, "amount": f"{amount:.2f}", "dr_cr": "D", "period": date[:7],
            "description": "Final freight invoice"}


def pay(txn, party, amount, ccy="USD", date="2026-09-08", deal="DL-1001"):
    return {"value_date": date, "bank_txn_id": txn, "account": f"{ccy}-OPER", "currency": ccy, "debit_credit": "D", "amount": f"{amount:.2f}",
            "counterparty": party, "reference": "INV settlement", "deal_id": deal}


EUR_TABLE = pd.DataFrame({"currency": "EUR", "valid_date": pd.date_range("2026-06-01", periods=400), "usd_per_unit": 1.2})


def link(tables, fx=EUR_TABLE, **kw):
    std, _, _ = std_for(tables)
    ledger, queue = Ledger("t"), ReviewQueue("t")
    res = run_linkage(std, CFG, ledger, queue, fx, **kw)
    return std, ledger, queue, res


def by_left(res, ltype):
    df = res["links"]
    df = df[(df["link_type"] == ltype) & ~df["inherited"].astype(bool)]
    return {r.left_record: r for r in df.itertuples()}


def test_l3_links_exact_usd_and_foreign_amounts_and_leaves_a_mismatch_unlinked():
    tables = {"invoice_settlement": [inv("INV-1", "Acme Freight", 12000.00), inv("INV-2", "Euro Agency", 6000.00), inv("INV-3", "Acme Freight", 777.00)],
              "erp_accounting": [post("JE-1", "Acme Freight", 12000.00), post("JE-2", "Euro Agency", 5000.00, ccy="EUR"),
                                 post("JE-3", "Acme Freight", 9999.00)]}
    _, ledger, _, res = link(tables)
    got = by_left(res, "L3")
    assert got["INVL|INV-1|1.0"].right_record == "ERP|JE-1" and got["INVL|INV-1|1.0"].band == "auto"
    assert got["INVL|INV-2|1.0"].right_record == "ERP|JE-2" and got["INVL|INV-2|1.0"].band == "auto"          # 6000 USD = 5000 EUR at 1.2
    assert "INVL|INV-3|1.0" not in got and any(u["record"] == "INVL|INV-3|1.0" for u in res["unlinked"].to_dict("records"))
    assert res["summary"]["L3"]["estimator"] in ("EM", "fallback") and "estimator_why" in res["summary"]["L3"]
    rows = [r for r in ledger.rows if r["rule"] == "link.L3"]
    assert rows and {r["action"] for r in rows} <= {"link", "flag"} and not ({r["action"] for r in rows} & set(CHANGING))


def test_two_equally_good_candidate_records_make_a_review_link_not_an_auto_link():
    tables = {"invoice_settlement": [inv("INV-6", "Twin Co", 900.00)],
              "erp_accounting": [post("JE-6a", "Twin Co", 900.00), post("JE-6b", "Twin Co", 900.00)]}
    _, _, queue, res = link(tables)
    row_ = by_left(res, "L3")["INVL|INV-6|1.0"]
    assert row_.band == "review" and "only" in row_.reason and row_.margin < CFG["linkage"]["runner_up_margin"]
    assert [q["kind"] for q in queue.rows] == ["link"]


def test_one_to_one_a_posting_claimed_by_two_lines_goes_to_the_better_one_and_the_other_is_review():
    tables = {"invoice_settlement": [inv("INV-7", "Solo Co", 500.00, deal="DL-1001"), inv("INV-8", "Solo Co", 500.00, deal="DL-1099")],
              "erp_accounting": [post("JE-7", "Solo Co", 500.00, deal="DL-1001")]}
    _, _, _, res = link(tables)
    got = by_left(res, "L3")
    assert got["INVL|INV-7|1.0"].band == "auto"
    assert got["INVL|INV-8|1.0"].band == "review" and got["INVL|INV-8|1.0"].deal_conflict


def test_a_blank_deal_id_is_missing_not_a_disagreement_and_a_conflict_goes_to_review():
    base = {"invoice_settlement": [inv("INV-9", "Acme Freight", 4000.00, deal="DL-1001")]}
    blank = link({**base, "erp_accounting": [post("JE-9", "Acme Freight", 4000.00, deal="")]})[3]
    agree = link({**base, "erp_accounting": [post("JE-9", "Acme Freight", 4000.00, deal="DL-1001")]})[3]
    clash = link({**base, "erp_accounting": [post("JE-9", "Acme Freight", 4000.00, deal="DL-1002")]})[3]
    lb, la, lc = (by_left(r, "L3")["INVL|INV-9|1.0"] for r in (blank, agree, clash))
    assert (lb.band, la.band) == ("auto", "auto") and lb.deal_missing and not lb.deal_conflict and lb.pattern.endswith("1")
    assert la.pattern.endswith("0") and not la.deal_missing
    assert lc.band == "review" and lc.deal_conflict and lc.pattern.endswith("2")


def test_the_engine_never_writes_deal_ids_so_a_link_cannot_feed_back_into_the_same_pass():
    tables = {"invoice_settlement": [inv("INV-1", "A Co", 100.00, deal=""), inv("INV-2", "B Co", 200.00, deal="DL-1001")],
              "erp_accounting": [post("JE-1", "A Co", 100.00, deal="DL-1007"), post("JE-2", "B Co", 200.00, deal="")]}
    std, _, _ = std_for(tables)
    before = {t: int(pd.util.hash_pandas_object(df.astype(str), index=False).sum()) for t, df in std.items()}
    run_linkage(std, CFG, Ledger("t"), ReviewQueue("t"), EUR_TABLE)
    assert before == {t: int(pd.util.hash_pandas_object(df.astype(str), index=False).sum()) for t, df in std.items()}
    # and the same pairs are linked when every deal id is blank: the deal id is evidence, never required
    blank = {"invoice_settlement": [{**r, "deal_id": ""} for r in tables["invoice_settlement"]],
             "erp_accounting": [{**r, "deal_id": ""} for r in tables["erp_accounting"]]}
    pairs = lambda r: {(row_.left_record, row_.right_record) for row_ in r["links"].itertuples()}  # noqa: E731
    assert pairs(link(tables)[3]) == pairs(link(blank)[3])


def test_l4_assignment_single_sum_ambiguous_split_unexplained_and_open_only():
    posts = [post("JE-A", "Pay Co", 100.00), post("JE-B1", "Pay Co", 250.50), post("JE-B2", "Pay Co", 300.00),
             post("JE-C1", "Amb Co", 200.00), post("JE-C2", "Amb Co", 300.00), post("JE-C3", "Amb Co", 100.00), post("JE-C4", "Amb Co", 400.00),
             post("JE-Z", "Split Co", 1000.00), post("JE-U", "Lone Co", 80.00)]
    pays = [pay("B-1", "Pay Co", 100.00), pay("B-2", "Pay Co", 550.50), pay("B-3", "Pay Co", 100.00),         # B-3: JE-A already used
            pay("B-4", "Amb Co", 500.00),
            pay("B-5", "Split Co", 600.00, date="2026-09-08"), pay("B-6", "Split Co", 400.00, date="2026-09-12"),
            pay("B-7", "Lone Co", 123.45)]
    _, _, queue, res = link({"erp_accounting": posts, "bank_statements": pays})
    df = res["links"]
    df = df[df["link_type"] == "L4"]
    members = lambda rec: sorted(df[df["left_record"] == rec]["right_record"])  # noqa: E731
    band = lambda rec: set(df[df["left_record"] == rec]["band"])  # noqa: E731
    assert members("BANK|B-1") == ["ERP|JE-A"] and band("BANK|B-1") == {"auto"}
    assert members("BANK|B-2") == ["ERP|JE-B1", "ERP|JE-B2"] and band("BANK|B-2") == {"auto"}
    assert "BANK|B-3" not in set(df["left_record"])                                            # open only: JE-A was consumed by B-1
    assert band("BANK|B-4") == {"review"} and df[df["left_record"] == "BANK|B-4"]["ambiguous"].all()      # two subsets of 200+300 and 100+400
    assert members("BANK|B-5") == members("BANK|B-6") == ["ERP|JE-Z"] and band("BANK|B-5") == {"auto"}
    assert sorted(df[df["left_record"] == "BANK|B-5"]["share"].round(2)) == [0.6] and sorted(df[df["left_record"] == "BANK|B-6"]["share"].round(2)) == [0.4]
    un = {u["record"]: u for u in res["unlinked"].to_dict("records")}
    assert {"BANK|B-3", "BANK|B-7"} <= set(un) and any(q["kind"] == "unlinked" and q["source_id"].endswith("") for q in queue.rows)
    assert res["summary"]["L4"]["assignment"]["ambiguous"] == 1


def test_l4_counts_every_cap_hit_and_still_solves_from_the_nearest_candidates():
    posts = [post(f"JE-{k:02d}", "Big Co", 10.00 + k * 0.01, date=f"2026-09-{1 + k % 5:02d}") for k in range(22)]
    pays = [pay("B-1", "Big Co", round(sum(10.00 + k * 0.01 for k in (3, 4)), 2), date="2026-09-06")]
    _, _, _, res = link({"erp_accounting": posts, "bank_statements": pays})
    a = res["summary"]["L4"]["assignment"]
    assert a["cap_hits_single"] == 1 and a["max_candidates"] == 22 and res["summary"]["L4"]["cap_hits"] == 1
    assert res["summary"]["L4"]["subset_sum_cap"] == 20


def test_duplicates_inherit_their_originals_links_and_are_never_linked_themselves():
    tables = {"invoice_settlement": [inv("INV-1", "Acme Freight", 12000.00), inv("INV-1", "Acme Freight", 12000.00)],
              "erp_accounting": [post("JE-1", "Acme Freight", 12000.00)]}
    std, _, _ = std_for(tables)
    t = std["invoice_settlement"]
    assert list(t["dq_use"]) == [True, True]                                  # S1 alone does not mark duplicates: mark the second one
    t.loc[1, "dq_use"] = False
    t.loc[1, "dq_dup_of"] = t.loc[0, "row_key"]
    res = run_linkage(std, CFG, Ledger("t"), ReviewQueue("t"), EUR_TABLE)
    inh = res["links"][res["links"]["inherited"].astype(bool)]
    assert len(inh) == 1 and inh.iloc[0]["left_source_id"] == t.loc[1, "source_id"] and inh.iloc[0]["right_record"] == "ERP|JE-1"
    assert inh.iloc[0]["inherited_from"].startswith("L3|") and res["summary"]["inherited_links"] == 1
    assert len(res["links"][~res["links"]["inherited"].astype(bool)]) == 1


def test_a_record_whose_counterpart_may_lie_before_the_window_is_reported_outside_window():
    tables = {"bank_statements": [pay("B-1", "Old Co", 55.00, date="2026-09-02")]}
    day = dt.date(2026, 9, 10)
    std, _, _ = std_for(tables)
    std["bank_statements"]["recorded_at"] = day
    res = run_linkage(std, CFG, Ledger("t"), ReviewQueue("t"), EUR_TABLE, delta_day=day, window_start=dt.date(2026, 9, 5))
    un = res["unlinked"].iloc[0]
    assert un["outside_window_possible"] and res["summary"]["outside_window_possible"] == 1
    full = run_linkage(std, CFG, Ledger("t"), ReviewQueue("t"), EUR_TABLE)
    assert not full["unlinked"].iloc[0]["outside_window_possible"]


# ---- on a real run --------------------------------------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def linked(built_no_scans):
    from deal_finance.quality.run import run_quality
    eng, _ = built_no_scans
    return eng, run_quality(eng.root, None, run_id="lk", stages=("names", "ids", "deals", "links"))


def test_a_real_run_has_a_linkage_stage_in_the_manifest_and_reports_the_estimator_cap_hits_and_bands_per_type(linked):
    _, res = linked
    stages = [s["stage"] for s in res["manifest"]["stages"]]
    assert stages[-1] == "s4_linkage" and res["manifest"]["stages"][-1]["seconds"] >= 0 and res["manifest"]["stages"][-1]["rows_out"] > 100
    lk = res["summary"]["linkage"]
    for t in ("L3", "L4", "L6", "L1"):
        assert lk[t]["estimator"] in ("EM", "fallback") and "estimator_why" in lk[t] and lk[t]["lag_band"][0] <= lk[t]["lag_band"][1]
        assert lk[t]["auto"] + lk[t]["review"] + lk[t]["unlinked"] >= lk[t]["left_records"] * 0.9
        assert lk[t]["auto"] > 0
    assert "cap_hits" in lk["L4"] and lk["L4"]["subset_sum_cap"] == 20 and "assignment" in lk["L4"]
    assert set(lk["L3"]["fx"]) == {"AED", "EUR"} and all(v["tolerance"] >= 0.001 for v in lk["L3"]["fx"].values())
    assert res["summary"]["raw_unchanged"] is True


def test_link_ledger_rows_change_no_value_and_every_review_link_is_in_the_queue(linked):
    _, res = linked
    rows = [r for r in res["ledger"].rows if r["rule"].startswith("link.")]
    assert rows and {r["action"] for r in rows} <= {"link", "flag"} and not ({r["action"] for r in rows} & set(CHANGING))
    links = res["links"]["links"]
    own_review = links[(links["band"] == "review") & ~links["inherited"].astype(bool)]
    queued = {(q["source_id"], q["field"]) for q in res["queue"].rows if q["kind"] == "link"}
    carriers = {(r.left_source_id if r.carrier == "left" else r.right_source_id, f"link:{r.link_type}") for r in own_review.itertuples()}
    assert carriers and carriers <= queued
    assert sum(r["action"] == "link" for r in rows) == int(((links["band"] == "auto")).sum())


def test_every_duplicate_of_a_linked_record_inherits_its_links_on_a_real_run(linked):
    _, res = linked
    std = res["std"]
    links = res["links"]["links"]
    inherited = links[links["inherited"].astype(bool)]
    assert len(inherited) > 0
    dups = {}
    for t, df in std.items():
        if "dq_dup_of" in df.columns:
            d = df[(~df["dq_use"]) & (df["dq_dup_of"] != "")]
            dups.update({sid: orig for sid, orig in zip(d["source_id"], d["dq_dup_of"])})
    carrier_sids = set(inherited["left_source_id"]) | set(inherited["right_source_id"])
    assert carrier_sids & set(dups)                                           # inherited links sit on duplicate rows
    for r in inherited.itertuples():
        sid = r.left_source_id if r.carrier == "left" else r.right_source_id
        assert sid in dups and r.inherited_from and r.link_id.endswith("|dup|" + sid)
    # and no duplicate is ever linked as an original
    own = links[~links["inherited"].astype(bool)]
    assert not (set(own["left_source_id"]) | set(own["right_source_id"])) & set(dups)


def test_a_second_run_gives_the_same_links(linked, built_no_scans):
    from deal_finance.quality.run import run_quality
    eng, res = linked
    again = run_quality(eng.root, None, run_id="lk", stages=("names", "ids", "deals", "links"))
    cols = ["link_id", "band", "p_used", "estimator", "pattern"]
    pd.testing.assert_frame_equal(res["links"]["links"][cols].reset_index(drop=True), again["links"]["links"][cols].reset_index(drop=True))


def test_a_daily_run_with_links_returns_only_the_days_links_and_reports_the_window(linked, tmp_path):
    from deal_finance.quality.load import list_drops
    from deal_finance.quality.run import run_quality
    eng, full = linked
    day = max(d for d, _, _ in list_drops(eng.root))
    daily = run_quality(eng.root, None, run_id="dl", stages=("names", "ids", "deals", "links"), mode="daily", day=day, window_days=14)
    links = daily["links"]["links"]
    assert len(links) > 0 and set(links["recorded_on"]) == {day}
    assert all(r["source_id"].startswith(day.isoformat() + "/") for r in daily["ledger"].rows)
    assert "s4_linkage" in [x["stage"] for x in daily["manifest"]["stages"]] and daily["summary"]["linkage"]["L3"]["lag_band"]
    assert "outside_window_possible" in daily["summary"]["linkage"]
    # compared with the full run's links carried on the same day (a window of 14 days sees less context: the overlap is MEASURED, not asserted exact)
    f = full["links"]["links"]
    f = f[(f["recorded_on"] == day) & ~f["inherited"].astype(bool)]
    d = links[~links["inherited"].astype(bool)]
    same = len(set(f["link_id"]) & set(d["link_id"]))
    print("DAILY-VS-FULL links on", day, ": full", len(f), "daily", len(d), "same", same)
    assert same / max(1, len(f)) >= 0.6


# ---- L6 split receipts ------------------------------------------------------------------------------------------------------------

def trade(tid, party, qty, price, ttype="Physical Sale", date="2026-09-01", deal="DL-1001"):
    return {"trade_id": tid, "deal_id": deal, "trade_date": date, "trade_type": ttype, "commodity": "Naphtha", "counterparty": party,
            "quantity_mt": str(qty), "price_usd_mt": f"{price:.2f}", "pricing_basis": "Fixed", "status": "Settled"}


def settle(txn, party, amount, date="2026-09-12", dc="C", deal="DL-1001"):
    return {"value_date": date, "bank_txn_id": txn, "account": "USD-OPER", "currency": "USD", "debit_credit": dc, "amount": f"{amount:.2f}",
            "counterparty": party, "reference": "Deal settlement", "deal_id": deal}


def test_l6_a_split_receipt_links_both_parts_to_the_trade_line_and_an_exact_receipt_still_links_alone():
    trades = [trade("TR-1", "Buyer Co", 10000, 500.00), trade("TR-2", "Buyer Co", 4000, 450.00), trade("TR-3", "Other Co", 3000, 400.00)]
    settles = [settle("S-1", "Buyer Co", 1800000.00),                                   # TR-2 whole
               settle("S-2", "Buyer Co", 3500000.00, date="2026-09-12"), settle("S-3", "Buyer Co", 1500000.00, date="2026-09-16"),   # TR-1 in two parts
               settle("S-4", "Other Co", 777.00)]                                        # nothing explains it
    _, _, queue, res = link({"ctrm_etrm_trades": trades, "bank_statements": settles})
    df = res["links"]
    df = df[df["link_type"] == "L6"]
    for_ = lambda rec: sorted(df[df["left_record"] == rec]["right_record"])  # noqa: E731
    assert for_("BANK|S-1") == ["TRD|TR-2"]
    assert for_("BANK|S-2") == for_("BANK|S-3") == ["TRD|TR-1"]
    assert set(df[df["left_record"].isin(["BANK|S-2", "BANK|S-3"])]["band"]) == {"auto"}
    sh = {r: float(df[df["left_record"] == r]["share"].iloc[0]) for r in ("BANK|S-2", "BANK|S-3")}
    assert sh["BANK|S-2"] == pytest.approx(0.7) and sh["BANK|S-3"] == pytest.approx(0.3)
    assert "BANK|S-4" in {u["record"] for u in res["unlinked"].to_dict("records")}
    a = res["summary"]["L6"]["assignment"]
    assert a["split"] == 2 and a["unexplained"] == 1 and "cap_hits" in res["summary"]["L6"] and a["ambiguous"] == 0
    assert any(q["kind"] == "unlinked" and q["field"] == "link:L6" for q in queue.rows)


def test_l6_two_open_trade_lines_that_give_the_same_split_sum_make_a_review_link_and_consume_nothing():
    trades = [trade("TR-1", "Buyer Co", 1000, 500.00), trade("TR-2", "Buyer Co", 1000, 500.00)]       # two equal lines of 500,000
    settles = [settle("S-1", "Buyer Co", 350000.00), settle("S-2", "Buyer Co", 150000.00, date="2026-09-15")]
    _, _, _, res = link({"ctrm_etrm_trades": trades, "bank_statements": settles})
    df = res["links"]
    df = df[df["link_type"] == "L6"]
    # the first solution is carried as a provisional REVIEW link (one line per settlement); the other equal line is not linked or consumed
    assert len(df) == 2 and set(df["band"]) == {"review"} and df["ambiguous"].all() and df["right_record"].nunique() == 1
    assert res["summary"]["L6"]["assignment"]["ambiguous"] >= 1


def test_l6_a_trade_line_already_linked_is_not_reused_by_a_split_pair():
    trades = [trade("TR-1", "Buyer Co", 1000, 500.00)]
    settles = [settle("S-1", "Buyer Co", 500000.00), settle("S-2", "Buyer Co", 350000.00, date="2026-09-13"),
               settle("S-3", "Buyer Co", 150000.00, date="2026-09-15")]
    _, _, _, res = link({"ctrm_etrm_trades": trades, "bank_statements": settles})
    df = res["links"]
    df = df[(df["link_type"] == "L6") & (df["band"] == "auto")]
    assert set(df["left_record"]) == {"BANK|S-1"}                                              # S-2 + S-3 would also sum to TR-1: it is taken
    assert {u["record"] for u in res["unlinked"].to_dict("records")} >= {"BANK|S-2", "BANK|S-3"}


# ---- a missing date (checkpoint 3d finding: it used to become the integer minimum) ---------------------------------------------------

def _lots(n, with_undated=False):
    trades, voyages = [], []
    for k in range(n):
        q = 1000 + 10 * k
        trades.append(trade(f"TR-{k:03d}", "Buyer Co", q, 500.00, ttype="Physical Purchase", date="2026-09-01", deal=f"DL-{1000 + k}"))
        voyages.append({"event_time": f"2026-09-{5 + k % 3:02d} 06:00:00", "terminal": "T", "vessel": "MV X", "voyage_id": f"VYG-{k:03d}",
                        "deal_id": f"DL-{1000 + k}", "event": "Arrival", "quantity_mt": str(q), "laytime_allowed_hr": "24", "status": "Final",
                        "actual_operation_hr": "20"})
    if with_undated:
        voyages.append({**voyages[0], "event_time": "", "voyage_id": "VYG-UND", "deal_id": "DL-1000"})
    return trades, voyages


def test_a_record_with_a_missing_date_never_links_and_does_not_move_the_learned_lag_band():
    t, v = _lots(30)
    _, _, _, base = link({"ctrm_etrm_trades": t, "terminal_events": v})
    t2, v2 = _lots(30, with_undated=True)
    _, _, _, res = link({"ctrm_etrm_trades": t2, "terminal_events": v2})
    assert base["summary"]["L1"]["lag_band_learned"] and res["summary"]["L1"]["lag_band"] == base["summary"]["L1"]["lag_band"]
    assert not any(str(r).endswith("VYG-UND") for r in res["links"]["right_record"])
    assert res["summary"]["L1"]["lag_band"][1] < 100                                  # not an integer-minimum artefact



def test_the_work_limit_stops_the_split_search_reports_it_and_never_raises(built_no_scans):
    """Phase 3B step 6: a limit of one microsecond must give a normal result with work_limit_hit set; the default run does not hit it."""
    import copy

    from deal_finance.quality.run import quality_config, run_quality
    eng, _ = built_no_scans
    cfg = copy.deepcopy(quality_config())
    assert cfg["linkage"]["work_limit_seconds"] == 600
    cfg["linkage"]["work_limit_seconds"] = 1e-9
    res = run_quality(eng.root, None, run_id="wl", stages=("names", "ids", "deals", "links"), cfg=cfg)
    assert res["summary"]["stage_counts"]["links"]["work_limit_hit"] is True
    assert res["manifest"]["stages"][-1]["linkage"]["L6"]["work_limit_hit"] is True
    assert res["manifest"]["stages"][-1]["rows_out"] > 100                      # the exact passes still linked records

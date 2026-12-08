"""The clean world: control totals tie out before any mess, lifecycle realism, determinism, weekday pattern."""
import datetime as dt
from collections import Counter, defaultdict

import pytest

from deal_finance.synthetic import lifecycle as lc
from deal_finance.synthetic.spec import load_spec
from deal_finance.synthetic.world import World

START = dt.date(2026, 9, 9)


@pytest.fixture(scope="module")
def clean_world():
    spec = load_spec(overrides={"daily_rows": 160, "baseline": {"days": 14, "warmup_days": 10}}, use_env=False).without_defects()
    w = World(spec, 3, START)
    deals = []
    d = w.world_start
    while d <= START + dt.timedelta(days=13):
        for idx, kind, ordinal in w.deals_created(d):
            deals.append((kind, w.deal_rows(idx, d, kind, ordinal)))
        d += dt.timedelta(days=1)
    return w, deals


def rows_of(deals, table, kinds=None):
    return [r for _, d in deals for r in d.tables[table] if kinds is None or r["_kind"] in kinds]


def test_the_world_is_not_trivial(clean_world):
    w, deals = clean_world
    assert len(deals) > 40
    counts = {t: len(rows_of(deals, t)) for t in lc.TABLES}
    assert all(v > 20 for v in counts.values()), counts


def test_invoice_lines_equal_quantity_times_rate_and_the_contract_rate(clean_world):
    _, deals = clean_world
    inv = rows_of(deals, "invoice_settlement", {"base"})
    assert inv
    for r in inv:
        assert r["amount_usd"] == pytest.approx(round(r["quantity"] * r["rate"], 2), abs=0.011)
        assert r["rate"] == r["contract_rate"], r["_uid"]


def test_erp_invoice_postings_tie_to_invoices_after_fx(clean_world):
    w, deals = clean_world
    by_uid = {r["_uid"]: r for r in rows_of(deals, "invoice_settlement")}
    posts = [r for r in rows_of(deals, "erp_accounting") if r.get("_ref")]
    assert len(posts) > 30
    for p in posts:
        inv = by_uid[p["_ref"]]
        usd = p["amount"] * w.market.usd_per_unit(p["currency"], inv["invoice_date"])
        assert usd == pytest.approx(inv["amount_usd"], abs=0.02 * max(1.0, w.market.usd_per_unit(p["currency"], START)) + 0.01)
        assert p["deal_id"] == inv["deal_id"] and p["dr_cr"] == "D"


def test_bank_payments_equal_the_erp_amounts_they_settle(clean_world):
    _, deals = clean_world
    erp_by_ref = {r["_ref"]: r for r in rows_of(deals, "erp_accounting") if r.get("_ref")}
    units = defaultdict(list)
    for b in rows_of(deals, "bank_statements"):
        if b.get("_pays"):
            units[tuple(b["_pays"])].append(b)
    assert units
    for refs, tranches in units.items():
        paid = sum(t["amount"] for t in tranches)
        owed = sum(erp_by_ref[u]["amount"] for u in refs)
        assert paid == pytest.approx(owed, abs=0.02 * len(refs) + 0.02)
        assert len({t["currency"] for t in tranches}) == 1 and all(t["account"].startswith(t["currency"]) for t in tranches)


def test_demurrage_follows_terminal_hours_and_laytime(clean_world):
    _, deals = clean_world
    checked = 0
    for _, d in deals:
        term = d.tables["terminal_events"]
        final = {}
        for r in sorted(term, key=lambda r: r["_rec"]):
            if r["status"] in ("Final", "Corrected"):
                final[r["voyage_id"]] = r
        dem = [r for r in d.tables["invoice_settlement"] if r["service"] == "Demurrage" and r["_kind"] == "base"]
        expected = sorted(round((r["actual_operation_hr"] - r["laytime_allowed_hr"]) / 24, 2)
                          for r in final.values() if r["actual_operation_hr"] > r["laytime_allowed_hr"])
        assert sorted(x["quantity"] for x in dem) == expected
        checked += len(dem)
    assert checked > 5


def test_referential_integrity_every_deal_id_resolves(clean_world):
    _, deals = clean_world
    ids = {r["deal_id"] for r in rows_of(deals, "ctrm_etrm_trades")}
    for t in ("erp_accounting", "invoice_settlement", "bank_statements", "terminal_events"):
        assert {r["deal_id"] for r in rows_of(deals, t)} <= ids


def test_unique_keys_for_every_row_version(clean_world):
    _, deals = clean_world
    for t in lc.TABLES:
        uids = [r["_uid"] for r in rows_of(deals, t)]
        assert len(uids) == len(set(uids)), t
    bank = [r["bank_txn_id"] for r in rows_of(deals, "bank_statements")]
    assert len(bank) == len(set(bank))
    docs = [r["document_no"] for r in rows_of(deals, "erp_accounting")]
    assert len(docs) == len(set(docs))
    trade_ids = {r["trade_id"] for r in rows_of(deals, "ctrm_etrm_trades")}
    lines = {(r["deal_id"], r["trade_id"]) for r in rows_of(deals, "ctrm_etrm_trades")}
    assert len(trade_ids) == len(lines)                      # a trade_id belongs to exactly one deal


def test_lifecycle_realism_late_invoices_true_ups_reversals_partials_and_never_trued_up(clean_world):
    _, deals = clean_world
    inv = rows_of(deals, "invoice_settlement", {"base"})
    assert any((r["_rec"] - r["invoice_date"]).days >= 10 for r in inv)          # invoices arriving late
    assert any(r["_rec"] > r["invoice_date"] for r in inv) and all(r["_rec"] >= r["invoice_date"] for r in inv)
    erp = rows_of(deals, "erp_accounting")
    assert any(r["document_no"].endswith("-REV") for r in erp)                     # reversal postings
    desc = Counter(r["description"] for r in erp)
    assert desc["Freight accrual"] > 0 and desc["Final freight invoice"] > 0 and desc["FX revaluation"] > 0
    accrued = {r["deal_id"] for r in erp if r["description"] == "Freight accrual"}
    reversed_ = {r["deal_id"] for r in erp if r["document_no"].endswith("-REV") and r["description"] == "Freight accrual"}
    assert accrued - reversed_                                                     # some accruals are never trued up
    assert any(r["payment_status"] == "Paid" for r in rows_of(deals, "invoice_settlement", {"status_update"}))
    pays = Counter(tuple(b["_pays"]) for b in rows_of(deals, "bank_statements") if b.get("_pays"))
    assert any(n == 2 for n in pays.values())                                      # an invoice paid in two parts
    assert any(len(k) > 1 for k in pays)                                           # one movement paying several lines
    term = rows_of(deals, "terminal_events")
    assert {"Provisional", "Final"} <= {r["status"] for r in term}


def test_corrected_terminal_rows_supersede_final_ones(clean_world):
    _, deals = clean_world
    corrected = [r for r in rows_of(deals, "terminal_events") if r["status"] == "Corrected"]
    for c in corrected:
        finals = [r for r in rows_of(deals, "terminal_events") if r["status"] == "Final" and r["voyage_id"] == c["voyage_id"]]
        assert finals and finals[0]["_rec"] < c["_rec"] and finals[0]["actual_operation_hr"] != c["actual_operation_hr"]


def test_buy_and_sell_prices_follow_the_pricing_rules(clean_world):
    w, deals = clean_world
    floating = 0
    for _, d in deals:
        trades = d.tables["ctrm_etrm_trades"]
        for r in trades:
            if r["status"] == "Amended" and r["trade_type"] in ("Physical Purchase", "Physical Sale"):
                first = next(x for x in trades if x["trade_id"] == r["trade_id"] and x["_uid"].endswith(f"|{r['trade_date']}")
                             or x["trade_id"] == r["trade_id"] and x["status"] in ("Provisional", "Confirmed"))
                assert first["status"] == "Provisional" and r["_rec"] > first["_rec"]
                assert r["pricing_basis"] != "Open"            # an Open price is fixed when it is amended
                floating += 1
    assert floating > 20


def test_deal_generation_is_deterministic():
    spec = load_spec(use_env=False).without_defects()
    a = World(spec, 9, START).deal_rows(5, START, "NORMAL", 0)
    b = World(spec, 9, START).deal_rows(5, START, "NORMAL", 0)
    assert a.tables == b.tables and a.anomalies == b.anomalies
    c = World(spec, 10, START).deal_rows(5, START, "NORMAL", 0)
    assert a.tables != c.tables


def test_weekday_multipliers_drive_how_many_deals_are_created():
    spec = load_spec(overrides={"daily_rows": 400}, use_env=False).without_defects()
    w = World(spec, 21, START)
    per_wd = defaultdict(list)
    d = w.world_start
    for _ in range(200):
        per_wd[d.weekday()].append(w.count(d)["normal"])
        d += dt.timedelta(days=1)
    mean = {k: sum(v) / len(v) for k, v in per_wd.items()}
    weekday_mean = sum(mean[k] for k in range(5)) / 5
    weekend_mean = (mean[5] + mean[6]) / 2
    mult = spec.weekday("trades")
    expected = (mult[5] + mult[6]) / 2 / (sum(mult[:5]) / 5)
    assert weekend_mean / weekday_mean == pytest.approx(expected, abs=0.18)
    assert weekend_mean < weekday_mean


def test_calibration_hits_the_daily_row_target_in_steady_state():
    spec = load_spec(overrides={"daily_rows": 250}, use_env=False).without_defects()
    w = World(spec, 5, START)
    totals = []
    day = START + dt.timedelta(days=60)           # far from the opening load: lifecycle is in steady state
    for n in range(14):
        d = day + dt.timedelta(days=n)
        drop = w.clean_drop(d)
        totals.append(sum(len(v) for v in drop.tables.values()))
    avg = sum(totals) / len(totals)
    assert 0.7 * 250 < avg < 1.3 * 250, avg


def test_events_only_days_create_no_new_deals():
    spec = load_spec(use_env=False).without_defects()
    w = World(spec, 5, START)
    day = START + dt.timedelta(days=20)
    assert w.count(day)["normal"] >= 0
    w.set_events_only(day, True)
    assert w.count(day) == {"term": 0, "peer": 0, "normal": 0}
    w.set_events_only(day, False)
    assert w.count(day)["normal"] == World(spec, 5, START).count(day)["normal"]


def test_voyage_ids_belong_to_exactly_one_deal(clean_world):
    """Regression: a 4-lot deal used to collide with the next deal's first voyage id (ids were allocated three per deal)."""
    _, deals = clean_world
    owner = {}
    for _, d in deals:
        for r in d.tables["terminal_events"]:
            assert owner.setdefault(r["voyage_id"], r["deal_id"]) == r["deal_id"], r["voyage_id"]
    assert any(k for k, _ in deals if k == "TERM")                                 # the 4-lot scenario deal is in the set


def test_sample_rates_profile_reaches_the_observed_invoice_anomaly_rates():
    """Regression: rate and amount anomalies used to share one roll, so 60% rate left at most 40% for amount (98% configured)."""
    spec = load_spec(overrides={"profile": "sample_rates", "daily_rows": 300}, use_env=False)
    w = World(spec, 8, START)
    lines = rate = amount = both = 0
    d = w.world_start
    while d <= START:
        for idx, kind, ordinal in w.deals_created(d):
            if kind != "NORMAL":
                continue
            deal = w.deal_rows(idx, d, kind, ordinal)
            by = {}
            for a in deal.anomalies:
                for u in a["uids"]:
                    by.setdefault(u, set()).add(a["type"])
            for r in deal.tables["invoice_settlement"]:
                if r["_kind"] != "base" or ":dup" in r["_uid"]:
                    continue
                lines += 1
                t = by.get(r["_uid"], set())
                rate += "invoice_rate_vs_contract" in t
                amount += "invoice_amount_vs_qty_rate" in t
                both += {"invoice_rate_vs_contract", "invoice_amount_vs_qty_rate"} <= t
        d += dt.timedelta(days=1)
    assert lines > 250
    assert rate / lines == pytest.approx(0.60, abs=0.07) and amount / lines == pytest.approx(0.98, abs=0.04)
    assert both / lines > 0.5                                            # mostly together, as in the sample files


def test_the_terminal_weekday_multiplier_is_applied_to_bill_of_lading_dates():
    """Regression: weekday_multipliers.terminal was configured but never used (observed weekend/weekday ratio 1.0)."""
    spec = load_spec(overrides={"daily_rows": 400}, use_env=False).without_defects()
    w = World(spec, 4, START)
    per_wd = Counter()
    d = w.world_start
    for _ in range(120):
        for idx, kind, ordinal in w.deals_created(d):
            if kind == "NORMAL":
                for lot_day in {r["event_time"].date() for r in w.deal_rows(idx, d, kind, ordinal).tables["terminal_events"]
                                if r["event"] == "Arrival"}:
                    per_wd[lot_day.weekday()] += 1
        d += dt.timedelta(days=1)
    mult = spec.weekday("terminal")
    expected = (mult[5] + mult[6]) / 2 / (sum(mult[:5]) / 5)
    observed = ((per_wd[5] + per_wd[6]) / 2) / (sum(per_wd[k] for k in range(5)) / 5)
    assert observed == pytest.approx(expected, abs=0.15) and observed < 0.9


def test_expected_anomaly_rates_match_the_settings_per_created_fortnight():
    """The related-party and reallocation anomalies were reported at about twice their nominal rate. That was a measuring error
    (anomalies recorded in a 14-day window include deals created in the warm-up); per 14 days of deal CREATION they match."""
    from deal_finance.synthetic.world import expected_anomalies_per_fortnight
    spec = load_spec(use_env=False)
    w = World(spec, 20260101, START)
    counts = Counter()
    n_days = 300
    d = w.world_start
    for _ in range(n_days):
        for idx, kind, ordinal in w.deals_created(d):
            if kind == "NORMAL":
                for a in w.deal_rows(idx, d, kind, ordinal).anomalies:
                    if a["type"] in ("related_party_off_market", "net_zero_reallocation") and not a["scenario"]:
                        counts[a["type"]] += 1
        d += dt.timedelta(days=1)
    expected = expected_anomalies_per_fortnight(spec, 20260101)
    for kind, per_14 in expected.items():
        mean = per_14 * n_days / 14
        assert abs(counts[kind] - mean) < 4 * mean ** 0.5 + 1, (kind, counts[kind], mean)
    assert "related_party_per_fortnight" not in spec.raw["profiles"]["realistic_rates"]["anomaly"]   # no decorative setting left


def test_the_trade_date_weekday_multiplier_is_applied_to_deal_creation():
    """A 13-day baseline shows no weekend dip in trade lines (about 5 deals a day, one or two days per weekday: noise). Over 300
    created days the dip is there and matches the multipliers: this is not a bug."""
    spec = load_spec(use_env=False).without_defects()
    w = World(spec, 3, START)
    per, days = Counter(), Counter()
    d = w.world_start
    for _ in range(300):
        per[d.weekday()] += w.count(d)["normal"]
        days[d.weekday()] += 1
        d += dt.timedelta(days=1)
    wk = sum(per[k] for k in range(5)) / sum(days[k] for k in range(5))
    we = sum(per[k] for k in (5, 6)) / sum(days[k] for k in (5, 6))
    m = spec.weekday("trades")
    assert we / wk == pytest.approx((m[5] + m[6]) / 2 / (sum(m[:5]) / 5), abs=0.08)

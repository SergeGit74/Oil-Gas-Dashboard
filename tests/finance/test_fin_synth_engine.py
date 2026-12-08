"""The engine end to end: reproducible, idempotent, every defect accounted for, scans, cap, anchoring, real prices."""
import csv
import datetime as dt
import json
import re
from collections import Counter

import pytest
from synth_helpers import END, SEED, small_spec

from deal_finance import registry
from deal_finance.evaluation import truth_reader as tr
from deal_finance.synthetic import tables
from deal_finance.synthetic.runner import Engine, IntegrityError

ONE = dt.timedelta(days=1)


def read_csv(folder, table):
    with open(folder / tables.FILE_NAMES[table], newline="", encoding="utf-8") as f:
        rows = list(csv.reader(f))
    return rows[0], rows[1:]


# ---- reproducibility and idempotence -------------------------------------------------------------

def test_history_baseline_and_batch_layout_registry_and_the_frozen_cap_base(built):
    eng, infos = built
    days = [i.day for i in infos]
    warm = eng.spec.warmup_days
    assert days[0] == END - 5 * ONE - warm * ONE
    assert [i.kind for i in infos] == ["history"] * warm + ["baseline"] * 6 + ["batch"] * 2
    assert all(i.path.parent.name == {"history": "history", "baseline": "baseline", "batch": "batches"}[i.kind] for i in infos)
    for i in infos:
        for t, name in tables.FILE_NAMES.items():
            header, rows = read_csv(i.path, t)
            assert tuple(header) == tables.columns(t)
    reg = registry.read("synthetic_baseline", eng.reg).iloc[0]
    assert reg["history_start"] == days[0].isoformat() and int(reg["warmup_days"]) == warm
    counts = json.loads((eng.root / "baseline_counts.json").read_text(encoding="utf-8"))
    # the cap base: every row recorded from the history start through the baseline end, history and baseline drops together
    in_base = [i for i in infos if i.kind in ("history", "baseline")]
    assert counts["n_rows"] == int(reg["n_rows"]) == sum(i.n_rows for i in in_base) == eng.baseline_rows()
    assert counts["history_rows"] == sum(i.n_rows for i in infos if i.kind == "history")
    assert counts["baseline_rows"] == sum(i.n_rows for i in infos if i.kind == "baseline")
    assert counts["history_rows"] + counts["baseline_rows"] == counts["n_rows"]
    assert counts["days"] == warm + 6 and set(counts["per_day"]) == {i.day.isoformat() for i in in_base}
    assert "cap base" in counts["definition"]
    assert eng.cap_rows() == pytest.approx(eng.spec.max_total_multiplier * counts["n_rows"])
    batches = registry.read("synthetic_batches", eng.reg)
    assert len(batches) == len(infos) and dict(zip(batches["batch_id"], batches["checksum"])) == {
        i.day.isoformat(): i.checksum for i in infos}
    assert dict(zip(batches["batch_id"], batches["kind"])) == {i.day.isoformat(): i.kind for i in infos}


def test_there_is_no_opening_load_every_row_sits_in_the_drop_of_its_recorded_date(built):
    """Regression for the single-timestamp opening load: the warm-up days are ordinary drops that fill up gradually."""
    _, infos = built
    history = [i.n_rows for i in infos if i.kind == "history"]
    later = sorted(i.n_rows for i in infos if i.kind in ("baseline", "batch"))
    median_later = later[len(later) // 2]
    assert max(i.n_rows for i in infos) < 3 * median_later                    # the old opening drop was about 10 times a normal day
    assert history[0] < history[-1]                                           # the world fills up over the warm-up


def test_the_trades_layout_has_deal_id_and_the_sample_columns_in_order(built):
    _, infos = built
    header, _ = read_csv(infos[0].path, "ctrm_etrm_trades")
    assert header[:3] == ["trade_id", "deal_id", "trade_date"] and "laytime_hours" in header


def test_same_seed_same_bytes_different_seed_different_bytes(built, tmp_path):
    eng, infos = built
    again = Engine(small_spec(), seed=SEED, synth_root=tmp_path / "s", registry_root=tmp_path / "r")
    first_days = again.build_through(infos[7].day)                           # a few ramp-up days, with scans from the first ones
    assert [i.checksum for i in first_days] == [i.checksum for i in infos[:8]]
    other = Engine(small_spec(), seed=SEED + 100, synth_root=tmp_path / "s2", registry_root=tmp_path / "r2")
    assert other.build_through(infos[7].day)[7].checksum != infos[7].checksum


def test_rerunning_a_day_reuses_the_stored_drop_and_a_tampered_drop_is_refused(built):
    eng, infos = built
    again = eng.build_day(infos[2].day)
    assert again.reused and again.checksum == infos[2].checksum
    target = infos[3].path / tables.FILE_NAMES["bank_statements"]
    original = target.read_bytes()
    try:
        target.write_bytes(original + b"x\n")
        with pytest.raises(IntegrityError):
            eng.build_day(infos[3].day)
    finally:
        target.write_bytes(original)
    assert eng.build_day(infos[3].day).reused


def test_days_must_be_built_in_order(tmp_path):
    eng = Engine(small_spec(scan_share={"invoices": 0, "bank": 0}), seed=SEED, synth_root=tmp_path / "s", registry_root=tmp_path / "r")
    b = eng.ensure_baseline()
    with pytest.raises(ValueError, match="in order"):
        eng.build_day(b["history_start"] + ONE)
    with pytest.raises(ValueError, match="before the history start"):
        eng.build_day(b["history_start"] - ONE)


# ---- complete accounting: every changed cell is in the truth, every truth row matches ------------------

def test_every_difference_between_clean_and_raw_is_logged_and_every_log_row_is_real(built_no_scans):
    eng, infos = built_no_scans
    base = eng.root / "_truth"
    mess = tr.read_mess_truth(base)
    locs = tr.read_locations(base)
    assert len(mess) > 200
    logged = {(r.row_uid, r.column): r for r in mess.itertuples() if r.column != "*"}
    inserted = {r.row_uid for r in mess.itertuples() if r.column == "*"}
    seen_cells, n_checked, n_rows = 0, 0, 0
    for info in infos:
        for t in tables.FILE_NAMES:
            header, raw_rows = read_csv(info.path, t)
            clean = tr.read_clean(base, t, days=[info.day.isoformat()])
            uids = {r["_uid"]: r for r in clean.to_dict("records")}
            n_rows += len(raw_rows)
            known_rows = set()
            for u, rec in uids.items():
                loc = locs[u]
                if "row" not in loc:                                 # SCAN-0001 withholds one invoice even with a 0 scan share
                    assert rec["_withheld"] == "1"
                    continue
                row = raw_rows[loc["row"] - 1]
                known_rows.add(loc["row"])
                for col, cell in zip(header, row):
                    n_checked += 1
                    if cell != rec[col]:
                        e = logged.get((u, col))
                        assert e is not None, f"unlogged change {u}.{col}: {rec[col]!r} -> {cell!r}"
                        assert e.original == rec[col] and e.corrupted == cell
                        seen_cells += 1
            inserted_here = [i for i in range(1, len(raw_rows) + 1) if i not in known_rows]
            assert len(inserted_here) == len([u for u in inserted if locs.get(u, {}).get("file") == tables.FILE_NAMES[t] and
                                              mess[mess.row_uid == u].iloc[0].drop_date == info.day.isoformat()])
    cell_logs = [k for k in logged if k[0] in locs and "#dup" not in k[0]]
    assert seen_cells == len(cell_logs) and n_checked > 6000 and n_rows > 1000


def test_row_numbers_in_the_truth_match_the_locations(built_no_scans):
    eng, _ = built_no_scans
    base = eng.root / "_truth"
    locs = tr.read_locations(base)
    mess = tr.read_mess_truth(base)
    for r in mess.head(500).itertuples():
        assert locs[r.row_uid]["row"] == r.row_number > 0


def test_realised_mess_rates_are_close_to_the_configured_rates(built_no_scans):
    eng, _ = built_no_scans
    base = eng.root / "_truth"
    mess = tr.read_mess_truth(base)
    clean = {t: tr.read_clean(base, t) for t in tables.FILE_NAMES}
    n_names = sum((clean["ctrm_etrm_trades"]["counterparty"] != "").sum() + (clean["invoice_settlement"]["vendor"] != "").sum()
                  + (clean["bank_statements"]["counterparty"] != "").sum() + (clean["erp_accounting"]["vendor_customer"] != "").sum()
                  for _ in [0])
    k_names = int((mess["operator"] == "name_variant").sum())
    assert k_names / n_names == pytest.approx(eng.spec.mess_rate("name_variant"), abs=0.04)
    n_units = int(len(clean["price_feeds"]))
    k_units = int((mess["operator"] == "price_unit_label").sum())
    assert k_units / n_units == pytest.approx(eng.spec.mess_rate("price_unit_label"), abs=0.04)
    id_cells = sum(len(clean[t]) * 2 for t in ("ctrm_etrm_trades", "erp_accounting", "invoice_settlement", "bank_statements",
                                                "terminal_events"))
    for op in ("missing_id", "corrupted_id"):
        k = int((mess["operator"] == op).sum())
        assert 0.5 * eng.spec.mess_rate(op) < k / id_cells < 1.5 * eng.spec.mess_rate(op), (op, k, id_cells)
    kinds = Counter(mess[mess.operator == "corrupted_id"]["detail"])
    assert {"substitution", "transposition", "dropped_digit", "inserted_digit", "trailing"} <= set(kinds)
    assert kinds["collision"] > 0


def test_planted_anomalies_are_in_the_truth_with_types_sizes_and_locations(built_no_scans):
    eng, _ = built_no_scans
    base = eng.root / "_truth"
    an = tr.read_anomalies(base)
    assert {"invoice_rate_vs_contract", "invoice_amount_vs_qty_rate"} <= set(an["type"])
    assert (an["size_usd"].abs() > 0).all()
    locs = tr.read_locations(base)
    invoices = tr.read_clean(base, "invoice_settlement")
    lines = invoices[invoices["_kind"] == "base"]
    share = (an["type"] == "invoice_rate_vs_contract").sum() / max(1, len(lines))
    assert 0.5 * 0.10 < share < 1.6 * 0.10, share                   # configured 0.10 in this build
    row = an[an["type"] == "invoice_rate_vs_contract"].iloc[0]
    uid = json.loads(row.uids)[0]
    clean_row = invoices[invoices["_uid"] == uid].iloc[0]
    assert abs(float(clean_row["rate"]) - float(clean_row["contract_rate"])) / float(clean_row["contract_rate"]) >= 0.099
    assert uid in locs
    for a in an.itertuples():
        assert json.loads(a.locations)                              # every anomaly can be located in a file or a scan


def test_the_anomaly_and_mess_stores_are_separate_and_the_global_truth_records_the_multipliers(built_no_scans):
    eng, _ = built_no_scans
    base = eng.root / "_truth"
    g = tr.read_global(base, "weekday_multipliers")
    assert g["tables"]["trades"] == eng.spec.weekday("trades") and g["seed"] == eng.seed
    assert not set(tr.read_mess_truth(base)["operator"]) & {"invoice_rate", "duplicate_invoice", "net_zero_reallocation"}


# ---- scans -----------------------------------------------------------------------------------------

def test_scans_exist_for_the_configured_share_and_have_no_structured_twin(built):
    eng, infos = built
    base = eng.root / "_truth"
    scans = tr.read_scans(base)
    locs = tr.read_locations(base)
    inv = tr.read_clean(base, "invoice_settlement")
    bank = tr.read_clean(base, "bank_statements")
    heads = inv[inv["_kind"] != "status_update"]["invoice_no"].nunique()
    withheld_inv = inv[(inv["_withheld"] == "1") & (inv["_kind"] != "status_update")]["invoice_no"].nunique()
    assert 0.15 < withheld_inv / heads < 0.55
    withheld_bank = (bank["_withheld"] == "1").sum()
    assert 0.08 < withheld_bank / len(bank) < 0.5
    assert len(scans) == withheld_inv + withheld_bank
    for uid in inv[inv["_withheld"] == "1"]["_uid"]:
        assert "row" not in locs[uid] and "scan" in locs[uid]
    structured = set()
    for i in infos:
        _, rows = read_csv(i.path, "invoice_settlement")
        structured |= {x[1] for x in rows}
    assert not (set(inv[inv["_withheld"] == "1"]["invoice_no"]) & structured)
    on_disk = {p.name for i in infos for p in (i.path / "scans").glob("*")} if any((i.path / "scans").exists() for i in infos) else set()
    assert on_disk == set(scans["file"])


def test_scan_files_are_images_or_image_only_pdfs_with_messy_keyless_names(built):
    eng, infos = built
    scans = tr.read_scans(eng.root / "_truth")
    assert len(scans) > 5
    from PIL import Image
    for r in scans.itertuples():
        day_dir = next(i.path for i in infos if i.day.isoformat() == r.drop_date)
        path = day_dir / "scans" / r.file
        assert path.exists()
        digits = re.sub(r"\D", "", r.key)
        assert digits not in re.sub(r"\D", "", r.file) and not re.search(r"INV|BNK", r.file)
        if r.file.endswith(".png"):
            assert Image.open(path).size == tuple(eng.spec["scan_render"]["page"])
        else:
            data = path.read_bytes()
            assert data.startswith(b"%PDF") and r.key.encode() not in data       # a picture of text, not text


def test_scenarios_are_planted_with_known_facts(built):
    eng, infos = built
    base = eng.root / "_truth"
    an = tr.read_anomalies(base)
    facts = tr.read_facts(base)
    assert "DUP-0001" in set(an["scenario"]) and "REALLOC-0001" in set(an["scenario"])
    dup = an[an["scenario"] == "DUP-0001"].iloc[0]
    assert dup["type"] == "duplicate_invoice" and "duplicates INV-" in dup["detail"]
    re_ = an[an["scenario"] == "REALLOC-0001"].iloc[0]
    assert re_["type"] == "net_zero_reallocation" and re_["size_usd"] == pytest.approx(90000.0)
    clean = tr.read_clean(base, "erp_accounting")
    pair = clean[clean["description"] == "Cost reallocation"]
    assert pair[pair["_uid"].isin(json.loads(re_["uids"]))]["dr_cr"].value_counts().to_dict() == {"C": 1, "D": 1}
    scan = [f for f in facts if f["scenario"] == "SCAN-0001"]
    assert len(scan) == 1
    no = scan[0]["data"]["invoice_no"]
    inv = tr.read_clean(base, "invoice_settlement")
    rows = inv[inv["invoice_no"] == no]
    assert len(rows) and (rows["_withheld"] == "1").all()                        # the invoice exists only as a scan
    assert not any(no in {x[1] for x in read_csv(i.path, "invoice_settlement")[1]} for i in infos)
    assert any(f["scenario"] == "TERM-0001" and f["kind"] == "planted_components" for f in facts)


# ---- the cap and the anchor ----------------------------------------------------------------------

def test_after_the_cap_new_days_create_no_new_deals(tmp_path):
    spec = small_spec(daily_rows=60, scan_share={"invoices": 0, "bank": 0}, max_total_multiplier=1.4,
                      baseline={"days": 3, "warmup_days": 20})
    eng = Engine(spec, seed=SEED, synth_root=tmp_path / "s", registry_root=tmp_path / "r")
    infos = eng.build_through(END + 12 * ONE)
    b = eng.baseline_rows()
    assert eng.cap_rows() == pytest.approx(1.4 * b)
    assert b == sum(i.n_rows for i in infos if i.kind in ("history", "baseline"))   # the cap base, counted once, at its frozen size
    flagged = [i for i in infos if i.events_only]
    assert flagged and flagged[0].kind == "batch"
    assert infos.index(flagged[0]) > infos.index(next(i for i in infos if i.kind == "batch"))   # the first batch day is normal
    first = flagged[0]
    assert sum(i.n_rows for i in infos if i.day < first.day) >= eng.cap_rows()    # the cap had been reached
    assert all(i.events_only for i in infos if i.day >= first.day)               # and it stays reached
    for i in flagged:
        _, rows = read_csv(i.path, "ctrm_etrm_trades")
        header = tables.columns("ctrm_etrm_trades")
        assert not any(r[header.index("trade_date")] == i.day.isoformat() for r in rows)    # no deal created that day
    normal_avg = sum(i.n_rows for i in infos if i.kind == "batch" and not i.events_only) / max(
        1, len([i for i in infos if i.kind == "batch" and not i.events_only]))
    assert sum(i.n_rows for i in flagged) / len(flagged) < normal_avg
    reg = registry.read("synthetic_batches", eng.reg)
    assert set(reg[reg["events_only"]]["batch_id"]) == {i.day.isoformat() for i in flagged}
    again = Engine(spec, seed=SEED, synth_root=tmp_path / "s", registry_root=tmp_path / "r")
    assert again.build_day(flagged[-1].day).reused                                # a new process reads the flags back
    nxt = again.build_day(flagged[-1].day + ONE)
    assert nxt.events_only


def test_first_run_anchors_the_baseline_once_and_the_registry_wins(tmp_path):
    desk = dt.date(2026, 12, 8)
    live = small_spec(baseline={"anchor": "first_run", "days": 6})
    eng = Engine(live, seed=SEED, synth_root=tmp_path / "s", registry_root=tmp_path / "r")
    b = eng.ensure_baseline(desk)
    assert b["end"] == desk - ONE and b["start"] == desk - 6 * ONE and b["days"] == 6
    assert b["history_start"] == b["start"] - eng.spec.warmup_days * ONE
    reg = registry.read("synthetic_baseline", eng.reg)
    assert len(reg) == 1 and reg.iloc[0]["anchor_mode"] == "first_run" and reg.iloc[0]["baseline_end"] == "2026-12-07"
    other = Engine(small_spec(baseline={"anchor": "fixed", "end_date": "2026-09-22"}), seed=SEED, synth_root=tmp_path / "s",
                   registry_root=tmp_path / "r")
    assert other.ensure_baseline(dt.date(2027, 1, 1)) == b                          # later settings and dates are ignored
    assert len(registry.read("synthetic_baseline", eng.reg)) == 1


def test_the_fixed_default_end_is_the_configured_date(tmp_path):
    eng = Engine(small_spec(), seed=SEED, synth_root=tmp_path / "s", registry_root=tmp_path / "r")
    assert eng.ensure_baseline(dt.date(2030, 1, 1))["end"] == END


# ---- real prices after the baseline -----------------------------------------------------------------

def test_real_prices_are_used_only_after_the_baseline_and_are_marked_by_source(tmp_path):
    spec = small_spec(scan_share={"invoices": 0, "bank": 0})
    eng = Engine(spec, seed=SEED, synth_root=tmp_path / "s", registry_root=tmp_path / "r", real_price_provider=lambda d: 80.0 + d.day)
    infos = eng.build_through(END + ONE)                                              # Sept 23 is a Wednesday
    header = tables.columns("price_feeds")
    def brent(info):
        _, rows = read_csv(info.path, "price_feeds")
        return [r for r in rows if r[header.index("benchmark")] == "Brent"]
    base_rows = [r for i in infos if i.kind != "batch" for r in brent(i)]
    assert base_rows and all(r[header.index("source")] != "Dashboard proxy" for r in base_rows)
    batch_rows = brent(infos[-1])
    assert [r[header.index("source")] for r in batch_rows] == ["Dashboard proxy"] * 2
    assert float(batch_rows[0][header.index("price_usd_bbl_or_mt")]) == pytest.approx(103.0)
    assert float(batch_rows[1][header.index("price_usd_bbl_or_mt")]) == pytest.approx(103.0 * 1.003, abs=0.006)
    facts = tr.read_facts(eng.root / "_truth", days=[infos[-1].day.isoformat()])
    assert [f for f in facts if f["kind"] == "price_source"][0]["data"]["price_source"] == "real_proxy"


def test_the_warm_up_is_frozen_with_the_baseline(tmp_path):
    """Changing the warm-up after the baseline is anchored would silently move the history start, so it is refused."""
    eng = Engine(small_spec(scan_share={"invoices": 0, "bank": 0}), seed=SEED, synth_root=tmp_path / "s", registry_root=tmp_path / "r")
    eng.ensure_baseline()
    changed = Engine(small_spec(scan_share={"invoices": 0, "bank": 0}, baseline={"warmup_days": 25}), seed=SEED,
                     synth_root=tmp_path / "s", registry_root=tmp_path / "r")
    assert changed.ensure_baseline()["warmup_days"] == 20                      # the registry wins
    with pytest.raises(IntegrityError, match="warm-up"):
        changed.world()

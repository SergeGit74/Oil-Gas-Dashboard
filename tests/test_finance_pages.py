# ruff: noqa: E501
"""Phase 7: the Deal Finance page, its views, the snapshot builder. No network, no paid call, no DuckDB, no jobs.*. A tiny hand-made run stands in for a real one."""
import datetime as dt
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

import config
import finance_source as fsrc
from deal_finance import registry
from finance_views import views as V
from finance_views import wording as W

ROOT = Path(__file__).resolve().parents[1]
PAGE = str(ROOT / "pages" / "3_Deal_Finance.py")
sys.path.insert(0, str(ROOT / "scripts"))
import make_finance_snapshot as snap  # noqa: E402

COMPONENTS = {"price": -2.25, "fx": -0.8, "freight": -4.3, "demurrage": -2.2, "reallocation": -0.5, "other": 0.0}


def make_run(base: Path, run_id="RUN1", published=True, finished=None, closes=False, n_withheld=3, gl_allowed=False):
    run = base / "runs" / run_id
    run.mkdir(parents=True)
    resid = 0.0 if closes else 1.7
    final = 14.0 + sum(COMPONENTS.values()) + resid
    ev = {k: {"status": s, "detail": "d", "rows": {}} for k, s in (("price", V_status("price")), ("fx", V_status("fx")), ("freight", V_status("freight")), ("demurrage", V_status("demurrage")), ("reallocation", V_status("reallocation")), ("other", V_status("other")))}
    m = {"run_id": run_id, "desk_day": "2026-10-22", "code_version": "abc1234", "config_hash": "h", "seed": 1, "status": "published", "finished_at": finished or dt.datetime.now(dt.timezone.utc).isoformat(),
         "walk": {"status": "computed", "deals": [{"deal_id": "DL-1", "entry_netback": 14.0, "final_netback": final, "components": COMPONENTS, "residual": resid, "closes": closes, "evidence": ev}]},
         "withheld": {"n_withheld": n_withheld}, "recon_to_gl": {"dashboard_allowed": gl_allowed, "dashboard_text": "reconciliation to the GL: unexplained share 4.7% of the gross difference" if gl_allowed else "not informative: unexplained share 30% of the gross difference is above the 10% limit"}}
    (run / "manifest.json").write_text(json.dumps(m), encoding="utf-8")
    pnl = pd.DataFrame({"deal_id": ["DL-1", "DL-2"], "state": ["open", "closed"], "quantity_mt": [100.0, 200.0], "revenue": [1e6, 2e6], "purchase_cost": [9e5, 1.8e6], "total_cost": [1e5, 1e5], "gross_margin": [1e4, 1e5], "margin_per_tonne": [100.0, 500.0]})
    pnl.to_parquet(run / "pnl_snapshot_2026-10-22_v1.parquet", index=False)
    pnl.assign(gross_margin=[2e4, 1e5]).to_parquet(run / "deal_pnl_view.parquet", index=False)
    pd.DataFrame({"layer": ["trade_terminal"], "link_type": ["L1"], "population": [10], "matched": [8], "pending": [1], "open": [1], "scan_only_unrecovered": [0], "fan_out_one_to_one": [0], "repeated_pairs_dropped": [0], "top_break_reasons": ["{}"]}).to_parquet(run / "recon_layers.parquet", index=False)
    pd.DataFrame({"item": ["unexplained"], "amount_usd": [-19800000000.0], "count": [1]}).to_parquet(run / "recon_to_gl_items.parquet", index=False)
    rows = [{"series": "inv_count", "model": "mean28", "origin_date": "2026-10-22", "target_date": f"2026-10-{23 + k}", "step": k + 1, "pred": 10.0, "lo": 5.0, "hi": 15.0, "interval_basis": "realised_errors", "selected": True, "explain": json.dumps({"method": "mean28", "summary": "average of the last 28 days"})} for k in range(7)]
    rows += [dict(rows[0], series="inv_paid_amount", model="cash_timing", selected=False, step=k + 1, target_date=f"2026-10-{23 + k}", pred=100.0 * (k + 1), lo=None, hi=None, interval_basis="none") for k in range(7)]
    pd.DataFrame(rows).to_parquet(run / "forecasts.parquet", index=False)
    pd.DataFrame({"transaction_id": ["INV-1"], "deal_id": ["DL-1"], "source_system": ["invoices"], "anomaly_type": ["scale_slip_x1000"], "anomaly_score": [0.9], "detection_method": ["rule_r1"], "expected_value": [5.0], "actual_value": [5000.0], "difference": [4995.0],
                  "financial_impact": [5000.0], "explanation": ["A value looks 1000 times too large. An investigation candidate, not a finding."], "investigation_priority": ["High"], "methods_agreeing": [2], "run_id": [run_id], "table": ["invoice_settlement"], "source_id": ["s"], "ref_source_id": [""]}).to_parquet(run / "anomalies.parquet", index=False)
    pd.DataFrame({"item_id": ["R1", "R2", "R3"], "run_id": run_id, "kind": ["name", "name", "scale"], "table": "t", "source_id": "s", "field": "f", "current": ["ACME SHIPPING", "ACME SHIPPING", "100"], "proposed": ["Acme Shipping", "Acme Shipping", "1"], "reason": "r", "confidence": [0.9, 0.8, 0.6],
                  "priority": [1.0, 1.0, 1.0], "evidence": "{}", "status": "open"}).to_parquet(run / "review_queue.parquet", index=False)
    pd.DataFrame({"vendor": ["V1", "V1 Co."], "vendor_resolved": [True, False], "deal_id": ["DL-1", "DL-1"], "service": ["Freight", "Freight"], "invoice_no": ["I1", "I2"], "invoice_date": ["2026-09-01", "2026-09-02"], "amount_usd": [1000.0, 500.0], "age_days": [51, 50]}).to_parquet(run / "open_invoices.parquet", index=False)
    pd.DataFrame({"rule": ["ids.group", "link.L4", "weird.rule"], "action": ["repair", "link", "flag"], "count": [4, 12345, 2]}).to_parquet(run / "dq_profile.parquet", index=False)
    days = pd.date_range("2026-09-01", periods=40).strftime("%Y-%m-%d")
    pd.DataFrame([(sname, d, float(i)) for sname in ("inv_count", "inv_paid_amount") for i, d in enumerate(days)], columns=["series", "day", "actual"]).to_parquet(run / "forecast_history.parquet", index=False)
    registry.upsert("finance_runs", {"run_id": run_id, "desk_date": "2026-10-22", "status": "published" if published else "gate_failed", "published": published}, base / "registry")
    if published:
        registry.set_latest(run_id, base / "registry")
    return run


def V_status(k):
    return {"price": "supported by a document of the right kind", "other": "not checkable on this data"}.get(k, "no supporting document found")


@pytest.fixture()
def snapshot(tmp_path, monkeypatch):
    base = tmp_path / "out"
    make_run(base)
    out = tmp_path / "snap"
    snap.build(base, out)
    monkeypatch.setenv("FINANCE_SNAPSHOT_DIR", str(out))
    monkeypatch.setattr("deal_finance.settings.output_dir", lambda: tmp_path / "no_live_output")
    return out


def rendered(at) -> str:
    parts = []
    for kind in ("title", "header", "subheader", "markdown", "caption", "text", "warning", "info", "error", "success"):
        parts += [str(getattr(e, "value", "")) for e in getattr(at, kind)]
    parts += [f"{m.label} {m.value}" for m in at.metric]
    for df in at.dataframe:
        parts.append(" ".join(map(str, df.value.columns)) + " " + " ".join(map(str, df.value.to_numpy().ravel().tolist())))
    parts += [str(j.value) for j in at.json]
    return "\n".join(parts).lower()


def test_the_page_renders_every_tab_from_the_snapshot_with_the_banner_and_no_banned_words(snapshot):
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception
    assert len(at.tabs) == 8
    text = rendered(at)
    assert "synthetic" in text and "3 postings withheld: suspected x1000 slip (r1); some slips may be undetected" in text
    for word in W.BANNED:
        assert word not in text, word
    assert "supported by a document of the right kind" in text and not re.search(r"recovered", text)
    assert "walks closing" in text and "3 of 32" in text and "22 of 29" in text
    assert "the bridge does not add up" in text and not re.search(r"(?<!['])the walk closes", text) and "does not close" not in text
    assert "median margin per tonne" in text and "not yet final" in text and "name variants not yet resolved are listed separately" in text and "v1 co." in text


def test_portfolio_total_is_captioned_and_the_failure_example_is_on_two_tabs(snapshot):
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception
    text = rendered(at)
    assert "totals move with a few damaged deals" in text and "summed gross margin (usd), a fragile total" in text
    assert text.count("when the walk fails (an example from another synthetic world; not this run)") == 2
    assert "150,000" in text and "-137.35" in text and "quantity conflict" in text


def test_the_walk_that_closes_says_it_is_one_run_and_shows_the_across_worlds_figure(tmp_path, monkeypatch):
    base = tmp_path / "out"
    make_run(base, closes=True)
    out = tmp_path / "snap"
    snap.build(base, out)
    monkeypatch.setenv("FINANCE_SNAPSHOT_DIR", str(out))
    monkeypatch.setattr("deal_finance.settings.output_dir", lambda: tmp_path / "x")
    text = rendered(AppTest.from_file(PAGE, default_timeout=60).run())
    assert "bridge adds up" in text and "one synthetic world" in text and "3 of 32" in text
    assert "nothing unexplained" not in text and not re.search(r"(?<!['])the walk closes", text) and "not checked against the truth" in text


def test_no_data_and_a_corrupted_snapshot_give_a_message_not_an_exception(tmp_path, monkeypatch, snapshot):
    monkeypatch.setattr("deal_finance.settings.output_dir", lambda: tmp_path / "none")
    monkeypatch.setenv("FINANCE_SNAPSHOT_DIR", str(tmp_path / "missing"))
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception and any("no finance run" in i.value.lower() for i in at.info)
    monkeypatch.setenv("FINANCE_SNAPSHOT_DIR", str(snapshot))
    (snapshot / "anomalies.parquet").write_bytes(b"tampered")
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception and any("does not match its checksum" in i.value for i in at.info)


def test_demo_mode_serves_only_the_snapshot_and_a_stale_live_run_warns(tmp_path, monkeypatch, snapshot):
    live = tmp_path / "live"
    make_run(live, run_id="LIVE1", finished=(dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=100)).isoformat())
    monkeypatch.setattr("deal_finance.settings.output_dir", lambda: live)
    assert fsrc.choose().kind == "live"
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception and any("hours old" in w.value for w in at.warning)
    monkeypatch.setattr(config, "DEMO_MODE", True)
    assert fsrc.choose().kind == "snapshot"


def test_a_failed_run_never_becomes_the_live_source(tmp_path, monkeypatch):
    base = tmp_path / "live"
    make_run(base, run_id="BAD", published=False)
    monkeypatch.setattr("deal_finance.settings.output_dir", lambda: base)
    monkeypatch.setenv("FINANCE_SNAPSHOT_DIR", str(tmp_path / "none"))
    assert fsrc.choose().kind == "none"


def test_the_snapshot_builder_refuses_unpublished_scans_and_stays_read_only(tmp_path):
    base = tmp_path / "out"
    make_run(base, run_id="BAD", published=False)
    with pytest.raises(snap.SnapshotRefused):
        snap.build(base, tmp_path / "s1", "BAD")
    make_run(base, run_id="GOOD")
    before = sorted((p.relative_to(base).as_posix(), hashlib.sha256(p.read_bytes()).hexdigest()) for p in base.rglob("*") if p.is_file())
    meta = snap.build(base, tmp_path / "s2", "GOOD")
    after = sorted((p.relative_to(base).as_posix(), hashlib.sha256(p.read_bytes()).hexdigest()) for p in base.rglob("*") if p.is_file())
    assert before == after and fsrc.check_snapshot(tmp_path / "s2") is None
    assert all(fsrc.sha256(tmp_path / "s2" / n) == d for n, d in meta["files"].items()) and "measured_results.json" in meta["files"]
    run = make_run(tmp_path / "out2", run_id="SECRET")
    m = json.loads((run / "manifest.json").read_text())
    m["note"] = "contact someone@example.com or key sk-abcdefghijklmnop12345"
    (run / "manifest.json").write_text(json.dumps(m))
    with pytest.raises(snap.SnapshotRefused):
        snap.build(tmp_path / "out2", tmp_path / "s3", "SECRET")


def test_waterfall_adds_up_and_the_status_words_are_the_three_defined_ones():
    deal = json.loads((ROOT / "tests" / "finance_walk_example.json").read_text()) if (ROOT / "tests" / "finance_walk_example.json").exists() else None
    deal = deal or {"deal_id": "D", "entry_netback": 14.0, "final_netback": 6.0, "components": COMPONENTS, "residual": 1.7, "closes": False}
    deal = dict(deal, final_netback=deal["entry_netback"] + sum(deal["components"].values()) + deal["residual"])
    wf = V.waterfall(deal)
    assert wf.iloc[0]["step"] == "Entry netback (booked)" and wf.iloc[-1]["step"] == "Final netback" and wf.iloc[-2]["step"] == "Unexplained"
    tot = wf[wf["kind"] == "total"]
    assert list(tot["step"]) == ["Entry netback (booked)", "Final netback"] and (tot["start"] == 0).all() and (tot["end"] - tot["start"]).abs().min() > 1.0   # the end bars have height
    assert list(tot["label"]) == [f"{deal['entry_netback']:.2f}", f"{deal['final_netback']:.2f}"] and set(wf[wf["kind"] == "step"]["label"].str[0]) <= {"+", "-", "0"}
    assert abs(wf["delta"].sum() + deal["entry_netback"] - deal["final_netback"]) < 1e-9
    assert "does not add up" in V.walk_sentence(deal) and "closes" not in V.walk_sentence(deal) and not V.adds_up(deal)
    assert V.adds_up(dict(deal, residual=0.2)) and "adds up (residual" in V.walk_sentence(dict(deal, residual=0.2))
    pytest.importorskip("duckdb")      # view_stage imports the DuckDB-based P&L code (finance extras); a base install skips this check
    from deal_finance.pipeline import view_stage as vs

    assert vs.component_status("freight", -4.0, {"invoice": 2})[0] == vs.SUPPORTED
    assert vs.component_status("freight", -4.0, {"trade_estimate": 1})[0] == vs.NONE_FOUND
    assert vs.component_status("freight", -4.0, {})[0] == vs.NONE_FOUND
    assert vs.component_status("fx", 0.0, {})[0] == vs.NOT_CHECKABLE
    assert vs.component_status("price", -2.0, {}, 2)[0] == vs.SUPPORTED


def test_review_queue_groups_by_distinct_name_string_and_recon_to_gl_is_hidden_unless_allowed(snapshot):
    src = fsrc.choose()
    g = V.review_by_name(fsrc.table(src, "review_queue"))
    assert len(g) == 1 and g.iloc[0]["rows"] == 2 and g.iloc[0]["current"] == "ACME SHIPPING"
    rv = V.recon_view(fsrc.table(src, "recon_layers"), fsrc.manifest(src))
    assert rv["gl_allowed"] is False and "not informative" in rv["gl_text"]


def test_the_finance_page_modules_import_without_the_finance_only_libraries():
    code = ("import sys\nfor n in ('statsmodels','sklearn','mlflow','duckdb'):\n    sys.modules[n] = None\n"
            "import finance_source, finance_views.views, finance_views.wording\nprint('ok')")
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=str(ROOT), timeout=120)
    assert res.returncode == 0 and "ok" in res.stdout, res.stderr[-600:]


def test_the_real_snapshot_if_present_is_intact():
    folder = ROOT / "demo" / "finance"
    if not folder.exists():
        pytest.skip("demo/finance is built locally and committed by the owner")
    assert fsrc.check_snapshot(folder) is None


def test_the_real_snapshot_renders_all_tabs_without_banned_words(monkeypatch, tmp_path):
    folder = ROOT / "demo" / "finance"
    if not folder.exists():
        pytest.skip("demo/finance is built locally and committed by the owner")
    monkeypatch.setenv("FINANCE_SNAPSHOT_DIR", str(folder))
    monkeypatch.setattr("deal_finance.settings.output_dir", lambda: tmp_path / "none")
    at = AppTest.from_file(PAGE, default_timeout=90).run()
    assert not at.exception and len(at.tabs) == 8
    text = rendered(at)
    for word in W.BANNED:
        assert word not in text, word
    assert "postings withheld" in text and "22 of 29" in text
    at.selectbox[0].select("inv_paid_amount").run()
    assert not at.exception


def test_portfolio_opens_by_revenue_with_a_distribution_and_unresolved_vendors_are_separate(snapshot):
    src = fsrc.choose()
    dt_ = V.deal_table(fsrc.table(src, "deal_pnl_view"), fsrc.pnl_snapshot(src))
    assert list(dt_["revenue"]) == sorted(dt_["revenue"], reverse=True)
    d = V.distribution(dt_)
    assert d["deals"] == 2 and d["not_final"] == 2 and d["negative"] == 0 and d["median_margin_per_tonne"] == 300.0
    op = fsrc.table(src, "open_invoices")
    assert list(V.open_by_vendor(op)["vendor"]) == ["V1"] and list(V.unresolved_vendors(op)["vendor"]) == ["V1 Co."]


def test_the_snapshot_keeps_every_anomaly_type_and_the_largest_slips(tmp_path):
    rows = []
    for t, n, pr in (("scale_slip_x1000", 60, "High"), ("duplicate_trade", 120, "Low"), ("wrong_period", 90, "Low"), ("wrong_deal", 100, "Medium"), ("net_zero_reallocation", 100, "Medium"), ("related_party_off_market", 80, "Medium"), ("invoice_rate_vs_contract", 90, "Medium"), ("x", 5, "Low")):
        rows += [{"anomaly_type": t, "investigation_priority": pr, "financial_impact": float(i)} for i in range(n)]
    out = snap.capped_anomalies(pd.DataFrame(rows))
    assert len(out) <= snap.ANOMALY_TOP and set(out["anomaly_type"]) == {r["anomaly_type"] for r in rows}
    slips = out[out["anomaly_type"] == "scale_slip_x1000"]
    assert len(slips) <= 40 and slips["financial_impact"].min() >= 20.0


def test_portfolio_metrics_are_not_truncated_text_and_the_sort_is_stated_in_a_caption(snapshot):
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception
    assert all(len(str(m.value)) <= 24 for m in at.metric), [m.value for m in at.metric]
    assert "sorted by revenue (largest first)" in rendered(at)


def test_zero_steps_are_grey_with_a_plain_zero_label():
    deal = {"deal_id": "D", "entry_netback": 14.0, "final_netback": 6.0, "components": {"price": -3.0, "fx": -0.8, "freight": -1.5, "demurrage": -2.2, "reallocation": -0.5, "other": 0.0}, "residual": -7e-15, "closes": True}
    wf = V.waterfall(deal)
    for step in ("Other", "Unexplained"):
        r = wf[wf["step"] == step].iloc[0]
        assert r["colour"] == "no change" and r["label"] == "0.00"
    assert wf[wf["step"] == "Price"].iloc[0]["colour"] == "decrease" and wf[wf["step"] == "Final netback"].iloc[0]["colour"] == "booked/final"
    assert wf[wf["step"] == "Price"].iloc[0]["label"] == "-3.00"
    assert "increase" == V.waterfall(dict(deal, components={"price": 1.0}, residual=0.0)).iloc[1]["colour"]


def test_reconciliation_tables_are_formatted_and_zero_columns_hidden():
    layers = pd.DataFrame({"layer": ["a"], "link_type": ["L1"], "population": [10], "matched": [8], "scan_only_unrecovered": [0], "fan_out_one_to_one": [0], "repeated_pairs_dropped": [0]})
    assert list(V.recon_layers_display(layers).columns) == ["layer", "link_type", "population", "matched"]
    assert "repeated_pairs_dropped" in V.recon_layers_display(layers.assign(repeated_pairs_dropped=[2])).columns
    items = pd.DataFrame({"item": ["unbooked_purchase_cost"], "amount_usd": [-21739090000.0], "count": [1512]})
    d = V.recon_items_display(items)
    assert list(d.columns) == ["item", "amount (USD million)", "rows"] and d.iloc[0]["amount (USD million)"] == "-21,739.1" and d.iloc[0]["rows"] == "1,512"


def test_defect_profile_has_plain_language_and_unknown_rules_point_to_the_docs():
    p = V.profile_display(pd.DataFrame({"rule": ["link.L4", "ids.group", "std.date", "names.master", "x.unknown"], "action": ["link", "repair", "standardise", "repair", "flag"], "count": [2565, 850, 929, 1695, 3]}))
    assert list(p.columns) == ["what the cleaning did", "rule", "action", "count"]
    text = dict(zip(p["rule"], p["what the cleaning did"]))
    assert text["link.L4"] == "link: bank line to ERP posting" and text["ids.group"] == "repair or derive an id by group vote"
    assert text["names.master"] == "replace a name variant by its master name" and text["std.date"] == "standardise a date" and text["x.unknown"] == "see docs/FINANCE_MODEL.md"
    assert p.iloc[0]["count"] == "2,565" or p.iloc[0]["count"] == "2,565"
    assert list(p["count"])[0] == "2,565"


def test_forecast_frames_show_28_days_of_history_and_clip_the_band_at_zero():
    fc = pd.DataFrame({"series": "inv_count", "model": "m", "origin_date": "d", "target_date": [f"2026-10-{i:02d}" for i in range(1, 8)], "step": range(1, 8), "pred": 1.0, "lo": -5.0, "hi": 9.0, "interval_basis": "x", "selected": True, "explain": "{}"})
    hist = pd.DataFrame([("inv_count", d, 1.0) for d in pd.date_range("2026-08-01", periods=40).strftime("%Y-%m-%d")] + [("other", "2026-09-01", 9.0)], columns=["series", "day", "actual"])
    h, f = V.forecast_chart_frames(fc, hist, "inv_count")
    assert len(h) == 28 and h["date"].max() == pd.Timestamp("2026-09-09") and (f["lo"] >= 0).all() and f["hi"].eq(9.0).all()
    _, g = V.forecast_chart_frames(fc.assign(series="bank_net_usd"), hist, "bank_net_usd")
    assert (g["lo"] == -5.0).all()
    h2, _ = V.forecast_chart_frames(fc, None, "inv_count")
    assert h2.empty


def test_page_has_the_warning_the_recon_unit_the_rule_text_and_the_lookalike_caption(tmp_path, monkeypatch):
    base = tmp_path / "out"
    make_run(base, gl_allowed=True)
    snap.build(base, tmp_path / "snap")
    monkeypatch.setenv("FINANCE_SNAPSHOT_DIR", str(tmp_path / "snap"))
    monkeypatch.setattr("deal_finance.settings.output_dir", lambda: tmp_path / "none")
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception
    assert any("totals move with a few damaged deals" in w.value.lower() for w in at.warning)
    text = rendered(at)
    assert "amount (usd million)" in text and "-19,800.0" in text and "exists by design" in text and "-19.8bn cleaned and -20.0bn clean" in text
    assert "link: bank line to erp posting" in text and "see docs/finance_model.md" in text and "12,345" in text
    assert "distinct entities by design" in text and "cobalt strait shipping and cobalt straits shipping" in text
    assert "last 28 days of actuals" in text

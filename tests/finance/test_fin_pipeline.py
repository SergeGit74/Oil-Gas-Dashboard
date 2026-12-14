# ruff: noqa: E501
"""Phase 6: the refresh pipeline on a tiny synthetic world (a 10-day baseline, 30 rows a day, two refresh days). SYNTHETIC. No network."""
import ast
import datetime as dt
import json
from pathlib import Path

import pandas as pd
import pytest

from deal_finance import registry
from deal_finance.evaluation.phase6_replay import run as replay
from deal_finance.pipeline import refresh as R
from deal_finance.pipeline.manifest import RunManifest
from deal_finance.synthetic.runner import Engine
from deal_finance.synthetic.spec import load_spec

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    out = tmp_path_factory.mktemp("p6world")
    replay(out, "realistic_rates", 91, 10, 2, 30, None, retrain_weekday=None)
    over = {"profile": "realistic_rates", "scan_share": {"invoices": 0, "bank": 0}, "daily_rows": 30, "baseline": {"days": 10, "warmup_days": 24}}
    eng = Engine(load_spec(overrides=over, use_env=False), seed=91, synth_root=out / "synth", registry_root=out / "registry")
    return out, eng, eng.ensure_baseline()["end"]


def manifest_of(out, run_id):
    return json.loads((out / "runs" / run_id / "manifest.json").read_text(encoding="utf-8"))


def test_two_days_publish_two_runs_and_move_latest(world):
    out, eng, end = world
    runs = registry.read("finance_runs", out / "registry").sort_values("desk_date")
    assert list(runs["desk_date"]) == [(end + dt.timedelta(days=1)).isoformat(), (end + dt.timedelta(days=2)).isoformat()]
    assert list(runs["status"]) == ["published", "published"] and runs["published"].all()
    assert registry.latest_run_id(out / "registry") == runs.iloc[-1]["run_id"]
    first, second = (manifest_of(out, r) for r in runs["run_id"])
    assert first["quality"]["mode"] == "full" and second["quality"]["mode"] == "full" and "cheap" in second["quality"]["reason"]
    assert len(registry.read("synthetic_batches", out / "registry")) >= 10 + 24 + 2


def test_the_manifest_has_per_stage_timings_and_the_walk_status(world):
    out, _, _ = world
    m = manifest_of(out, registry.latest_run_id(out / "registry"))
    names = [s["stage"] for s in m["stages"]]
    assert [n for n in names if not n.startswith("quality")] == ["batch", "canonical", "reconciliation", "pnl", "forecast", "anomaly", "view", "checks", "gate", "publish"]
    assert all(s["status"] == "ok" for s in m["stages"] if s["stage"] != "publish")      # the manifest is written inside the publish stage
    assert all(s["start"] for s in m["stages"])
    assert m["walk"]["status"] in ("computed", "no_scenario_deal") and m["gate"]["passed"] and m["status"] == "published"
    assert {"run_id", "code_version", "config_hash", "seed", "desk_day", "batches", "checks", "tables", "recon_to_gl", "snapshot"} <= set(m)
    for t in ("deal_pnl_placeholder",):
        assert t not in m["tables"]
    assert {"recon_layers", "recon_to_gl_items", "forecasts", "anomalies", "review_queue", "deal_pnl_view", "open_invoices", "dq_profile", "forecast_history"} <= set(m["tables"])
    assert "n_withheld" in m["withheld"] and all("status" in c for c in m["walk"].get("deals", [{"evidence": {}}])[0].get("evidence", {}).values())


def test_rerunning_a_day_writes_a_new_run_with_identical_tables(world):
    out, eng, end = world
    day = end + dt.timedelta(days=2)
    a = manifest_of(out, registry.latest_run_id(out / "registry"))
    m = R.refresh(day, out, engine=eng, run_id="again", retrain_weekday=None, seed=91)
    assert m["run_id"] == "again" and m["status"] == "published" and m["quality"]["mode"] == "full"
    assert m["snapshot"]["checksum"] == a["snapshot"]["checksum"]
    assert m["tables"]["anomalies"] == a["tables"]["anomalies"] and m["tables"]["recon_layers"] == a["tables"]["recon_layers"]
    one = pd.read_parquet(out / "runs" / a["run_id"] / "anomalies.parquet").drop(columns=["run_id"])
    two = pd.read_parquet(out / "runs" / "again" / "anomalies.parquet").drop(columns=["run_id"])
    key = ["transaction_id", "anomaly_type", "detection_method"]
    pd.testing.assert_frame_equal(one.sort_values(key).reset_index(drop=True), two.sort_values(key).reset_index(drop=True))
    assert registry.latest_run_id(out / "registry") == "again"


def test_a_failed_gate_leaves_latest_untouched_and_says_why(world, monkeypatch):
    out, eng, end = world
    before = registry.latest_run_id(out / "registry")
    monkeypatch.setattr(R.gate_mod, "evaluate", lambda e, c: {"passed": False, "reasons": ["forced failure for the drill"], "checks": []})
    m = R.refresh(end + dt.timedelta(days=2), out, engine=eng, run_id="drill", retrain_weekday=None, seed=91)
    assert m["status"] == "gate_failed" and m["gate"]["reasons"] == ["forced failure for the drill"]
    assert registry.latest_run_id(out / "registry") == before
    row = registry.read("finance_runs", out / "registry").set_index("run_id").loc["drill"]
    assert row["status"] == "gate_failed" and not row["published"] and "forced failure" in row["message"]


def test_a_stage_error_writes_a_failed_manifest_and_keeps_latest(world, monkeypatch):
    out, eng, end = world
    before = registry.latest_run_id(out / "registry")

    def boom(*a, **k):
        raise RuntimeError("stage exploded")

    monkeypatch.setattr(R, "_forecasts", boom)
    with pytest.raises(RuntimeError):
        R.refresh(end + dt.timedelta(days=2), out, engine=eng, run_id="crash", retrain_weekday=None, seed=91)
    m = manifest_of(out, "crash")
    assert m["status"] == "failed" and "stage exploded" in m["error"] and any(s["status"] == "failed" for s in m["stages"])
    assert registry.latest_run_id(out / "registry") == before


def test_a_forced_full_rebuild_runs_and_publishes(world):
    out, eng, end = world
    m = R.refresh(end + dt.timedelta(days=2), out, engine=eng, run_id="rebuild", retrain_weekday=None, force_full=True, seed=91)
    assert m["quality"]["mode"] == "full" and m["status"] in ("published", "gate_failed")


def test_manifest_stage_timing_uses_the_clock():
    t = iter([0.0, 1.0, 3.5, 3.5, 3.5])
    m = RunManifest("r", dt.date(2026, 1, 1), 1, "h", clock=lambda: next(t))
    with m.stage("x") as st:
        st.rows_out = 5
    assert m.data["stages"][0]["seconds"] == 2.5 and m.data["stages"][0]["rows_out"] == 5


def test_pipeline_modules_never_import_the_truth_reader_or_the_evaluation_package():
    for path in (ROOT / "deal_finance" / "pipeline").glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        names = []
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                names.append(node.module or "")
                names += [f"{node.module}.{a.name}" for a in node.names]
            elif isinstance(node, ast.Import):
                names += [a.name for a in node.names]
        bad = [n for n in names if "truth" in n or "evaluation" in n]
        assert not bad, (path.name, bad)


def test_daily_delta_mode_still_works_when_configured(world, monkeypatch):
    out, eng, end = world
    real = R.finance_config

    def cfg():
        c = real()
        c["pipeline"]["quality"] = {"mode": "daily", "full_budget_seconds": 480}
        return c

    monkeypatch.setattr(R, "finance_config", cfg)
    m = R.refresh(end + dt.timedelta(days=2), out, engine=eng, run_id="dailymode", retrain_weekday=None, seed=91)
    assert m["quality"]["mode"] == "daily" and m["status"] in ("published", "gate_failed")

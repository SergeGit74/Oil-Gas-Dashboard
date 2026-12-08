"""Registries (Parquet, idempotent) and the metric registry (one definition per metric)."""
import ast
from pathlib import Path

import pytest

from deal_finance import registry
from deal_finance.pnl import metrics
from deal_finance.settings import PROJECT_ROOT


def test_upsert_is_idempotent_and_replaces_by_key(tmp_path):
    rec = {"run_id": "r1", "desk_date": "2026-09-01", "status": "failed", "seed": 7, "published": False}
    registry.upsert("finance_runs", rec, tmp_path)
    registry.upsert("finance_runs", rec, tmp_path)
    df = registry.upsert("finance_runs", {**rec, "status": "published", "published": True}, tmp_path)
    assert len(df) == 1 and df.iloc[0]["status"] == "published" and bool(df.iloc[0]["published"]) is True
    registry.upsert("finance_runs", {"run_id": "r2"}, tmp_path)
    back = registry.read("finance_runs", tmp_path)
    assert sorted(back["run_id"]) == ["r1", "r2"] and back[back["run_id"] == "r2"]["status"].isna().all()


def test_registry_validates_input_and_reads_empty(tmp_path):
    assert registry.read("synthetic_batches", tmp_path).empty
    assert list(registry.read("synthetic_batches", tmp_path).columns)[:2] == ["batch_id", "batch_date"]
    with pytest.raises(ValueError):
        registry.upsert("finance_runs", {"run_id": "r", "bogus": 1}, tmp_path)
    with pytest.raises(ValueError):
        registry.upsert("finance_runs", {"status": "x"}, tmp_path)
    with pytest.raises(KeyError):
        registry.read("nope", tmp_path)


def test_batches_registry_and_latest_pointer(tmp_path):
    registry.upsert("synthetic_batches", {"batch_id": "b1", "batch_date": "2026-09-01", "seed": 1, "n_rows": 300,
                                          "n_documents": 4, "checksum": "abc"}, tmp_path)
    assert registry.read("synthetic_batches", tmp_path).iloc[0]["n_rows"] == 300
    assert registry.latest_run_id(tmp_path) is None
    registry.set_latest("r1", tmp_path)
    registry.set_latest("r2", tmp_path)
    assert registry.latest_run_id(tmp_path) == "r2"


def test_metric_registry_is_complete_and_valid():
    assert metrics.validate_registry() == []
    names = metrics.metric_names()
    for expected in ("gross_margin", "margin_per_tonne", "cost_per_tonne", "provisional_pnl", "estimated_final_pnl",
                     "open_pricing_exposure", "receivables", "cash_position"):
        assert expected in names
    assert metrics.get_metric("margin_per_tonne")["quantity_basis"].startswith("loaded")
    with pytest.raises(KeyError):
        metrics.get_metric("nope")


def test_validation_detects_a_broken_definition(monkeypatch):
    broken = {"m": {"formula": "x", "unit": "USD", "version": "one"}}
    monkeypatch.setattr(metrics, "metrics", lambda: broken)
    problems = metrics.validate_registry()
    assert any("missing owner" in p for p in problems) and any("version must be an integer" in p for p in problems)


def test_no_function_outside_the_registry_is_named_after_a_metric():
    names = set(metrics.metric_names())
    offenders = []
    files = [p for p in (PROJECT_ROOT / "deal_finance").rglob("*.py")] + [PROJECT_ROOT / "finance_store.py", PROJECT_ROOT / "app.py"]
    files += list((PROJECT_ROOT / "pages").glob("*.py"))
    for path in files:
        if path.name == "metrics.py":
            continue
        tree = ast.parse(Path(path).read_text(encoding="utf-8"))
        offenders += [f"{path.name}:{n.name}" for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name in names]
    assert offenders == []


def test_no_absolute_paths_or_usernames_in_finance_code():
    bad = []
    for path in list((PROJECT_ROOT / "deal_finance").rglob("*.py")) + list((PROJECT_ROOT / "deal_finance").rglob("*.yaml")):
        text = path.read_text(encoding="utf-8")
        if "C:\\" in text or "C:/" in text or "Users" in text:
            bad.append(path.name)
    assert bad == []


def test_baseline_and_batch_registries_hold_the_new_columns(tmp_path):
    registry.upsert("synthetic_baseline", {"baseline_id": "B1", "baseline_start": "2026-09-09", "baseline_end": "2026-09-22",
                                           "baseline_days": 14, "seed": 1, "profile": "realistic_rates",
                                           "spec_fingerprint": "abc", "anchor_mode": "fixed"}, tmp_path)
    registry.upsert("synthetic_baseline", {"baseline_id": "B1", "baseline_start": "2026-09-09", "baseline_end": "2026-09-22",
                                           "baseline_days": 14, "seed": 1, "n_rows": 5807}, tmp_path)
    base = registry.read("synthetic_baseline", tmp_path)
    assert len(base) == 1 and int(base.iloc[0]["n_rows"]) == 5807
    registry.upsert("synthetic_batches", {"batch_id": "2026-09-23", "kind": "batch", "events_only": True, "n_rows": 10}, tmp_path)
    batch = registry.read("synthetic_batches", tmp_path)
    assert bool(batch.iloc[0]["events_only"]) is True and batch.iloc[0]["kind"] == "batch"

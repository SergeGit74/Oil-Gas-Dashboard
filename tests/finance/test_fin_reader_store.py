"""The dashboard-side reader and finance_store: read-only, pandas + pyarrow only, no DuckDB needed."""
import importlib
import json
import re
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest

import finance_store
from deal_finance import registry
from deal_finance.assumptions import dashboard_reader as dr
from deal_finance.settings import PROJECT_ROOT


class FakeStore:
    """Only the read helpers; any other attribute access fails the test."""

    def __init__(self, daily=None, fail=()):
        self.daily, self.fail, self.calls = daily if daily is not None else [], set(fail), []

    def _rec(self, name, *args):
        self.calls.append(name)
        if name in self.fail:
            raise RuntimeError("boom")

    def latest_daily(self, key, limit=30):
        self._rec("latest_daily", key, limit)
        return self.daily

    def eia_weekly(self, key, limit=5):
        self._rec("eia_weekly", key, limit)
        return [{"period": "2026-09-12", "value": 420.0, "unit": "MMbbl", "fetched_at": "x"}]

    def events_between(self, a, b):
        self._rec("events_between", a, b)
        return [{"date": a, "title": "EIA weekly"}]

    def sentiment_history(self, limit=30):
        self._rec("sentiment_history", limit)
        return [{"date": "2026-09-20", "label": "Bull", "score": 0.3}]

    def latest_brief(self):
        self._rec("latest_brief")
        return {"date": "2026-09-21", "key_points_json": json.dumps({"top": ["a"]})}


def test_market_context_reads_only_allowed_helpers():
    daily = [{"day": "2026-09-21", "close": 80.5}, {"day": "2026-09-20", "close": 79.0}, {"day": "2026-09-19", "close": None}]
    store = FakeStore(daily)
    out = dr.market_context(store)
    assert set(store.calls) <= set(dr.READ_FUNCTIONS)
    assert out["warnings"] == [] and out["key_points"] == {"top": ["a"]} and out["brief_date"] == "2026-09-21"
    p = out["prices"]
    assert list(p["price"]) == [79.0, 80.5] and p["valid_date"].is_monotonic_increasing   # null close dropped, oldest first
    assert (p["recorded_at"] > p["valid_date"]).all() and "indicative" in out["note"]


def test_a_failing_helper_becomes_a_warning_not_an_exception():
    out = dr.market_context(FakeStore([], fail={"latest_brief", "latest_daily"}))
    assert len(out["warnings"]) == 2 and out["prices"].empty and out["key_points"] is None


def test_call_refuses_non_read_helpers():
    with pytest.raises(PermissionError):
        dr._call(FakeStore(), "claim_daily_run")


def test_reader_source_only_names_allowed_helpers():
    src = Path(dr.__file__).read_text(encoding="utf-8")
    named = set(re.findall(r'_call\(store, "(\w+)"', src))
    assert named and named <= set(dr.READ_FUNCTIONS)


def test_reader_runs_against_the_real_empty_test_store():
    out = dr.market_context()          # the throwaway test database, no data: must degrade cleanly
    assert out["prices"].empty and isinstance(out["warnings"], list)


# ---- finance_store without DuckDB ----

def write_run(base, run_id="run1"):
    run = base / "runs" / run_id
    run.mkdir(parents=True)
    pd.DataFrame({"deal_id": ["D1", "D2"], "margin": [1.5, None]}).to_parquet(run / "pnl.parquet", engine="pyarrow")
    (run / "manifest.json").write_text(json.dumps({"run_id": run_id}), encoding="utf-8")
    registry.upsert("finance_runs", {"run_id": run_id, "status": "published", "published": True}, base / "registry")
    registry.set_latest(run_id, base / "registry")


def test_finance_store_reads_latest_run_with_duckdb_blocked(tmp_path, monkeypatch):
    write_run(tmp_path)
    monkeypatch.setitem(sys.modules, "duckdb", None)          # `import duckdb` now raises ImportError
    with pytest.raises(ImportError):
        import duckdb  # noqa: F401
    fs = importlib.reload(finance_store)                       # the module must import fine without it
    assert fs.latest_run_id(tmp_path) == "run1"
    df = fs.read_table("pnl", base_dir=tmp_path)
    assert list(df["deal_id"]) == ["D1", "D2"] and df["margin"].isna().sum() == 1
    assert fs.manifest(base_dir=tmp_path) == {"run_id": "run1"}
    assert list(fs.runs(tmp_path)["run_id"]) == ["run1"]


def test_finance_store_clear_errors(tmp_path):
    with pytest.raises(FileNotFoundError, match="no finance run"):
        finance_store.read_table("pnl", base_dir=tmp_path)
    write_run(tmp_path)
    with pytest.raises(FileNotFoundError, match="not found in run"):
        finance_store.read_table("nope", base_dir=tmp_path)


def test_importing_the_dashboard_side_modules_does_not_import_duckdb():
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import finance_store, deal_finance, "
            "deal_finance.assumptions.dashboard_reader, deal_finance.registry; "
            "assert 'duckdb' not in sys.modules, 'duckdb was imported'; print('clean')")
    res = subprocess.run([sys.executable, "-I", "-c", code, str(PROJECT_ROOT)], capture_output=True, text=True, timeout=120)
    assert res.returncode == 0 and "clean" in res.stdout, res.stderr


# ---- against the real storage layer (SQLite and PostgreSQL), no fakes ----

def test_reader_against_a_real_store_with_price_daily_and_eia_rows(db):
    import storage
    from datetime import datetime, timedelta, timezone

    today = datetime.now(timezone.utc).date()
    days = [today - timedelta(days=n) for n in (3, 2, 1)]
    ticks = []
    for i, d in enumerate(days):
        for hour, price in ((9, 80.0 + i), (17, 81.0 + i)):          # the later tick of the day becomes the close
            ticks.append({"indicator_key": "BRENT", "ts": f"{d.isoformat()}T{hour:02d}:00:00+00:00", "price": price,
                          "prev_close": None, "change_pct": None, "provider": "test", "delayed_minutes": None,
                          "currency": "USD", "fetched_at": f"{d.isoformat()}T{hour:02d}:01:00+00:00"})
    storage.save_ticks(ticks)
    assert storage.purge_ticks(retention_days=3650)[0] == 3                 # three days rolled into price_daily
    storage.save_eia_weekly("crude_stocks", [("2026-09-04", 420000.0), ("2026-09-11", 421500.0)], "thousand bbl")

    out = dr.market_context(storage, days=30)
    assert out["warnings"] == []
    p = out["prices"]
    assert [d.date() for d in p["valid_date"]] == days                       # oldest first, storage returns newest first
    assert list(p["price"]) == [81.0, 82.0, 83.0]                            # the close, not the open
    assert set(p["unit"]) == {"USD/BBL"} and (p["recorded_at"] > p["valid_date"]).all()
    assert list(out["eia"]) == ["crude_stocks"] and out["eia"]["crude_stocks"][0]["period"] == "2026-09-11"
    assert set(dr.EIA_SERIES) == {"crude_stocks", "distillate_stocks", "gas_storage"}

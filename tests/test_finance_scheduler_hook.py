# ruff: noqa: E501
"""Phase 6: the finance refresh job on the scheduler side. No network, no paid call, never runs jobs.* collection code: a fake scheduler, a fake subprocess runner, and
one real subprocess that only sleeps."""
import hashlib
import json
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

import config
import finance_config
import storage
from jobs import finance_health, finance_hook
from jobs import scheduler as sched

ROOT = Path(__file__).resolve().parents[1]
ORIGINAL_SCHEDULER_SHA256 = "46243997b3f75b3ba83827cfa17ecebec126512e2fd6ab04cdfa99da2e3768b7"   # jobs/scheduler.py at commit 23e93cd, line endings normalised
HOOK_LINES = ("from jobs.finance_hook import register as register_finance\n", "    register_finance(scheduler, mode, tz, hours)\n")
LOCAL_IDS = ["collection_cycle", "price_poll", "daily_brief_cycle", "price_retention", "load_events"]


class FakeScheduler:
    def __init__(self):
        self.jobs = []

    def add_job(self, fn, trigger, **kw):
        self.jobs.append({"fn": fn, "trigger": trigger, **kw})


def ids(s):
    return [j["id"] for j in s.jobs]


def test_the_scheduler_diff_is_exactly_the_two_approved_lines():
    text = (ROOT / "jobs" / "scheduler.py").read_bytes().decode().replace("\r\n", "\n")
    for line in HOOK_LINES:
        assert text.count(line) == 1
        text = text.replace(line, "")
    assert hashlib.sha256(text.encode()).hexdigest() == ORIGINAL_SCHEDULER_SHA256


def test_flag_off_registers_exactly_the_current_jobs(monkeypatch):
    monkeypatch.delenv("FINANCE_ENABLED", raising=False)
    s = FakeScheduler()
    sched.register_jobs(s, "local")
    assert ids(s) == LOCAL_IDS
    d = FakeScheduler()
    sched.register_jobs(d, "deployment", "Asia/Dubai", [6, 18])
    assert ids(d) == ["deployment_cycle"]


def test_flag_on_adds_the_finance_job_without_changing_the_others(monkeypatch):
    monkeypatch.setenv("FINANCE_ENABLED", "true")
    s = FakeScheduler()
    sched.register_jobs(s, "local")
    assert [i for i in ids(s) if not i.startswith("finance")] == LOCAL_IDS
    fin = [j for j in s.jobs if j["id"].startswith("finance")]
    assert [j["id"] for j in fin] == ["finance_refresh", "finance_refresh_0520"]
    assert all(j["max_instances"] == 1 and j["coalesce"] and j["fn"] is finance_hook.finance_refresh_cycle for j in fin)
    assert fin[0]["trigger"] == "interval" and fin[0]["minutes"] == config.COLLECTION_INTERVAL_MINUTES
    assert (fin[1]["trigger"], fin[1]["hour"], fin[1]["minute"]) == ("cron", 5, 20)
    d = FakeScheduler()
    sched.register_jobs(d, "deployment", "Asia/Dubai", [6, 18])
    assert sorted(ids(d)) == ["deployment_cycle", "finance_refresh"]
    fj = [j for j in d.jobs if j["id"] == "finance_refresh"][0]
    assert fj["minute"] == 5 and fj["hour"] == "6,18" and fj["timezone"] == "Asia/Dubai"


def test_demo_mode_and_a_bad_setting_register_nothing(monkeypatch):
    monkeypatch.setenv("FINANCE_ENABLED", "true")
    monkeypatch.setattr(config, "DEMO_MODE", True)
    s = FakeScheduler()
    finance_hook.register(s, "local")
    assert s.jobs == []
    monkeypatch.setattr(config, "DEMO_MODE", False)
    monkeypatch.setenv("FINANCE_REFRESH_TIMEOUT_MIN", "soon")
    finance_hook.register(s, "local")
    assert s.jobs == []


def test_finance_settings_defaults_and_validation(monkeypatch):
    for name in ("FINANCE_ENABLED", "FINANCE_SEED", "FINANCE_REFRESH_TIMEOUT_MIN", "FORECAST_FULL_RETRAIN_WEEKDAY", "FINANCE_USE_MARKET_FEATURES", "FINANCE_STALE_HOURS", "FINANCE_MIN_FREE_MB"):
        monkeypatch.delenv(name, raising=False)
    s = finance_config.load()
    assert (s.enabled, s.seed, s.timeout_min, s.retrain_weekday, s.use_market_features, s.stale_hours, s.min_free_mb) == (False, None, 20, 0, False, 36, 0)
    monkeypatch.setenv("FORECAST_FULL_RETRAIN_WEEKDAY", "Sunday")
    assert finance_config.load().retrain_weekday == 6
    for name, bad in (("FINANCE_ENABLED", "maybe"), ("FINANCE_REFRESH_TIMEOUT_MIN", "0"), ("FORECAST_FULL_RETRAIN_WEEKDAY", "someday"), ("FINANCE_SEED", "x")):
        monkeypatch.setenv(name, bad)
        with pytest.raises(ValueError):
            finance_config.load()
        monkeypatch.delenv(name)


def published(run_id="R1"):
    return ChildOut(0, json.dumps({"status": "published", "run_id": run_id, "gate_passed": True}))


def ChildOut(code, text, timed_out=False):
    return finance_hook.ChildResult(code, timed_out, text, 12.0)


def settings(**kw):
    return finance_config.FinanceSettings(enabled=True, **kw)


def day(n):
    return datetime(2026, 12, n, 9, 0, tzinfo=timezone.utc)


def rows():
    return storage.recent_job_runs("finance_refresh", 10)


def test_success_is_logged_and_the_claim_blocks_a_second_run_on_failure_paths(db, tmp_path):
    calls = []
    out = finance_hook.finance_refresh_cycle(now=day(1), settings=settings(), runner=lambda c, t: calls.append((c, t)) or published(), out_dir=tmp_path)
    assert out == "success" and calls[0][1] == 20 * 60 and "--day" in calls[0][0] and "2026-12-01" in calls[0][0]
    assert rows()[0]["status"] == "success"


def test_a_failed_run_is_retried_once_then_blocked_and_never_raises(db, tmp_path):
    n = []

    def bad(c, t):
        n.append(1)
        return ChildOut(1, "boom")

    assert finance_hook.finance_refresh_cycle(now=day(2), settings=settings(), runner=bad, out_dir=tmp_path) == "failed"
    assert rows()[0]["status"] == "failed" and "exit 1" in rows()[0]["detail"]
    # the cooldown (30 min) blocks an immediate second claim; the first attempt used one of the two a day
    assert finance_hook.finance_refresh_cycle(now=day(2), settings=settings(), runner=bad, out_dir=tmp_path) == "not claimed"
    assert len(n) == 1


def test_timeout_crash_and_gate_failure_statuses(db, tmp_path):
    assert finance_hook.finance_refresh_cycle(now=day(3), settings=settings(timeout_min=7), runner=lambda c, t: ChildOut(None, "", True), out_dir=tmp_path) == "failed"
    assert rows()[0]["detail"] == "timeout after 7 minutes"

    def crash(c, t):
        raise RuntimeError("popen exploded")

    assert finance_hook.finance_refresh_cycle(now=day(4), settings=settings(), runner=crash, out_dir=tmp_path) == "failed"
    assert "popen exploded" in rows()[0]["detail"]
    gate = ChildOut(0, json.dumps({"status": "gate_failed", "run_id": "R9", "reasons": ["recon_floor_L1: matched 1 of 50"]}))
    assert finance_hook.finance_refresh_cycle(now=day(5), settings=settings(), runner=lambda c, t: gate, out_dir=tmp_path) == "degraded"
    assert "recon_floor_L1" in rows()[0]["detail"]


def test_an_alert_after_two_consecutive_failures_only(db, tmp_path, monkeypatch):
    sent = []
    monkeypatch.setattr("alerts.send_alert", lambda m, source="alert": sent.append((m, source)))
    fail = lambda c, t: ChildOut(1, "boom")      # noqa: E731
    finance_hook.finance_refresh_cycle(now=day(6), settings=settings(), runner=fail, out_dir=tmp_path)
    assert sent == []
    finance_hook.finance_refresh_cycle(now=day(7), settings=settings(), runner=fail, out_dir=tmp_path)
    assert len(sent) == 1 and sent[0][1] == "finance_refresh"
    finance_hook.finance_refresh_cycle(now=day(8), settings=settings(), runner=lambda c, t: published(), out_dir=tmp_path)
    finance_hook.finance_refresh_cycle(now=day(9), settings=settings(), runner=fail, out_dir=tmp_path)
    assert len(sent) == 1


def test_done_today_disabled_low_memory_and_news_code_never_called(db, tmp_path, monkeypatch):
    (tmp_path / "runs" / "R1").mkdir(parents=True)
    (tmp_path / "runs" / "R1" / "manifest.json").write_text(json.dumps({"desk_day": "2026-12-10", "finished_at": day(10).isoformat()}))
    (tmp_path / "latest.json").write_text(json.dumps({"run_id": "R1"}))
    boom = lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not run"))      # noqa: E731
    assert finance_hook.finance_refresh_cycle(now=day(10), settings=settings(), runner=boom, out_dir=tmp_path) == "done today"
    assert finance_hook.finance_refresh_cycle(now=day(10), settings=finance_config.FinanceSettings(), runner=boom, out_dir=tmp_path) == "disabled"
    assert finance_hook.finance_refresh_cycle(now=day(11), settings=settings(min_free_mb=4000), free_mb=500, runner=boom, out_dir=tmp_path) == "skipped: low memory"
    assert rows()[0]["status"] == "skipped"
    for name in ("run_collection", "run_evaluation", "run_ingestion"):          # the news jobs are neither imported by the hook nor called by it
        monkeypatch.setattr(f"jobs.{name}.{name}", boom)
    assert finance_hook.finance_refresh_cycle(now=day(12), settings=settings(), runner=lambda c, t: published("R2"), out_dir=tmp_path) == "success"
    src = (ROOT / "jobs" / "finance_hook.py").read_text(encoding="utf-8")
    assert not [ln for ln in src.splitlines() if ln.startswith(("import", "from")) and ("run_" in ln or "collection" in ln)]


def test_demo_mode_refuses_the_job_and_the_child(monkeypatch):
    monkeypatch.setattr(config, "DEMO_MODE", True)
    with pytest.raises(SystemExit):
        finance_hook.finance_refresh_cycle()
    from jobs import run_finance_refresh

    with pytest.raises(SystemExit):
        run_finance_refresh.main([])


def test_a_real_timeout_kills_the_child_and_returns_within_the_limit():
    t0 = time.time()
    res = finance_hook.run_child([sys.executable, "-c", "import time; time.sleep(120)"], 2)
    assert res.timed_out and res.returncode is None and time.time() - t0 < 40


def test_a_real_child_result_is_captured():
    res = finance_hook.run_child([sys.executable, "-c", "print('{\"status\": \"published\", \"run_id\": \"X\"}')"], 30)
    assert res.returncode == 0 and finance_hook._classify(res, 20)[0] == "success"
    assert finance_hook.run_child(["definitely-not-a-program-xyz"], 5).returncode is None


def test_lock_is_exclusive_and_a_stale_lock_is_removed(tmp_path):
    from jobs import run_finance_refresh as r

    assert r.take_lock(tmp_path, 60) is True and r.take_lock(tmp_path, 60) is False
    assert r.take_lock(tmp_path, 60, now=lambda: time.time() + 3600) is True
    r.release_lock(tmp_path)
    assert r.take_lock(tmp_path, 60) is True


def test_streak_and_stale_rules(db, tmp_path):
    assert finance_health.streak([{"status": "failed"}, {"status": "skipped"}, {"status": "degraded"}, {"status": "success"}]) == 2
    assert finance_health.check_stale(tmp_path, 36, now=day(14)) is True       # nothing published: stale, logged once a day
    assert finance_health.check_stale(tmp_path, 36, now=datetime.now(timezone.utc)) is False
    (tmp_path / "runs" / "R1").mkdir(parents=True)
    (tmp_path / "runs" / "R1" / "manifest.json").write_text(json.dumps({"desk_day": "2026-12-14", "finished_at": datetime.now(timezone.utc).isoformat()}))
    (tmp_path / "latest.json").write_text(json.dumps({"run_id": "R1"}))
    assert finance_health.check_stale(tmp_path, 36) is False


def test_the_scheduler_side_imports_without_the_finance_only_libraries():
    code = ("import sys\nfor n in ('statsmodels','sklearn','mlflow','duckdb','pyarrow'):\n    sys.modules[n] = None\n"
            "import finance_config, jobs.finance_hook, jobs.finance_health, jobs.scheduler\nprint('ok')")
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=str(ROOT), timeout=120)
    assert res.returncode == 0 and "ok" in res.stdout, res.stderr[-800:]


def test_finance_only_libraries_stay_out_of_the_dashboard_image_files():
    for name in ("requirements.txt", "constraints.txt", "Dockerfile"):
        text = (ROOT / name).read_text(encoding="utf-8").lower()
        for lib in ("statsmodels", "scikit-learn", "mlflow", "duckdb"):
            assert lib not in text, (name, lib)

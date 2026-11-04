"""The optional dashboard password: nothing is shown before login, attempts are limited, comparison is constant-time."""
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

import auth
import config
import storage

ROOT = Path(__file__).resolve().parent.parent
APP = str(ROOT / "app.py")
RESEARCH = str(ROOT / "pages" / "1_Research.py")
SECRET = "correct horse battery staple"


@pytest.fixture(autouse=True)
def fresh_limiter(monkeypatch):
    """Autouse: start each test with a fresh login limiter and no real delay after a wrong guess."""
    auth.reset_limiter()
    monkeypatch.setattr(auth, "_sleep", lambda s: None)           # no real delay after a failed guess
    yield
    auth.reset_limiter()


@pytest.fixture
def locked(monkeypatch, db):
    """A dashboard with a password and a brief in the database that must stay hidden until login."""
    monkeypatch.setenv("DASHBOARD_PASSWORD", SECRET)
    storage.save_brief(storage.utcnow()[:10], "published", 0.95, "## Headline view\n\nVISIBLE-ONLY-AFTER-LOGIN", {})
    return db


def submit(at, password):
    """Type a password into the login form, press 'Sign in' and re-run the app."""
    at.text_input[0].input(password)
    [b for b in at.button if b.label == "Sign in"][0].click()
    return at.run()


def page_text(at):
    """All visible markdown, title and header text of the rendered page, joined."""
    return " ".join([m.value for m in at.markdown] + [t.value for t in at.title] + [h.value for h in at.header])


def test_without_a_password_the_dashboard_is_open(db):
    """With no DASHBOARD_PASSWORD the dashboard renders straight away."""
    at = AppTest.from_file(APP, default_timeout=60).run()
    assert not at.exception and "Oil & Gas Morning Intelligence" in page_text(at)
    assert not any(t.value == "Sign in" for t in at.title)


def test_nothing_is_shown_before_login(locked):
    """With a password set, only the login form renders: no brief, metrics, tables or refresh controls."""
    at = AppTest.from_file(APP, default_timeout=60).run()
    assert not at.exception
    assert [t.value for t in at.title] == ["Sign in"]
    assert "VISIBLE-ONLY-AFTER-LOGIN" not in page_text(at) and "Morning brief" not in page_text(at)
    assert len(at.metric) == 0 and len(at.dataframe) == 0 and len(at.sidebar.radio) == 0   # no refresh controls either


def test_the_research_page_is_gated_too(locked):
    """The Research page also shows only the login form before sign-in."""
    at = AppTest.from_file(RESEARCH, default_timeout=60).run()
    assert [t.value for t in at.title] == ["Sign in"] and len(at.warning) == 0


def test_wrong_password_is_rejected_and_right_one_opens_the_dashboard(locked):
    """A wrong password gets an error; the right one opens the dashboard and shows 'Sign out'."""
    at = AppTest.from_file(APP, default_timeout=60).run()
    at = submit(at, "nope")
    assert [e.value for e in at.error] == ["Wrong password."] and [t.value for t in at.title] == ["Sign in"]
    at = submit(at, SECRET)
    assert not at.exception and "Oil & Gas Morning Intelligence" in page_text(at)
    assert "VISIBLE-ONLY-AFTER-LOGIN" in page_text(at)
    assert any(b.label == "Sign out" for b in at.sidebar.button)


def test_sign_out_returns_to_the_login_form(locked):
    """Pressing 'Sign out' brings the login form back."""
    at = submit(AppTest.from_file(APP, default_timeout=60).run(), SECRET)
    [b for b in at.sidebar.button if b.label == "Sign out"][0].click()
    at.run()
    assert [t.value for t in at.title] == ["Sign in"]


def test_too_many_failures_lock_everyone_out_even_with_the_right_password(locked):
    """After the maximum failures, even the right password is refused, in every session."""
    at = AppTest.from_file(APP, default_timeout=60).run()
    for _ in range(config.DASHBOARD_LOGIN_MAX_ATTEMPTS):
        at = submit(at, "guess")
    assert any("Too many failed attempts" in e.value for e in at.error)
    at = submit(at, SECRET)
    assert [t.value for t in at.title] == ["Sign in"] and any("Too many failed attempts" in e.value for e in at.error)
    other_tab = AppTest.from_file(APP, default_timeout=60).run()                 # a new session shares the lockout
    other_tab = submit(other_tab, SECRET)
    assert [t.value for t in other_tab.title] == ["Sign in"]


def test_limiter_lockout_expires_after_the_window():
    """The lockout starts at the fifth failure and ends once the window has passed."""
    now = {"t": 1000.0}
    limiter = auth.LoginLimiter(clock=lambda: now["t"])
    for _ in range(4):
        limiter.record_failure(max_attempts=5, lockout_s=60)
    assert limiter.locked_for() == 0
    limiter.record_failure(5, 60)
    assert limiter.locked_for() == pytest.approx(60)
    now["t"] += 61
    assert limiter.locked_for() == 0


def test_old_failures_do_not_count_towards_the_lockout():
    """Failures older than the window are forgotten."""
    now = {"t": 0.0}
    limiter = auth.LoginLimiter(clock=lambda: now["t"])
    for _ in range(4):
        limiter.record_failure(5, 60)
    now["t"] = 120
    assert limiter.record_failure(5, 60) == 1 and limiter.locked_for() == 0


def test_password_comparison():
    """Exact matches pass; extra spaces, empty, None and wrong passwords fail; Unicode works."""
    assert auth.password_matches(SECRET, SECRET)
    assert not auth.password_matches(SECRET + " ", SECRET) and not auth.password_matches("", SECRET)
    assert not auth.password_matches(None, SECRET)
    assert auth.password_matches("pässwörd-密码", "pässwörd-密码")


def test_comparison_uses_a_constant_time_primitive(monkeypatch):
    """The comparison goes through hmac.compare_digest on equal-length digests."""
    calls = []
    real = auth.hmac.compare_digest
    monkeypatch.setattr(auth.hmac, "compare_digest", lambda a, b: calls.append((len(a), len(b))) or real(a, b))
    auth.password_matches("short", "a much longer expected password")
    assert calls == [(32, 32)]                                        # equal-length digests, whatever the inputs


# ---- on-demand news update (REFRESH_PASSWORD) -------------------------------

def sidebar_text(at):
    """Sidebar subheaders and buttons, joined."""
    return " ".join([s.value for s in at.sidebar.subheader] + [b.label for b in at.sidebar.button])


def test_update_control_is_hidden_without_refresh_password(db):
    """No REFRESH_PASSWORD: no form and no button, so the dashboard cannot spend money."""
    at = AppTest.from_file(APP, default_timeout=60).run()
    assert not at.exception and "Update news now" not in sidebar_text(at)


def test_update_needs_the_refresh_password(monkeypatch, db):
    """With REFRESH_PASSWORD set, a wrong password keeps the button hidden and the right one reveals it."""
    monkeypatch.setenv("REFRESH_PASSWORD", SECRET)
    at = AppTest.from_file(APP, default_timeout=60).run()
    assert "Update news now" in sidebar_text(at) and "Update news and brief" not in sidebar_text(at)
    at.sidebar.text_input[0].input("wrong")
    [b for b in at.sidebar.button if b.label == "Unlock"][0].click()
    at = at.run()
    assert "Update news and brief" not in sidebar_text(at) and any("Wrong password" in e.value for e in at.sidebar.error)
    at.sidebar.text_input[0].input(SECRET)
    [b for b in at.sidebar.button if b.label == "Unlock"][0].click()
    at = at.run()
    assert not at.exception and "Update news and brief" in sidebar_text(at)


def test_refresh_password_locks_out_after_repeated_failures(monkeypatch, db):
    """Failed refresh guesses hit the shared lockout; the right password no longer works while it lasts."""
    monkeypatch.setenv("REFRESH_PASSWORD", SECRET)
    at = AppTest.from_file(APP, default_timeout=60).run()
    for _ in range(config.DASHBOARD_LOGIN_MAX_ATTEMPTS):
        at.sidebar.text_input[0].input("nope")
        [b for b in at.sidebar.button if b.label == "Unlock"][0].click()
        at = at.run()
    at.sidebar.text_input[0].input(SECRET)
    [b for b in at.sidebar.button if b.label == "Unlock"][0].click()
    at = at.run()
    assert "Update news and brief" not in sidebar_text(at) and any("Too many" in e.value for e in at.sidebar.error)


def test_manual_refresh_runs_the_steps_once_and_honours_the_cap(monkeypatch, db):
    """manual_refresh runs collection, ingestion and evaluation under one cost_run, and the claim caps presses."""
    from jobs import manual_refresh as mr
    calls = []
    monkeypatch.setattr(mr, "run_collection", lambda: calls.append("collect"))
    monkeypatch.setattr(mr, "run_ingestion", lambda: calls.append("ingest"))
    monkeypatch.setattr(mr, "run_evaluation", lambda: calls.append("evaluate") or "published")
    monkeypatch.setattr(mr, "check_eval_trend", lambda: calls.append("trend"))
    first = mr.manual_refresh()
    assert first == {"ran": True, "errors": [], "brief_status": "published"}
    assert calls == ["collect", "ingest", "evaluate", "trend"]
    assert [r for r in storage.recent_run_costs(20) if r["job_name"] == "manual_refresh"]
    assert mr.manual_refresh()["ran"] is False and calls.count("collect") == 1   # cooldown refuses the second press


def test_manual_refresh_reports_a_failed_step_and_continues(monkeypatch, db):
    """A failing collection is reported but ingestion and the brief still run."""
    from jobs import manual_refresh as mr
    monkeypatch.setattr(mr, "run_collection", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    monkeypatch.setattr(mr, "run_ingestion", lambda: None)
    monkeypatch.setattr(mr, "run_evaluation", lambda: "flagged_for_review")
    monkeypatch.setattr(mr, "check_eval_trend", lambda: None)
    result = mr.manual_refresh()
    assert result["ran"] and result["brief_status"] == "flagged_for_review"
    assert result["errors"] == ["run_collection failed: boom"]

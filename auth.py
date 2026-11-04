"""Optional dashboard password. Off unless DASHBOARD_PASSWORD is set.

Call require_login() at the top of every page, before anything is read or rendered. It is a single shared password
for local use: constant-time comparison, a per-session login flag, and a lockout that is shared by all sessions in
the server process (so reloading the page or opening a new tab does not reset the attempt count). It is NOT a
substitute for platform-level authentication: a real deployment should put the dashboard behind its own login or
VPN (see docs/REFERENCE.md).
"""
import hashlib
import hmac
import threading
import time

import streamlit as st

import config


class LoginLimiter:
    """After `max_attempts` failures within `lockout_s` seconds, refuse all logins for `lockout_s` seconds."""

    def __init__(self, clock=time.monotonic):
        """Create a limiter with an injectable clock (tests pass a fake one)."""
        self.clock = clock
        self.lock = threading.Lock()
        self.failures = []
        self.locked_until = 0.0

    def locked_for(self):
        """Seconds of lockout left, 0 if logins are allowed."""
        with self.lock:
            return max(0.0, self.locked_until - self.clock())

    def record_failure(self, max_attempts, lockout_s):
        """Count a failed login; once max_attempts fall inside the window, start a lockout. Returns the failures still counted."""
        with self.lock:
            now = self.clock()
            self.failures = [t for t in self.failures if now - t < lockout_s] + [now]
            if len(self.failures) >= max_attempts:
                self.locked_until = now + lockout_s
                self.failures = []
            return len(self.failures)

    def record_success(self):
        """Forget earlier failed attempts after a correct password."""
        with self.lock:
            self.failures = []


_sleep = time.sleep  # a module attribute so tests can replace it without touching time.sleep globally
_LIMITER = LoginLimiter()  # module state: shared by every session of the server process


def password_matches(given, expected):
    """Constant-time comparison (compares fixed-length digests, so length is not leaked either)."""
    return hmac.compare_digest(hashlib.sha256((given or "").encode()).digest(),
                               hashlib.sha256(expected.encode()).digest())


_GATE_LIMITERS = {"refresh": LoginLimiter(), "live": LoginLimiter()}  # one per gate: guessing at one never locks another


def reset_limiter():
    """Replace every shared limiter with a fresh one (used by tests)."""
    global _LIMITER
    _LIMITER = LoginLimiter()
    for name in _GATE_LIMITERS:
        _GATE_LIMITERS[name] = LoginLimiter()


def _password_gate(setting, name, label):
    """Shared body of the spending gates: False when `setting` is unset (feature off). Otherwise shows a password form
    until this session enters it (same constant-time check, delay and lockout as the login) and returns True once it
    has. Unlike require_login it never stops the page."""
    expected = config.get(setting)
    if not expected:
        return False
    if st.session_state.get(f"{name}_unlocked"):
        return True
    with st.form(f"{name}_unlock_form"):
        given = st.text_input(label, type="password")
        submitted = st.form_submit_button("Unlock")
    limiter = _GATE_LIMITERS[name]
    wait = limiter.locked_for()
    if wait:
        st.error(f"Too many failed attempts. Try again in {int(wait // 60) + 1} minute(s).")
    elif submitted:
        if password_matches(given, expected):
            limiter.record_success()
            st.session_state[f"{name}_unlocked"] = True
            st.rerun()
        failures = limiter.record_failure(config.DASHBOARD_LOGIN_MAX_ATTEMPTS, config.DASHBOARD_LOGIN_LOCKOUT_MIN * 60)
        _sleep(min(float(failures), 3.0))
        st.error("Wrong password." if failures else "Too many failed attempts. Locked for a while.")
    return False


def refresh_unlocked():
    """Gate for the sidebar's on-demand news update (REFRESH_PASSWORD)."""
    return _password_gate("REFRESH_PASSWORD", "refresh", "Update password")


def live_unlocked():
    """Gate for the live-report page (LIVE_REPORT_PASSWORD)."""
    return _password_gate("LIVE_REPORT_PASSWORD", "live", "Live report password")


def require_login():
    """Stop the page with a login form until the password is entered. Does nothing when no password is set."""
    expected = config.get("DASHBOARD_PASSWORD")
    if not expected:
        return
    if st.session_state.get("authenticated"):
        if st.sidebar.button("Sign out", key="auth_sign_out"):
            st.session_state["authenticated"] = False
            st.rerun()
        return

    st.title("Sign in")
    max_attempts = config.DASHBOARD_LOGIN_MAX_ATTEMPTS
    lockout_s = config.DASHBOARD_LOGIN_LOCKOUT_MIN * 60
    with st.form("login_form"):
        given = st.text_input("Password", type="password")
        submitted = st.form_submit_button("Sign in")
    wait = _LIMITER.locked_for()
    if wait:
        st.error(f"Too many failed attempts. Try again in {int(wait // 60) + 1} minute(s).")
    elif submitted:
        if password_matches(given, expected):
            _LIMITER.record_success()
            st.session_state["authenticated"] = True
            st.rerun()
        failures = _LIMITER.record_failure(max_attempts, lockout_s)
        _sleep(min(float(failures), 3.0))  # slow guessing down; the lockout is the hard limit
        st.error("Wrong password." if failures else "Too many failed attempts. Login is locked for a while.")
    st.stop()

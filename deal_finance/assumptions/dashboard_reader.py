"""Read-only view of the live dashboard store for the market-assumptions layer.

Only the `storage` read helpers listed in READ_FUNCTIONS are called, and a failure in one becomes a warning in the
result, not an exception. Real prices are indicative public proxies, never settlement prices. In demo mode `storage`
opens the frozen snapshot read-only and the date comes from `demo_mode.now()`.
"""
from __future__ import annotations

import json
from datetime import timedelta

import pandas as pd

from deal_finance.assumptions.market_assumptions import assumptions

READ_FUNCTIONS = ("latest_daily", "eia_weekly", "events_between", "sentiment_history", "latest_brief")
PROXY_NOTE = "Real prices are indicative public proxies (daily closes of front-month quotes), not settlement prices."
# the store's own series keys (storage.save_eia_weekly), not EIA's series ids
EIA_SERIES = ("crude_stocks", "distillate_stocks", "gas_storage")


def _call(store, name: str, *args):
    if name not in READ_FUNCTIONS:
        raise PermissionError(f"{name} is not an allowed read helper")
    return getattr(store, name)(*args)


def real_price_frame(rows: list, indicator_key: str, unit: str) -> pd.DataFrame:
    """price_daily rows (newest first) -> benchmark/unit/valid_date/price/recorded_at/source, oldest first."""
    hour = int(assumptions()["recorded_hour_utc"])
    data = [{"benchmark": indicator_key, "unit": unit, "valid_date": pd.Timestamp(r["day"]), "price": float(r["close"])}
            for r in rows if r.get("close") is not None]
    out = pd.DataFrame(data, columns=["benchmark", "unit", "valid_date", "price"])
    out["recorded_at"] = out["valid_date"].dt.normalize() + pd.Timedelta(hours=hour)
    out["source"] = "dashboard_price_daily"
    return out.sort_values("valid_date").reset_index(drop=True)


def market_context(store=None, days: int = 90, event_days: int = 7) -> dict:
    """Prices, EIA weekly points, sentiment, upcoming events and the latest brief's key points, plus `warnings`."""
    if store is None:
        import storage as store  # lazy: importing storage opens (and migrates) the configured store
    import demo_mode

    now = demo_mode.now()
    cfg = assumptions()["crude_reference"]
    out = {"as_of": now.isoformat(), "note": PROXY_NOTE, "warnings": [], "prices": pd.DataFrame(), "eia": {},
           "sentiment": pd.DataFrame(), "events": [], "key_points": None, "brief_date": None}

    def guarded(label, fn):
        try:
            return fn()
        except Exception as e:  # degrade visibly: a missing table or empty store must not stop the finance run
            out["warnings"].append(f"{label}: {type(e).__name__}: {e}")
            return None

    rows = guarded("prices", lambda: _call(store, "latest_daily", cfg["real_indicator_key"], days))
    if rows:
        out["prices"] = real_price_frame(rows, cfg["real_indicator_key"], cfg["unit"])
    for series in EIA_SERIES:
        got = guarded(f"eia:{series}", lambda s=series: _call(store, "eia_weekly", s, 5))
        if got:
            out["eia"][series] = got
    sent = guarded("sentiment", lambda: _call(store, "sentiment_history", 30))
    if sent:
        out["sentiment"] = pd.DataFrame(sent)
    start = now.date().isoformat()
    end = (now.date() + timedelta(days=event_days)).isoformat()
    out["events"] = guarded("events", lambda: _call(store, "events_between", start, end)) or []
    brief = guarded("brief", lambda: _call(store, "latest_brief"))
    if brief:
        out["brief_date"] = brief.get("date")
        raw = brief.get("key_points_json")
        if raw:
            out["key_points"] = guarded("key_points", lambda: json.loads(raw))
    return out

# ruff: noqa: E501
"""Settings of the finance refresh job, read from the environment at call time (`config.get`), in ONE place. Every default means "off". Never raises at import.

Light module (standard library and config only): the scheduler process imports it. A bad value raises ValueError from `load()`; the hook turns that into a
logged warning and a disabled finance job, never a stopped scheduler. SYNTHETIC DATA ONLY."""
from __future__ import annotations

from dataclasses import dataclass

import config

WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


@dataclass(frozen=True)
class FinanceSettings:
    enabled: bool = False
    seed: int | None = None
    timeout_min: int = 20
    retrain_weekday: int = 0
    use_market_features: bool = False
    stale_hours: int = 36
    min_free_mb: int = 0


def _bool(name: str, default: bool) -> bool:
    raw = (config.get(name, "") or "").strip().lower()
    if not raw:
        return default
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    raise ValueError(f"{name} must be true or false, got {raw!r}")


def _int(name: str, default, low: int, high: int | None = None):
    raw = (config.get(name, "") or "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ValueError(f"{name} must be a whole number, got {raw!r}") from None
    if value < low or (high is not None and value > high):
        raise ValueError(f"{name} must be between {low} and {high if high is not None else 'any'}, got {value}")
    return value


def load() -> FinanceSettings:
    raw_day = (config.get("FORECAST_FULL_RETRAIN_WEEKDAY", "") or "").strip().lower()
    if not raw_day:
        weekday = 0
    elif raw_day in WEEKDAYS:
        weekday = WEEKDAYS.index(raw_day)
    elif raw_day.isdigit() and 0 <= int(raw_day) <= 6:
        weekday = int(raw_day)
    else:
        raise ValueError(f"FORECAST_FULL_RETRAIN_WEEKDAY must be a weekday name or 0-6, got {raw_day!r}")
    return FinanceSettings(
        enabled=_bool("FINANCE_ENABLED", False),
        seed=_int("FINANCE_SEED", None, 0),
        timeout_min=_int("FINANCE_REFRESH_TIMEOUT_MIN", 20, 1, 240),
        retrain_weekday=weekday,
        use_market_features=_bool("FINANCE_USE_MARKET_FEATURES", False),
        stale_hours=_int("FINANCE_STALE_HOURS", 36, 1, 24 * 30),
        min_free_mb=_int("FINANCE_MIN_FREE_MB", 0, 0),
    )

"""Market assumptions: benchmark map, unit conversion, FX and price tables with as-of access.

Every table row carries `valid_date` (the day it applies to), `recorded_at` (when it became known), `as_of_ts` (when
the assumption set was built) and `source`. An as-of query for T uses `recorded_at <= T` and never sees later rows.
All values come from config/market_assumptions.yaml and are labelled with a status; none is a verified market fact.
Real dashboard prices are indicative public proxies, never settlement prices.
"""
from __future__ import annotations

import hashlib

import numpy as np
import pandas as pd

from deal_finance.settings import load_yaml

TRADING_DAYS_PER_YEAR = 252  # calendar convention for scaling annual volatility to daily steps


def assumptions() -> dict:
    return load_yaml("market_assumptions.yaml")


def derive_seed(base_seed: int, *parts) -> int:
    """A stable integer seed from a base seed and labels (Python's hash() is salted per process, so it is not used)."""
    digest = hashlib.sha256("|".join([str(base_seed), *map(str, parts)]).encode()).hexdigest()
    return int(digest[:8], 16)


# ---- benchmark map --------------------------------------------------------

def benchmark_for(product: str) -> dict:
    """{benchmark, unit, anchor, annual_vol, status} for a product."""
    table = assumptions()["benchmarks"]
    if product not in table:
        raise KeyError(f"no benchmark mapped for product {product!r}")
    return table[product]


def products() -> list:
    return list(assumptions()["benchmarks"])


# ---- units ---------------------------------------------------------------

def bbl_per_mt(grade: str) -> float:
    densities = assumptions()["density_bbl_per_mt"]
    if grade == "status" or grade not in densities:
        raise KeyError(f"no density for grade {grade!r}")
    return float(densities[grade])


def convert_price(value: float, from_unit: str, to_unit: str, grade: str) -> float:
    """USD/BBL <-> USD/MT for a grade. A price per barrel times barrels per tonne is a price per tonne."""
    f, t = from_unit.upper(), to_unit.upper()
    if f == t and f in ("USD/BBL", "USD/MT"):
        return float(value)
    if (f, t) == ("USD/BBL", "USD/MT"):
        return float(value) * bbl_per_mt(grade)
    if (f, t) == ("USD/MT", "USD/BBL"):
        return float(value) / bbl_per_mt(grade)
    raise ValueError(f"unsupported price conversion {from_unit} -> {to_unit}")


def convert_quantity(value: float, from_unit: str, to_unit: str, grade: str) -> float:
    f, t = from_unit.upper(), to_unit.upper()
    if f == t and f in ("MT", "BBL"):
        return float(value)
    if (f, t) == ("MT", "BBL"):
        return float(value) * bbl_per_mt(grade)
    if (f, t) == ("BBL", "MT"):
        return float(value) / bbl_per_mt(grade)
    raise ValueError(f"unsupported quantity conversion {from_unit} -> {to_unit}")


def mwh_to_mmbtu(value: float) -> float:
    return float(value) * assumptions()["energy"]["mmbtu_per_mwh"]


def mmbtu_to_mwh(value: float) -> float:
    return float(value) / assumptions()["energy"]["mmbtu_per_mwh"]


def mmbtu_to_gj(value: float) -> float:
    return float(value) * assumptions()["energy"]["gj_per_mmbtu"]


# ---- as-of helpers -------------------------------------------------------

def as_of_timestamp(as_of) -> pd.Timestamp:
    """A date means the end of that day (everything recorded on it is known); a timestamp is used as given."""
    def end_of_day(ts: pd.Timestamp) -> pd.Timestamp:
        return ts.normalize() + pd.Timedelta(hours=23, minutes=59, seconds=59)

    if hasattr(as_of, "hour"):                      # datetime or Timestamp: used exactly as given
        return pd.Timestamp(as_of)
    if isinstance(as_of, str) and len(as_of.strip()) > 10:   # "2026-09-01 08:00" style text carries a time
        return pd.Timestamp(as_of)
    return end_of_day(pd.Timestamp(as_of))          # a plain date (or "2026-09-01")


def _recorded_at(valid_dates: pd.Series) -> pd.Series:
    hour = int(assumptions()["recorded_hour_utc"])
    return pd.to_datetime(valid_dates).dt.normalize() + pd.Timedelta(hours=hour)


def known_as_of(table: pd.DataFrame, as_of) -> pd.DataFrame:
    """Rows recorded at or before as_of."""
    return table[table["recorded_at"] <= as_of_timestamp(as_of)]


# ---- FX ------------------------------------------------------------------

def fx_table(start, end, as_of_ts, seed: int) -> pd.DataFrame:
    """Daily USD-per-unit table for every configured currency: pegs are constant, anchored currencies follow a seeded
    walk rescaled so the last day equals the configured anchor. Synthetic; no real feed is used."""
    cfg = assumptions()["fx"]
    days = pd.date_range(pd.Timestamp(start), pd.Timestamp(end), freq="D")
    frames = []
    for ccy, per_usd in cfg.get("pegs", {}).items():
        frames.append(pd.DataFrame({"currency": ccy, "valid_date": days, "usd_per_unit": 1.0 / float(per_usd),
                                    "source": "peg"}))
    for ccy, anchor in cfg.get("anchors", {}).items():
        vol = float(cfg["annual_vol"][ccy])
        rng = np.random.default_rng(derive_seed(seed, "fx", ccy))
        steps = rng.normal(0.0, vol / np.sqrt(TRADING_DAYS_PER_YEAR), len(days))
        path = np.exp(np.cumsum(steps))
        path = path * (float(anchor) / path[-1])
        frames.append(pd.DataFrame({"currency": ccy, "valid_date": days, "usd_per_unit": path,
                                    "source": "synthetic_walk"}))
    out = pd.concat(frames, ignore_index=True)
    out["recorded_at"] = _recorded_at(out["valid_date"])
    out["as_of_ts"] = pd.Timestamp(as_of_ts)
    return out.sort_values(["currency", "valid_date"]).reset_index(drop=True)


def rate_date(purpose: str, invoice_date=None, period_end=None, value_date=None):
    """Which date's rate applies for a purpose (invoice, accrual, settlement), per config."""
    choice = assumptions()["fx"]["rate_choice"][purpose]
    dates = {"invoice_date": invoice_date, "period_end": period_end, "value_date": value_date}
    if dates[choice] is None:
        raise ValueError(f"purpose {purpose!r} needs {choice}")
    return dates[choice]


def usd_per_unit_as_of(table: pd.DataFrame, currency: str, valid_date, as_of) -> float | None:
    """USD per 1 unit of currency: the latest known row with valid_date <= the requested date and recorded_at <= as_of.
    USD is always 1.0. None when nothing was known yet."""
    if currency == assumptions()["reporting_currency"]:
        return 1.0
    rows = known_as_of(table[table["currency"] == currency], as_of)
    rows = rows[rows["valid_date"] <= pd.Timestamp(valid_date)]
    return None if rows.empty else float(rows.sort_values("valid_date").iloc[-1]["usd_per_unit"])


def to_usd(amount: float, currency: str, table: pd.DataFrame, valid_date, as_of) -> float | None:
    rate = usd_per_unit_as_of(table, currency, valid_date, as_of)
    return None if rate is None else float(amount) * rate


# ---- prices --------------------------------------------------------------

def synthetic_price_walk(benchmark: str, unit: str, start, end, anchor: float, annual_vol: float, as_of_ts,
                         seed: int) -> pd.DataFrame:
    """Business-day prices from a seeded walk rescaled so the last day equals the anchor (a placeholder level)."""
    days = pd.bdate_range(pd.Timestamp(start), pd.Timestamp(end))
    rng = np.random.default_rng(derive_seed(seed, "price", benchmark))
    steps = rng.normal(0.0, annual_vol / np.sqrt(TRADING_DAYS_PER_YEAR), len(days))
    path = np.exp(np.cumsum(steps))
    path = path * (float(anchor) / path[-1])
    out = pd.DataFrame({"benchmark": benchmark, "unit": unit, "valid_date": days, "price": path,
                        "price_source": "synthetic_walk", "source": "synthetic"})
    out["recorded_at"] = _recorded_at(out["valid_date"])
    out["as_of_ts"] = pd.Timestamp(as_of_ts)
    return out


def splice_with_real(synthetic: pd.DataFrame, real: pd.DataFrame) -> tuple:
    """Real prices for the days they exist, scaled synthetic history before them so the level is continuous.

    `real` needs benchmark, unit, valid_date, price, recorded_at, source. Returns (table, info). The synthetic rows
    before the first real day are multiplied by real_first / synthetic_at_or_before_first_real. With no real rows the
    synthetic table is returned unchanged; with no synthetic day on or before the first real day only real rows remain.
    `price_source` is "real_proxy" or "synthetic_walk" on every row."""
    if real is None or real.empty:
        return synthetic.copy(), {"spliced": False, "factor": 1.0, "reason": "no real prices"}
    real = real.sort_values("valid_date").copy()
    real["price_source"] = "real_proxy"
    first = real.iloc[0]
    earlier = synthetic[synthetic["valid_date"] <= first["valid_date"]].sort_values("valid_date")
    if earlier.empty:
        return real.reset_index(drop=True), {"spliced": False, "factor": 1.0, "reason": "no synthetic history before real"}
    factor = float(first["price"]) / float(earlier.iloc[-1]["price"])
    kept = synthetic[synthetic["valid_date"] < first["valid_date"]].copy()
    kept["price"] = kept["price"] * factor
    if "as_of_ts" not in real.columns and "as_of_ts" in synthetic.columns:
        real["as_of_ts"] = synthetic["as_of_ts"].iloc[0]
    out = pd.concat([kept, real], ignore_index=True).sort_values("valid_date").reset_index(drop=True)
    return out, {"spliced": True, "factor": factor, "first_real_date": str(first["valid_date"])[:10]}


def price_as_of(table: pd.DataFrame, benchmark: str, valid_date, as_of) -> dict | None:
    """The latest known price on or before valid_date, recorded at or before as_of, or None."""
    rows = known_as_of(table[table["benchmark"] == benchmark], as_of)
    rows = rows[rows["valid_date"] <= pd.Timestamp(valid_date)]
    if rows.empty:
        return None
    r = rows.sort_values("valid_date").iloc[-1]
    return {"price": float(r["price"]), "valid_date": r["valid_date"], "price_source": r.get("price_source")}


def pricing_period_average(table: pd.DataFrame, benchmark: str, bill_of_lading_date, as_of) -> dict:
    """Average of the benchmark over the configured window around the bill of lading date, using only prices known
    at as_of. `complete` is False while part of the window is still in the future of as_of (an open pricing period)."""
    rule = assumptions()["pricing_period_rule"]
    bl = pd.Timestamp(bill_of_lading_date)
    start = bl - pd.Timedelta(days=int(rule["days_before"]))
    end = bl + pd.Timedelta(days=int(rule["days_after"]))
    rows = known_as_of(table[table["benchmark"] == benchmark], as_of)
    rows = rows[(rows["valid_date"] >= start) & (rows["valid_date"] <= end)]
    return {"average": None if rows.empty else float(rows["price"].mean()), "n_observations": int(len(rows)),
            "window_start": start, "window_end": end, "complete": bool(as_of_timestamp(as_of).normalize() >= end)}

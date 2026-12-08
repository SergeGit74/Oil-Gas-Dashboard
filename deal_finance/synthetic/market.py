"""Seeded price and FX paths for the synthetic world, with the TERM-0001 overrides applied.

Prices: one path per benchmark, anchored on its first day (a placeholder level from market_assumptions.yaml), business
days only, deterministic from (seed, benchmark) and independent of how long the path is. FX: Phase 1's fx_table over a
fixed horizon. Every row carries valid_date, recorded_at and price_source.
"""
from __future__ import annotations

import datetime as dt

import numpy as np
import pandas as pd

from deal_finance.assumptions import market_assumptions as ma
from deal_finance.synthetic import scenarios as sc

PATH_LENGTH = 1200  # business days drawn per benchmark; a prefix of a longer path equals the shorter path


class Market:
    def __init__(self, spec, seed: int, baseline_start: dt.date, series_start: dt.date | None = None):
        self.spec, self.seed, self.start = spec, seed, baseline_start
        self.series_start = series_start or baseline_start - dt.timedelta(days=spec.warmup_days)
        cfg = ma.assumptions()
        self.rule = cfg["pricing_period_rule"]
        end = baseline_start + dt.timedelta(days=int(spec["market_horizon_days"]))
        # start a few days early so a weekend or holiday on the first world day still has a prior business-day price
        self.days = pd.bdate_range(pd.Timestamp(self.series_start) - pd.Timedelta(days=4), pd.Timestamp(end))
        specs = {v["benchmark"]: v for v in cfg["benchmarks"].values()}
        specs[cfg["crude_reference"]["benchmark"]] = cfg["crude_reference"]
        self.benchmarks = {name: v for name, v in specs.items()}
        self._series = {}
        for name, v in self.benchmarks.items():
            rng = np.random.default_rng(ma.derive_seed(seed, "synthetic-price", name))
            steps = rng.normal(0.0, float(v["annual_vol"]) / np.sqrt(ma.TRADING_DAYS_PER_YEAR), PATH_LENGTH)
            path = float(v["anchor"]) * np.exp(np.cumsum(steps) - steps[0])  # first day equals the anchor
            self._series[name] = pd.Series(np.round(path[:len(self.days)], 2), index=self.days)
        self.fx = ma.fx_table(self.series_start, end, pd.Timestamp(self.series_start), seed).set_index(["currency", "valid_date"])
        self.overrides = self._apply_term_overrides()

    # ---- lookups (the generator knows the whole path; recorded_at only governs when rows are emitted)
    def price(self, benchmark: str, day) -> float:
        s = self._series[benchmark]
        sub = s.loc[:pd.Timestamp(day)]
        if sub.empty:
            raise LookupError(f"no price for {benchmark} on or before {day}")
        return float(sub.iloc[-1])

    def window(self, bill_of_lading: dt.date):
        before, after = int(self.rule["days_before"]), int(self.rule["days_after"])
        return bill_of_lading - dt.timedelta(days=before), bill_of_lading + dt.timedelta(days=after)

    def window_average(self, benchmark: str, bill_of_lading: dt.date, window=None) -> float:
        start, end = window or self.window(bill_of_lading)
        s = self._series[benchmark].loc[pd.Timestamp(start):pd.Timestamp(end)]
        if s.empty:
            raise LookupError(f"no prices for {benchmark} in {start}..{end}")
        return float(s.mean())

    def usd_per_unit(self, currency: str, day) -> float:
        if currency == "USD":
            return 1.0
        sub = self.fx.loc[currency]
        sub = sub.loc[:pd.Timestamp(day)]
        return float(sub.iloc[-1]["usd_per_unit"])

    def price_table(self, benchmark: str, start: dt.date, end: dt.date) -> pd.DataFrame:
        s = self._series[benchmark].loc[pd.Timestamp(start):pd.Timestamp(end)]
        return pd.DataFrame({"benchmark": benchmark, "unit": self.benchmarks[benchmark]["unit"], "valid_date": s.index,
                             "price": s.to_numpy(), "price_source": "synthetic_walk", "source": "synthetic"})

    # ---- TERM-0001: plant the pricing-period move and the FX move
    def _apply_term_overrides(self) -> dict:
        if "TERM-0001" not in self.spec["scenarios"] or self.spec.baseline_days < 2:
            return {}
        c = sc.term_cfg(self.spec)
        tl = sc.term_timeline(self.spec, self.start)
        tot = sc.term_totals(self.spec)
        bench = ma.benchmark_for(c["commodity"])["benchmark"]
        base_level = self.price(bench, tl["created"])                       # P0 reference, before any override
        level = round(base_level + tot["price_increase_usd_mt"], 2)
        window_days = [d for d in self._series[bench].index
                       if pd.Timestamp(tl["first_window_start"]) <= d <= pd.Timestamp(tl["last_window_end"])]
        for d in window_days:                                                # every lot's window now averages `level`
            self._series[bench].loc[d] = level
        out = {"benchmark": bench, "reference_price": base_level, "window_level": level}
        fx_i = self.usd_per_unit("EUR", tl["freight_invoice"])
        f_total_eur = tot["freight_final_usd_mt"] * tot["q_total"] / fx_i
        delta = -tot["usd"]["fx"] / f_total_eur                              # fx impact is a margin loss: rate rises
        pay = (pd.Series(self.fx.loc["EUR"].index) <= pd.Timestamp(tl["freight_payment"])).sum() - 1
        key = ("EUR", self.fx.loc["EUR"].index[pay])
        self.fx.loc[key, "usd_per_unit"] = fx_i + delta
        out.update({"fx_invoice": fx_i, "fx_payment": fx_i + delta, "eur_freight_total": f_total_eur})
        return out

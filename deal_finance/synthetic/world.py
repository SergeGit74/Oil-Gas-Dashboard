"""The clean world, one recorded day at a time.

`World.clean_drop(day)` returns every row whose recorded_at date is `day`: it regenerates the deals created in the
lookback window (their rows are a pure function of the seed, so nothing is stored), keeps the rows recorded that day and
adds that day's price rows. Deal counts follow the weekday multipliers; the number of new deals per day is calibrated so
the steady-state row count matches `daily_rows`. After the cap (events-only days) no new deals are created.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

import numpy as np

from deal_finance.assumptions import market_assumptions as ma
from deal_finance.synthetic import lifecycle as lc
from deal_finance.synthetic import scenarios as sc
from deal_finance.synthetic.market import Market

PRICE_TABLE = "price_feeds"
ALL_TABLES = (*lc.TABLES, PRICE_TABLE)
ONE = dt.timedelta(days=1)


@dataclass
class CleanDrop:
    day: dt.date
    tables: dict = field(default_factory=lambda: {t: [] for t in ALL_TABLES})
    anomalies: list = field(default_factory=list)
    facts: list = field(default_factory=list)
    links: list = field(default_factory=list)


def _poisson(rng, lam: float) -> int:
    return int(rng.poisson(max(lam, 0.0)))


class World:
    def __init__(self, spec, seed: int, baseline_start: dt.date, events_only_days=None):
        self.spec, self.seed, self.start = spec, seed, baseline_start
        self.world_start = baseline_start - dt.timedelta(days=spec.warmup_days)   # first day a deal can be created
        if "TERM-0001" in spec["scenarios"] and spec.baseline_days >= 2:
            problems = sc.term_fits(spec, baseline_start, inside_baseline=False)
            if problems:
                raise ValueError("; ".join(problems))
        for name, cfg in spec["scenarios"].items():
            if name == "TERM-0001":
                continue
            offset = int(cfg["day_offset"])
            if baseline_start + dt.timedelta(days=offset) < self.world_start:
                raise ValueError(f"scenario {name} is dated {-offset} days before the baseline, "
                                 f"outside the {spec.warmup_days}-day warm-up")
        self.market = Market(spec, seed, baseline_start, self.world_start)
        self.ctx = lc.Ctx(spec, seed, self.market, baseline_start)
        self.events_only = set(events_only_days or ())
        self._deals: dict = {}
        self._counts: dict = {}
        self._first_index: dict = {self.world_start: 0}
        self.deals_per_day = calibrated_deals_per_day(spec, seed)

    # ---- flags (set by the runner as batches are registered)
    def set_events_only(self, day: dt.date, flag: bool) -> None:
        if flag:
            self.events_only.add(day)
        else:
            self.events_only.discard(day)
        for cache in (self._counts, self._deals):
            cache.clear()
        self._first_index = {self.world_start: 0}

    # ---- scenario placement
    def _scenario_days(self) -> dict:
        sc_cfg = self.spec["scenarios"]
        out = {}
        for name in ("DUP-0001", "REALLOC-0001", "SCAN-0001"):
            if name in sc_cfg:
                out[name] = self.start + dt.timedelta(days=int(sc_cfg[name]["day_offset"]))
        return out

    def forced_scan_invoice_nos(self) -> set:
        """Invoice numbers that SCAN-0001 forces to exist only as scans."""
        cfg = self.spec["scenarios"].get("SCAN-0001")
        if not cfg:
            return set()
        day = self.start + dt.timedelta(days=int(cfg["day_offset"]))
        out = set()
        for idx, kind, ordinal in self.deals_created(day):
            if kind == "NORMAL" and ordinal == int(cfg["deal_ordinal"]):
                rows = self.deal_rows(idx, day, kind, ordinal)
                out |= {f["data"]["invoice_no"] for f in rows.facts if f["kind"] == "scan_only_invoice"}
        return out

    # ---- how many deals are created each day, and their global indexes
    def count(self, day: dt.date) -> dict:
        """{'term': 0|1, 'peer': 0|1, 'normal': n} for the day (deterministic)."""
        if day in self._counts:
            return self._counts[day]
        term = int("TERM-0001" in self.spec["scenarios"] and self.spec.baseline_days >= 2
                   and day == sc.term_timeline(self.spec, self.start)["created"])
        normal = 0
        if day not in self.events_only:
            rng = lc.rng_for(self.seed, "count", day.isoformat())
            normal = _poisson(rng, self.deals_per_day * self.spec.weekday("trades")[day.weekday()])
            for name, d in self._scenario_days().items():
                if d == day:
                    scfg = self.spec["scenarios"][name]
                    need = 2 if name == "REALLOC-0001" else int(scfg["deal_ordinal"]) + 1
                    normal = max(normal, need)
        res = {"term": term, "peer": term, "normal": normal}
        self._counts[day] = res
        return res

    def first_index(self, day: dt.date) -> int:
        if day in self._first_index:
            return self._first_index[day]
        d = max(k for k in self._first_index if k <= day)
        idx = self._first_index[d]
        while d < day:
            c = self.count(d)
            idx += c["term"] + c["peer"] + c["normal"]
            d += ONE
            self._first_index[d] = idx
        return self._first_index[day]

    def deals_created(self, day: dt.date) -> list:
        """[(idx, kind, ordinal)] created on `day`; kind in TERM, PEER, NORMAL."""
        c = self.count(day)
        idx = self.first_index(day)
        out = []
        for kind, n in (("TERM", c["term"]), ("PEER", c["peer"]), ("NORMAL", c["normal"])):
            for ordinal in range(n):
                out.append((idx, kind, ordinal))
                idx += 1
        return out

    def deal_rows(self, idx: int, created: dt.date, kind: str, ordinal: int) -> lc.DealRows:
        if idx in self._deals:
            return self._deals[idx]
        forced, scenario, peer = (), None, None
        if kind == "TERM":
            scenario, peer = "TERM-0001", {"deal_id": lc.deal_id_for(idx + 1)}
        elif kind == "NORMAL":
            f = []
            for name, d in self._scenario_days().items():
                if d == created and name in ("DUP-0001", "SCAN-0001") and \
                        ordinal == int(self.spec["scenarios"][name]["deal_ordinal"]):
                    f.append(name)
            forced = tuple(f)
        rows = lc.build_deal(self.ctx, idx, created, forced=forced, scenario=scenario, peer=peer)
        self._postprocess(rows, idx, created, kind, ordinal)
        self._deals[idx] = rows
        return rows

    # ---- world-level net-zero reallocations (anomalies) between two deals
    def _postprocess(self, rows: lc.DealRows, idx: int, created: dt.date, kind: str, ordinal: int) -> None:
        if kind != "NORMAL":
            return
        sc_cfg = self.spec["scenarios"].get("REALLOC-0001")
        forced_here = bool(sc_cfg and created == self.start + dt.timedelta(days=int(sc_cfg["day_offset"])) and ordinal == 0)
        per_fortnight = self.spec.anomaly_rate("reallocation_per_fortnight")
        p = per_fortnight / max(1.0, self.deals_per_day * 14)
        rng = lc.rng_for(self.seed, "realloc", idx)
        draw, amount, lag = rng.random(), float(rng.uniform(40000, 120000)), int(rng.integers(5, 12))
        if idx < 1 or not (forced_here or draw < p):
            return
        donor = lc.deal_id_for(idx - 1) if not forced_here else lc.deal_id_for(idx + 1)
        if forced_here:
            amount, lag = float(sc_cfg["amount_usd"]), int(sc_cfg["post_lag_days"])
        day = created + dt.timedelta(days=lag)
        docs = []
        for n, (deal, drcr) in enumerate(((donor, "C"), (rows.deal_id, "D"))):
            doc = f"JE-{700000 + idx * lc.MAX_ROWS_PER_DEAL + (lc.MAX_ROWS_PER_DEAL - lc.RESERVED_ERP_SLOTS) + n}"
            gl = self.spec["costs"]["gl_account"]["Storage"]
            row = {"posting_date": day, "document_no": doc, "deal_id": deal, "gl_account": gl, "cost_center": "OPS01",
                   "vendor_customer": "", "currency": "USD", "amount": round(amount, 2), "dr_cr": drcr,
                   "period": day.strftime("%Y-%m"), "description": "Cost reallocation", "_rec": day, "_deal": rows.deal_id,
                   "_kind": "anomaly"}
            row["_uid"] = f"erp_accounting|{doc}|anomaly|{day.isoformat()}"
            rows.tables["erp_accounting"].append(row)
            docs.append(row["_uid"])
        scn = "REALLOC-0001" if forced_here else ""
        rows.anomalies.append({"type": "net_zero_reallocation", "deal_id": rows.deal_id, "uids": docs,
                               "size_usd": round(amount, 2), "scenario": scn,
                               "detail": f"{donor} credited, {rows.deal_id} debited; nets to zero overall, shifts margin"})

    # ---- one recorded day
    def clean_drop(self, day: dt.date) -> CleanDrop:
        out = CleanDrop(day)
        horizon = int(self.spec["max_lifecycle_days"])
        d = max(self.world_start, day - dt.timedelta(days=horizon))
        # a row lands in the drop of its own recorded_at date: the warm-up days are ordinary drops ("history"), no opening load

        def lands_here(when: dt.date) -> bool:
            return when == day

        while d <= day:
            for idx, kind, ordinal in self.deals_created(d):
                rows = self.deal_rows(idx, d, kind, ordinal)
                for t, items in rows.tables.items():
                    out.tables[t].extend(r for r in items if lands_here(r["_rec"]))
                uid_day = {r["_uid"]: r["_rec"] for items in rows.tables.values() for r in items}
                out.links.extend(m for m in rows.links if lands_here(uid_day.get(m["uid"], d)))
                for a in rows.anomalies:
                    if lands_here(min((uid_day[u] for u in a["uids"] if u in uid_day), default=d)):
                        out.anomalies.append(a)
                for f in rows.facts:
                    uids = f["data"].get("uids") or []
                    if lands_here(min((uid_day[u] for u in uids if u in uid_day), default=d)):
                        out.facts.append(f)
            d += ONE
        out.tables[PRICE_TABLE].extend(self.price_rows(day))
        return out

    # ---- price feed rows
    def price_rows(self, day: dt.date) -> list:
        if day.weekday() >= 5:
            return []
        cfg = ma.assumptions()
        vcfg = self.spec["vocabulary_extra"]
        carry = float(self.spec["lifecycle"]["curve_carry_per_month"])
        product_of = {v["benchmark"]: p for p, v in cfg["benchmarks"].items()}
        product_of[cfg["crude_reference"]["benchmark"]] = "Crude Oil"
        rng = lc.rng_for(self.seed, "pricerows", day.isoformat())
        rows = []
        for bench in sorted(self.market.benchmarks):
            px = self.market.price(bench, day)
            internal = rng.random() < float(vcfg["internal_snapshot_share"])
            source = "Internal snapshot" if internal else str(rng.choice(vcfg["price_source_synthetic"]))
            atype = str(rng.choice(["Indicative", "Delayed"])) if internal else lc._wchoice(
                rng, dict(zip(vcfg["assessment_types"], vcfg["assessment_weights"])))
            for m, curve in enumerate(("M+0", "M+1")):
                row = {"timestamp": day, "benchmark": bench, "product": product_of[bench],
                       "price_usd_bbl_or_mt": lc.r2(px * (1 + carry * m)), "currency": "USD",
                       "unit": self.market.benchmarks[bench]["unit"], "source": source, "assessment_type": atype,
                       "curve_month": curve, "quality_flag": "OK", "_rec": day, "_deal": "", "_kind": "base",
                       "_uid": f"price_feeds|{bench}|{curve}|{day.isoformat()}"}
                rows.append(row)
        return rows


_CAL_CACHE: dict = {}


def expected_anomalies_per_fortnight(spec, seed: int) -> dict:
    """Expected planted anomalies per 14 days on which deals are CREATED, from the settings (not the nominal numbers once held in
    the config). Counts of anomalies RECORDED in a window run higher than this in a short baseline, because the window also
    records deals created in the warm-up: compare per creation day, as test_expected_anomaly_rates_match_the_settings does."""
    dpd = calibrated_deals_per_day(spec, seed)
    deals = dpd * 14 * float(np.mean(spec.weekday("trades")))
    return {"related_party_off_market": deals * float(spec["deals"]["related_party_deal_share"]) *
            float(spec["deals"]["related_off_market_share"]),
            "net_zero_reallocation": min(spec.anomaly_rate("reallocation_per_fortnight"), deals)}


def calibrated_deals_per_day(spec, seed: int) -> float:
    """New deals per day so the steady-state structured rows per calendar day equal spec.daily_rows. Measured on 30 pilot
    deals built with the same code (so it follows any change to the lifecycle) and cached per (spec, seed)."""
    key = (spec.fingerprint, seed)
    if key in _CAL_CACHE:
        return _CAL_CACHE[key]
    start = dt.date(2026, 1, 5)
    market = Market(spec, seed, start)
    ctx = lc.Ctx(spec, seed, market, start)
    rows = [sum(len(r) for r in lc.build_deal(ctx, 900000 + i, start + dt.timedelta(days=i % 7)).tables.values())
            for i in range(30)]
    per_deal = float(np.mean(rows))
    price_per_day = 5 / 7 * len(market.benchmarks) * int(spec["lifecycle"]["price_benchmarks_per_day"])
    mean_mult = float(np.mean(spec.weekday("trades")))
    value = max(0.5, (spec.daily_rows - price_per_day) / (per_deal * mean_mult))
    _CAL_CACHE[key] = value
    return value

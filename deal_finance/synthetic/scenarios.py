"""Named scenarios with known answers. TERM-0001 plants a margin walk from about 14 to 6 USD/t: the dates, market
overrides and amounts all come from config/synth_spec.yaml, and the planted components are recorded in synthetic_truth."""
from __future__ import annotations

import datetime as dt

from deal_finance.assumptions.market_assumptions import assumptions


def term_cfg(spec) -> dict:
    return spec["scenarios"]["TERM-0001"]


def term_planted(spec) -> dict:
    return dict(term_cfg(spec)["planted_margin_impact_usd_mt"])


ONE = dt.timedelta(days=1)


def business_day(day: dt.date) -> dt.date:
    """The day itself if it is Monday to Friday, otherwise the following Monday."""
    while day.weekday() >= 5:
        day += ONE
    return day


def term_timeline(spec, baseline_start: dt.date) -> dict:
    """All dates of TERM-0001. Lots are drawn down on consecutive days (ships do not keep office hours, so bill of lading and
    terminal dates are not adjusted); the trade date and every invoice, payment and reallocation date roll forward to a
    business day, keeping their order (invoice, then payment, then the late demurrage invoice). `day_offsets` count from the
    trade date, so the whole scenario moves together. Every pricing window is the Phase 1 rule (days before and after the
    bill of lading)."""
    c = term_cfg(spec)
    rule = assumptions()["pricing_period_rule"]
    created = business_day(baseline_start + dt.timedelta(days=int(c["start_offset_days"])))
    bls = [created + dt.timedelta(days=int(c["bl_lag_days"]) + i * int(c["lot_spacing_days"])) for i in range(int(c["lots"]))]
    before, after = dt.timedelta(days=int(rule["days_before"])), dt.timedelta(days=int(rule["days_after"]))
    offs = c["day_offsets"]
    at = lambda key: created + dt.timedelta(days=int(offs[key]))  # noqa: E731
    invoice = business_day(at("freight_invoice"))
    payment = business_day(max(at("freight_payment"), invoice + ONE))
    demurrage = business_day(max(at("demurrage_invoice"), payment + ONE))
    realloc = business_day(max(at("reallocation"), demurrage))
    return {
        "created": created, "bl": bls,
        "first_window_start": bls[0] - before, "last_window_end": bls[-1] + after,
        "final_pricing": bls[-1] + after + ONE,
        "freight_invoice": invoice, "freight_payment": payment, "demurrage_invoice": demurrage, "reallocation": realloc,
    }


def term_fits(spec, baseline_start: dt.date, inside_baseline: bool = True) -> list:
    """Problems if TERM-0001 would not fit: it must start inside the warm-up and, with inside_baseline, finish inside the
    baseline. A short baseline (tests) lets the scenario run on past the baseline end; the real 14-day setting must fit."""
    tl = term_timeline(spec, baseline_start)
    last = baseline_start + dt.timedelta(days=spec.baseline_days - 1)
    problems = []
    if tl["created"] < baseline_start - dt.timedelta(days=spec.warmup_days):
        problems.append("TERM-0001 starts before the warm-up")
    for key in ("freight_invoice", "freight_payment", "demurrage_invoice", "reallocation"):
        if inside_baseline and tl[key] > last:
            problems.append(f"{key} {tl[key]} is after the baseline end {last}")
        if tl[key].weekday() >= 5:
            problems.append(f"{key} {tl[key]} is not a business day")
    return problems


def term_totals(spec) -> dict:
    """Planted USD amounts: per-tonne impact x total tonnes, and the derived freight and demurrage figures."""
    c = term_cfg(spec)
    q_total = int(c["lots"]) * int(c["lot_quantity_mt"])
    planted = term_planted(spec)
    usd = {k: v * q_total for k, v in planted.items()}
    freight_extra_per_t = -planted["freight_provisional_to_actual"]
    return {
        "q_total": q_total, "usd": usd,
        "freight_final_usd_mt": float(c["freight_estimate_usd_mt"]) + freight_extra_per_t,
        "demurrage_total_usd": -usd["late_demurrage"],
        "price_increase_usd_mt": -planted["price_pricing_period"],
        "entry_netback_usd_mt": float(c["entry_netback_usd_mt"]),
        "final_netback_usd_mt": float(c["entry_netback_usd_mt"]) + sum(planted.values()),
    }


def validate_term(spec) -> list:
    """Problems with the TERM-0001 configuration (empty list = consistent)."""
    problems = []
    t = term_totals(spec)
    c = term_cfg(spec)
    if abs(t["final_netback_usd_mt"] - float(c.get("final_netback_usd_mt", t["final_netback_usd_mt"]))) > 1e-9:
        problems.append("final_netback_usd_mt does not equal entry plus planted components")
    over_hours_total = t["demurrage_total_usd"] / float(c["demurrage_usd_per_day"]) * 24
    if abs(over_hours_total / int(c["lots"]) - round(over_hours_total / int(c["lots"]), 2)) > 1e-9:
        problems.append("demurrage hours per lot are not a round number")
    other = (float(c["storage"]["days"]) * float(c["storage"]["usd_per_day"]) + float(c["inspection_usd"]) +
             float(c["agency_usd"])) / t["q_total"]
    if abs(other * 100 - round(other * 100)) > 1e-9:
        problems.append("storage + inspection + agency per tonne has more than two decimals")
    return problems

"""Named scenarios with known answers. TERM-0001 plants a margin walk from about 14 to 6 USD/t: the dates, market
overrides and amounts all come from config/synth_spec.yaml, and the planted components are recorded in synthetic_truth."""
from __future__ import annotations

import datetime as dt

from deal_finance.assumptions.market_assumptions import assumptions


def term_cfg(spec) -> dict:
    return spec["scenarios"]["TERM-0001"]


def term_planted(spec) -> dict:
    return dict(term_cfg(spec)["planted_margin_impact_usd_mt"])


def term_timeline(spec, baseline_start: dt.date) -> dict:
    """All dates of TERM-0001. Lots are drawn down on consecutive days; every pricing window is the Phase 1 rule
    (days before and after the bill of lading)."""
    c = term_cfg(spec)
    rule = assumptions()["pricing_period_rule"]
    created = baseline_start + dt.timedelta(days=int(c["start_offset_days"]))
    bls = [created + dt.timedelta(days=int(c["bl_lag_days"]) + i * int(c["lot_spacing_days"])) for i in range(int(c["lots"]))]
    before, after = dt.timedelta(days=int(rule["days_before"])), dt.timedelta(days=int(rule["days_after"]))
    offs = c["day_offsets"]
    at = lambda key: baseline_start + dt.timedelta(days=int(offs[key]))  # noqa: E731
    return {
        "created": created, "bl": bls,
        "first_window_start": bls[0] - before, "last_window_end": bls[-1] + after,
        "final_pricing": bls[-1] + after + dt.timedelta(days=1),
        "freight_invoice": at("freight_invoice"), "freight_payment": at("freight_payment"),
        "demurrage_invoice": at("demurrage_invoice"), "reallocation": at("reallocation"),
    }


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

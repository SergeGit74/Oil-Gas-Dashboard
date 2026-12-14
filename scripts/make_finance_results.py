# ruff: noqa: E501
"""Writes finance_views/measured_results.json: the ONE source of measured numbers the dashboard shows (Data Quality, Forecast, Anomaly Review, Margin Walk, Method).
The numbers are transcribed from the evaluation results documented in docs/ANOMALY_DETECTION.md, docs/MODEL_SELECTION.md and docs/FINANCE_MODEL.md (the world result files themselves
are scratch and not in the repository); every entry names the document and the exact text that must appear in it, and tests/test_finance_results.py checks that text, so the file cannot drift
from the docs. SYNTHETIC worlds; every figure is an upper bound. Usage: python scripts/make_finance_results.py"""
import json
from pathlib import Path

ANOM, MODEL, FM = "docs/ANOMALY_DETECTION.md", "docs/MODEL_SELECTION.md", "docs/FINANCE_MODEL.md"


def row(label, found, of, line, verdict, doc, needle, note=""):
    return {"label": label, "found": found, "of": of, "line": line, "verdict": verdict, "doc": doc, "needle": needle, "note": note}


RESULTS = {
    "about": "Measured on SYNTHETIC worlds where the truth is known (fresh seeds, scored once, rules frozen before scoring). A real ledger will be worse. Every ratio is shown with its counts.",
    "anomaly_realistic": [
        row("R1 x1000 slips (recall)", 53, 64, "needs 0.80", "met", ANOM, "found 53 of 64 = 0.83", "53 flags, 0 false"),
        row("R2 amount vs quantity x rate", 129, 129, "needs 0.90", "met", ANOM, "found 129 of 129"),
        row("R3 rate vs contract", 299, 299, "needs 0.90", "met", ANOM, "found 299 of 299"),
        row("R4 wrong deal", 30, 72, "needs 0.25", "met", ANOM, "found 30 of 72 = 0.42", "precision against the planted lines only 0.11; 181 of 284 flags explained (0.64, needs 0.60) because the cleaned data still carry damaged deal ids"),
        row("R5 wrong period", 36, 83, "needs 0.35", "met", ANOM, "found 36 of 83 = 0.43", "precision 36 of 43 = 0.84"),
        row("R6 duplicates", 22, 29, "needs 0.80", "NOT MET", ANOM, "found 22 of 29 = 0.76", "the clean world finds 28 of 29; precision 32 of 32"),
        row("R7 reallocation", 64, 71, "needs 0.80", "met", ANOM, "found 64 of 71 = 0.90", "precision 128 of 198 = 0.65"),
        row("R8 related party", 64, 69, "needs 0.70", "met", ANOM, "found 64 of 69 = 0.93", "precision 109 of 145 = 0.75"),
    ],
    "anomaly_impact": {"with_r8": "459m of 505m = 0.91", "without_r8": "60.3m of 80.3m = 0.75", "line": "needs 0.70", "doc": ANOM, "needle": "459m of 505m = 0.91", "needle2": "60.3m of 80.3m = 0.75"},
    "anomaly_stress": [
        row("R1 x1000 slips", 426, 560, "reported, not a rule", "below the realistic line", ANOM, "R1 426 of 560 = 0.76"),
        row("R2", 7460, 7514, "reported", "", ANOM, "R2 7,460 of 7,514"),
        row("R3", 4593, 4615, "reported", "", ANOM, "R3 4,593 of 4,615"),
        row("R4", 22, 67, "reported", "", ANOM, "R4 22 of 67"),
        row("R5", 24, 85, "reported", "below the 0.35 line", ANOM, "R5 24 of 85"),
        row("R6", 27, 28, "reported", "", ANOM, "R6 27 of 28"),
        row("R7", 47, 69, "reported", "below the 0.80 line", ANOM, "R7 47 of 69 = 0.68"),
        row("R8", 68, 71, "reported", "", ANOM, "R8 68 of 71"),
    ],
    "forecast": {
        "weekday_pattern": {"text": "7 of 7 weekdays within 0.10 of the clean world on all 9 realistic series-worlds", "doc": MODEL, "needle": "7 of 7 weekdays within 0.10 of the clean world on all 9 realistic"},
        "value_claim": [
            {"class": "counts", "improvement_pct": 4.9, "needs_pct": 5, "verdict": "NO CLAIM", "doc": MODEL, "needle": "4.9%, NO CLAIM"},
            {"class": "amounts", "improvement_pct": 22.4, "needs_pct": 5, "verdict": "holds, but mostly a robust baseline beating a seasonal model on damaged data", "doc": MODEL, "needle": "realistic 22.4% (claim holds"},
            {"class": "bank", "improvement_pct": 36.6, "needs_pct": 5, "verdict": "holds, same caveat", "doc": MODEL, "needle": "realistic 36.6% (claim holds"},
        ],
        "selected_models_realistic": {"median28": 9, "seasonal_naive": 8, "mean28": 7, "holt_winters": 4, "cash_timing": 2, "ridge": 0, "series_worlds": 30, "doc": MODEL, "needle": "median28 9, seasonal naive 8, mean28 7, Holt-Winters 4, cash timing 2"},
        "damage_bound": {"text": "best 7-day-sum WAPE cleaned vs clean world, realistic worlds 51/52/53: invoice amount 28 vs 22, 10 vs 10, 43 vs 18; bank receipts 89 vs 19, 83 vs 11, 80 vs 16", "doc": MODEL, "needle": "invoice amount 28 vs 22, 10 vs 10, 43 vs 18; bank receipts 89 vs 19, 83 vs 11, 80 vs 16"},
        "cash_timing": {"text": "best model of the series in 2 of the 6 realistic paid series-worlds (never the paid count); 105% against 19% for seasonal naive on the paid amount of world 53", "doc": MODEL, "needle": "best model of the series in 2 of the 6 realistic paid series-worlds"},
    },
    "data_quality": {
        "deal_level_within_tolerance": [
            {"profile": "realistic", "state": "raw", "deals": 780, "of": 1694, "doc": FM, "needle": "780, 1071, 1196 of 1694"},
            {"profile": "realistic", "state": "cleaned (v2q)", "deals": 1071, "of": 1694, "doc": FM, "needle": "780, 1071, 1196 of 1694"},
            {"profile": "realistic", "state": "cleaned + re-link (v3)", "deals": 1196, "of": 1694, "doc": FM, "needle": "780, 1071, 1196 of 1694"},
            {"profile": "stress", "state": "raw", "deals": 472, "of": 1785, "doc": FM, "needle": "472, 771, 911 of 1785"},
            {"profile": "stress", "state": "cleaned (v2q)", "deals": 771, "of": 1785, "doc": FM, "needle": "472, 771, 911 of 1785"},
            {"profile": "stress", "state": "cleaned + re-link (v3)", "deals": 911, "of": 1785, "doc": FM, "needle": "472, 771, 911 of 1785"},
        ],
        "relink": {"right": 301, "changes": 305, "orphans_right": 380, "orphans": 473, "doc": FM, "needle": "305 changes, 301 right"},
        "text": "Share of deals whose margin is within 0.25 USD/t of the clean world, last built day, pooled over 16 synthetic worlds. Mean margin errors stay large (tens to hundreds of USD/t) because a few wrong deals dominate.",
    },
    "portfolio": {
        "median_error_text": "the median absolute margin error is 0.0 USD/t in the cleaned states, while the mean error stays large (tens to hundreds of USD/t) because a few wrong deals dominate",
        "doc": FM,
        "needle": "the median is 0.0 in the cleaned states",
    },
    "recon_gl_note": {
        "text": "The largest item, unbooked purchase cost, exists by design (the ERP carries no purchase cost; DOMAIN_ASSUMPTIONS A9). It is also about -20.0bn in the clean world: -19.8bn cleaned and -20.0bn clean on the diagnosed world, so it is not damage.",
        "doc": FM,
        "needle": "-19.8bn in the cleaned state and -20.0bn in the clean world",
    },
    "fresh_41_43": {
        "text": "On the fresh seeds 41-43 (realistic) the cleaned plus re-link share within 0.25 USD/t was 0.70 in each of the three worlds on the last built day (0.68 to 0.74 at the baseline end).",
        "doc": FM,
        "needle": "0.70 in each of the three worlds on the last built day (0.68 to 0.74, median 0.71, at the baseline end)",
    },
    "portfolio_totals": {
        "text": "Totals move with a few damaged deals. In the Phase 3E evaluation the total P&L of a cleaned realistic world was off from the clean total by +90 to +1,104 USD million (clean totals 402 and 454 USD million). Read the median margin per tonne and the distribution, not the total.",
        "doc": FM,
        "needle": "Realistic fresh (clean 402): raw +1,104, v2q +398, v3 +90",
        "needle2": "realistic dev (clean 454)",
    },
    "walk_failure_example": {
        "title": "When the walk fails (an example from another synthetic world; not this run)",
        "text": "In one synthetic world (a 30-day-baseline replay world, seed 81) the clean world gives the scenario deal 14.00 to 6.00 USD/t. The cleaned state gave -137.35 to -147.41, because one extra purchase lot was kept (150,000 t bought against 120,000 t sold, a quantity conflict); price came out -2.25 instead of -3.00 and freight -4.30 instead of -1.50. The bridge still added up; the steps were wrong. This is why 'the bridge adds up' is not 'the walk closes'.",
        "rows": [
            {"item": "Entry netback (USD/t)", "clean_world": "14.00", "cleaned_state": "-137.35"},
            {"item": "Final netback (USD/t)", "clean_world": "6.00", "cleaned_state": "-147.41"},
            {"item": "Price step (USD/t)", "clean_world": "-3.00", "cleaned_state": "-2.25"},
            {"item": "Freight step (USD/t)", "clean_world": "-1.50", "cleaned_state": "-4.30"},
            {"item": "Purchase quantity (t)", "clean_world": "120,000", "cleaned_state": "150,000"},
            {"item": "Sale quantity (t)", "clean_world": "120,000", "cleaned_state": "120,000"},
            {"item": "Quantity conflict", "clean_world": "no", "cleaned_state": "yes"},
        ],
        "doc": FM,
        "needle": "entry 14.00 to final 6.00, price -3.00, freight -1.50",
        "needle2": "entry -137.35 to final -147.41, price -2.25, freight -4.30",
        "needle3": "150,000 t purchase against 120,000 t sale",
    },
    "walks_closing": {
        "text": "Walks that close on cleaned data across worlds (the bridge residual within 0.25 USD/t and every component right), 32 walks = 16 worlds x 2 as-of days. The bridge is exact on the clean world: the failures are data damage, not the bridge.",
        "rows": [
            {"state": "clean world (control)", "closing": 32, "of": 32},
            {"state": "raw data", "closing": 8, "of": 32},
            {"state": "cleaned (v2q)", "closing": 3, "of": 32},
            {"state": "cleaned + re-link (v3, the default)", "closing": 3, "of": 32},
        ],
        "doc": FM,
        "needle": "32 walks, clean 32, raw 8, v2q 3, v3 3",
    },
}

if __name__ == "__main__":
    out = Path(__file__).resolve().parents[1] / "finance_views" / "measured_results.json"
    out.write_text(json.dumps(RESULTS, indent=1), encoding="utf-8")
    print("wrote", out)

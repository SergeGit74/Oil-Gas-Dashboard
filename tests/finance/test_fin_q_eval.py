"""The scoring code, tested on tiny hand-built truths: a perfect repairer, a useless one and one that damages clean cells."""
import datetime as dt
import json

import pandas as pd
import pytest

from deal_finance.evaluation.quality_eval import evaluate_standardise_and_rules
from deal_finance.synthetic.truth import TruthWriter

DAY = dt.date(2026, 9, 10)
FILE = "04_bank_statements.csv"


class FakeLedger:
    def __init__(self, rows):
        self.rows = rows


def mess(uid, column, original, corrupted, operator, detail=""):
    return {"table": "bank_statements", "row_uid": uid, "column": column, "original": original, "corrupted": corrupted,
            "operator": operator, "detail": detail}


@pytest.fixture
def truth(tmp_path):
    """Three bank rows: row 1 has a date written in another format, row 2 a wrong account, row 3 is clean; row 4 is an exact copy of
    row 1 (made after the damage, so it inherits it)."""
    w = TruthWriter(tmp_path / "_truth")
    rows = [mess("u1", "value_date", "2026-09-01", "01/09/2026", "date_format"),
            mess("u2", "account", "EUR-OPER", "USD-OPER", "account_currency_mismatch"),
            {"table": "bank_statements", "row_uid": "u1#dupe1", "column": "*", "original": "", "corrupted": "inserted_row",
             "operator": "exact_duplicate", "detail": "exact copy of u1"}]
    clean = {"bank_statements": [{"_uid": u, "value_date": "2026-09-01", "account": "EUR-OPER"} for u in ("u1", "u2", "u3")]}
    row_numbers = {("bank_statements", u): n for n, u in enumerate(("u1", "u2", "u3", "u1#dupe1"), start=1)}
    locations = {u: {"file": FILE, "row": n} for (_, u), n in row_numbers.items()}
    w.write_drop(DAY, rows, [], [], clean, [], row_numbers, locations)
    return tmp_path


def sid(n):
    return f"{DAY.isoformat()}/{FILE}:{n}"


def frame(values: dict):
    """std frame keyed by source_id; values: {row number: (value_date, account)}."""
    recs = [{"source_id": sid(n), "row_key": f"k{n}", "value_date": d, "account": a} for n, (d, a) in values.items()]
    return pd.DataFrame(recs)


def entry(n, field, rule, action, before, after, evidence=None):
    return {"table": "bank_statements", "source_id": sid(n), "row_key": f"k{n}", "field": field, "rule": rule, "action": action,
            "before": before, "after": after, "evidence": json.dumps(evidence or {})}


def run_of(std_values, ledger_rows):
    return {"std": {"bank_statements": frame(std_values)}, "ledger": FakeLedger(ledger_rows)}


GOOD = {1: (dt.date(2026, 9, 1), "EUR-OPER"), 2: (dt.date(2026, 9, 1), "EUR-OPER"), 3: (dt.date(2026, 9, 1), "EUR-OPER"),
        4: (dt.date(2026, 9, 1), "EUR-OPER")}


def test_a_perfect_repairer_scores_one_on_recall_accuracy_and_precision_and_inherited_copy_damage_counts(truth):
    ledger = [entry(1, "value_date", "std.date", "standardise", "01/09/2026", "2026-09-01"),
              entry(4, "value_date", "std.date", "standardise", "01/09/2026", "2026-09-01"),        # the copy carries the same damage
              entry(2, "account", "rule.account_ccy", "repair", "USD-OPER", "EUR-OPER"),
              entry(4, "*", "dedupe.exact", "flag", "", "")]
    ev = evaluate_standardise_and_rules(run_of(GOOD, ledger), truth)
    d = ev["date_format"]
    assert (d["damaged"], d["detected"], d["repaired_exact"], d["recall"], d["repair_accuracy"], d["precision"]) == (2, 2, 2, 1.0, 1.0, 1.0)
    a = ev["account_currency_mismatch"]
    assert (a["damaged"], a["recall"], a["repair_accuracy"], a["precision"]) == (1, 1.0, 1.0, 1.0)
    assert ev["duplicates"] == {"inserted": 1, "flagged": 1, "found": 1, "recall": 1.0, "precision": 1.0}
    assert ev["false_repairs"]["on_undamaged_cells"] == 0


def test_a_repairer_that_does_nothing_scores_zero_recall_and_zero_accuracy(truth):
    bad = {k: (dt.date(2026, 1, 1), "USD-OPER") for k in GOOD}
    ev = evaluate_standardise_and_rules(run_of(bad, []), truth)
    assert ev["date_format"]["recall"] == 0.0 and ev["date_format"]["repair_accuracy"] == 0.0 and ev["date_format"]["precision"] is None
    assert ev["account_currency_mismatch"]["recall"] == 0.0 and ev["duplicates"]["recall"] == 0.0


def test_a_detection_with_the_wrong_value_counts_as_found_but_not_repaired(truth):
    values = dict(GOOD)
    values[1] = (dt.date(2026, 9, 2), "EUR-OPER")                       # the date was recognised but parsed to the wrong day
    ledger = [entry(1, "value_date", "std.date", "standardise", "01/09/2026", "2026-09-02")]
    d = evaluate_standardise_and_rules(run_of(values, ledger), truth)["date_format"]
    assert d["detected"] == 1 and d["repaired_exact"] == 1                    # row 1 is wrong; its copy, row 4, still reads right
    assert d["recall"] == 0.5 and d["repair_accuracy"] == 0.5


def test_a_change_to_a_clean_cell_is_a_false_repair_and_a_wrong_family_row_lowers_precision(truth):
    ledger = [entry(3, "account", "rule.account_ccy", "repair", "EUR-OPER", "USD-OPER"),            # row 3 was never damaged
              entry(2, "account", "rule.account_ccy", "repair", "USD-OPER", "EUR-OPER")]
    ev = evaluate_standardise_and_rules(run_of(GOOD, ledger), truth)
    assert ev["false_repairs"]["on_undamaged_cells"] == 1 and ev["false_repairs"]["by_rule"] == {"rule.account_ccy": 1}
    assert ev["account_currency_mismatch"]["precision"] == 0.5 and ev["account_currency_mismatch"]["recall"] == 1.0


def test_flagged_proposals_are_scored_against_the_original(truth):
    ledger = [entry(2, "account", "rule.account_ccy", "flag", "USD-OPER", "USD-OPER", {"proposed": "EUR-OPER"})]
    a = evaluate_standardise_and_rules(run_of({**GOOD, 2: (dt.date(2026, 9, 1), "USD-OPER")}, ledger), truth)["account_currency_mismatch"]
    assert (a["proposals"], a["proposals_correct"], a["detected"], a["repair_accuracy"]) == (1, 1, 1, 0.0)


# ---- reporting across seeds ----------------------------------------------------------------------------------------------------

def test_metrics_are_reported_as_a_range_across_seeds_with_the_per_seed_values():
    from deal_finance.evaluation.quality_report import summarise_seeds
    seeds = {1: {"scale_1000": {"damaged": 30, "recall": 0.94, "precision": 1.0, "repair_accuracy": 0.25},
                 "false_repairs": {"on_undamaged_cells": 0}},
             2: {"scale_1000": {"damaged": 24, "recall": 0.75, "precision": 1.0, "repair_accuracy": 0.33},
                 "false_repairs": {"on_undamaged_cells": 0}},
             3: {"scale_1000": {"damaged": 27, "recall": 0.81, "precision": 0.96, "repair_accuracy": None},
                 "false_repairs": {"on_undamaged_cells": 2}}}
    out = summarise_seeds(seeds)["scale_1000"]
    assert (out["recall"]["min"], out["recall"]["max"]) == (0.75, 0.94) and out["recall"]["values"] == {"1": 0.94, "2": 0.75, "3": 0.81}
    assert (out["precision"]["min"], out["precision"]["max"]) == (0.96, 1.0)
    assert out["repair_accuracy"]["values"] == {"1": 0.25, "2": 0.33}             # a seed where the metric does not apply is skipped
    fr = summarise_seeds(seeds)["false_repairs_on_undamaged_cells"]
    assert (fr["min"], fr["max"]) == (0, 2)


def test_the_report_writes_quality_summary_json_with_ranges(tmp_path):
    from deal_finance.evaluation.quality_report import evaluate_seeds
    from synth_helpers import small_spec
    over = {"daily_rows": 120, "baseline": {"days": 8, "warmup_days": 24}}
    report = evaluate_seeds([5, 6], out_path=tmp_path / "quality_summary.json", work_dir=tmp_path / "w", overrides=over)
    saved = json.loads((tmp_path / "quality_summary.json").read_text(encoding="utf-8"))
    ev = saved["evaluation"]
    assert ev["seeds"] == [5, 6] and "single_evidence_max_spread" in ev["note"] and saved["run"]["raw_unchanged"] is True
    s = ev["operators"]["scale_1000"]["recall"]
    assert s["min"] <= s["max"] and set(s["values"]) == {"5", "6"} and report["evaluation"]["operators"].keys() == ev["operators"].keys()
    assert small_spec is not None


def test_the_two_frozen_thresholds_have_not_been_tuned():
    """Frozen at the commit that introduced them (docs/VERIFICATION_LOG.md): changing either needs a new, dated entry there."""
    from deal_finance.settings import load_yaml
    scale = load_yaml("quality.yaml")["scale"]
    assert (scale["single_evidence_max_spread"], scale["low_max_spread"]) == (1000, 50)


def test_the_checkpoint_2_thresholds_are_frozen():
    """Fixed before the first scoring run (docs/VERIFICATION_LOG.md). Changing one needs a new dated entry and its own commit."""
    from deal_finance.settings import load_yaml
    cfg = load_yaml("quality.yaml")
    # repair_edit_distance_max was ADDED after the first scoring run (VERIFICATION_LOG row 19); it is a new key, not a retuned number.
    assert cfg["ids"].pop("repair_edit_distance_max") == 2
    assert cfg["ids"] == {"auto_accept_probability": 0.90, "review_floor": 0.50, "assumed_corruption_rate": 0.05,
                          "corruption_to_specific_id": 0.02, "key_collision_prior": 0.02, "support_odds_per_row": 1.4,
                          "support_cap_rows": 8, "support_edit_distance_max": 2, "sequence_odds": 10.0, "established_min_rows": 3,
                          "deal_edit_distance_max": 2}
    assert cfg["deals"] == {"min_fields_agree": 3, "margin_fields": 1, "suspicious_max_agree": 1, "window_days": 90}
    assert cfg["names"] == {"accept_score": 92, "accept_margin": 8, "review_floor": 75}


def test_the_checkpoint_3c_linkage_numbers_are_frozen():
    """Fixed before any linkage scoring (docs/VERIFICATION_LOG.md, row 22). Changing one needs a new dated entry and its own commit."""
    from deal_finance.settings import load_yaml
    lk = load_yaml("quality.yaml")["linkage"]
    assert lk["link_records_not_rows"] is True
    assert (lk["auto_link_probability"], lk["review_floor"], lk["runner_up_margin"]) == (0.95, 0.50, 0.20)
    assert (lk["em_max_iterations"], lk["em_sanity_max_implied_links_ratio"]) == (300, 1.5)
    assert lk["fallback_priors"] == {"amount": 0.95, "name": 0.97, "date": 0.98, "deal_agree": 0.90, "deal_missing": 0.07,
                                     "deal_conflict": 0.03}
    assert lk["lag_band_percentiles"] == [0.5, 99.5]
    assert (lk["subset_sum_cap"], lk["subset_solutions_counted"]) == (20, 2)
    assert lk["candidates"] == {"open_only": True, "amount_not_above_payment": True}
    fx = lk["fx"]
    assert (fx["reference"], fx["bias"], fx["tolerance_floor"], fx["tolerance_spread_multiple"]) == ("market_assumptions", "median", 0.001, 3)
    assert fx["spread"] == "1.4826 x MAD"


def test_the_checkpoint_3d_veto_and_deal_id_policy_is_frozen():
    """Fixed before the veto was built or scored (docs/VERIFICATION_LOG.md, rows 26 to 28). A change needs a new dated entry and its own commit."""
    from deal_finance.settings import load_yaml
    v = load_yaml("quality.yaml")["linkage"]["veto"]
    assert v["policy"] == "positive_evidence_only" and v["ablations"] == ["positive", "strict"]
    assert v["default"] == "off"                         # log row 31: the veto is an ablation, not the default
    assert v["counterpart_count"] == "deal_aware"
    assert v["veto_if"].startswith("counterparts >= potential_records") and v["confirm_if"] == "counterparts == 1 and potential_records >= 2"
    assert v["otherwise"] == "no evidence"
    assert "erp_accounting" in v["outside_reach"][0] and "invoice_settlement" in v["reach"]
    d = load_yaml("quality.yaml")["linkage"]["deal_ids_from_links"]
    assert d["only_blank_or_not_established"] is True and d["hops"] == 1 and d["established_conflict"] == "flag_never_change"
    assert d["unanimous_established_source_required"] is True and d["fx_rows"] == "listed_as_unresolved"


"""Checkpoint 1 end to end (load, standardise, rules, ledger, evaluation) on a built world."""
import ast
import datetime as dt
from pathlib import Path

import pandas as pd
import pytest
from synth_helpers import END, SEED, small_spec

from deal_finance.evaluation.quality_eval import evaluate_standardise_and_rules
from deal_finance.quality.ledger import CHANGING
from deal_finance.quality.load import raw_checksum
from deal_finance.quality.run import run_quality
from deal_finance.quality.standardise import cell_text
from deal_finance.settings import PROJECT_ROOT
from deal_finance.synthetic.runner import Engine


@pytest.fixture(scope="module")
def run(built_no_scans, tmp_path_factory):
    eng, _ = built_no_scans
    before = raw_checksum(eng.root)
    out = tmp_path_factory.mktemp("qout")
    res = run_quality(eng.root, out, run_id="qtest")
    return eng, res, out, before


def norm(text):
    """A comparable form: numbers as floats, everything else trimmed text (the ledger's number text drops trailing zeros)."""
    try:
        return float(text)
    except (TypeError, ValueError):
        return str(text).strip()


def test_the_raw_layer_is_byte_identical_before_and_after_a_run(run):
    eng, res, _, before = run
    assert raw_checksum(eng.root) == before == res["summary"]["raw_checksum"] and res["summary"]["raw_unchanged"] is True


def test_every_row_is_loaded_with_lineage_and_row_counts_match_the_files(run):
    eng, res, _, _ = run
    from deal_finance.synthetic.runner import tables as t
    import csv
    for table, name in t.FILE_NAMES.items():
        n = 0
        for folder in list((eng.root / "history").iterdir()) + list((eng.root / "baseline").iterdir()) + (
                list((eng.root / "batches").iterdir()) if (eng.root / "batches").exists() else []):
            with open(folder / name, newline="", encoding="utf-8") as f:
                n += len(list(csv.reader(f))) - 1
        assert len(res["raw"][table]) == len(res["std"][table]) == n
    df = res["raw"]["bank_statements"]
    assert df["source_id"].is_unique and df["row_key"].is_unique and (df["recorded_at"] <= END).all()
    assert set(df["drop_kind"]) <= {"history", "baseline", "batch"} and df["is_synthetic"].all()


def test_outputs_are_written_as_parquet_and_readable_with_pandas_and_pyarrow(run):
    _, res, out, _ = run
    for name in ("std_bank_statements", "std_ctrm_etrm_trades", "dq_ledger", "review_queue"):
        assert (out / f"{name}.parquet").exists()
    ledger = pd.read_parquet(out / "dq_ledger.parquet")
    assert len(ledger) == len(res["ledger"].rows) > 100 and ledger["ledger_id"].is_unique
    assert set(ledger["action"]) <= {"standardise", "repair", "flag", "downgrade", "derive"}
    assert (out / "quality_summary.json").exists()


def test_replaying_the_changing_ledger_rows_over_the_raw_text_gives_the_standardised_values(run):
    _, res, _, _ = run
    raw = {t: df.set_index("source_id") for t, df in res["raw"].items()}
    std = {t: df.set_index("source_id") for t, df in res["std"].items()}
    current, first_seen = {}, set()
    for r in res["ledger"].rows:
        if r["action"] not in CHANGING:
            continue
        key = (r["table"], r["source_id"], r["field"])
        before = current.get(key, raw[r["table"]].at[r["source_id"], r["field"]])
        assert norm(r["before"]) == norm(before), (key, r["before"], before)
        current[key] = r["after"]
        first_seen.add(key)
    assert len(first_seen) > 100
    for (table, sid, field), text in current.items():
        assert norm(text) == norm(cell_text(std[table].at[sid, field])), (table, sid, field)


def test_every_cell_that_differs_from_its_raw_text_has_a_ledger_row(run):
    _, res, _, _ = run
    changed = {(r["table"], r["source_id"], r["field"]) for r in res["ledger"].rows if r["action"] in CHANGING}
    flagged = {(r["table"], r["source_id"], r["field"]) for r in res["ledger"].rows}
    checked = 0
    for table, df in res["std"].items():
        raw = res["raw"][table].set_index("source_id")
        for sid, rec in df.set_index("source_id").iterrows():
            for field in raw.columns[:len(raw.columns) - 9]:                    # the contract columns, not the lineage columns
                checked += 1
                std_text = cell_text(rec[field])
                if norm(std_text) != norm(raw.at[sid, field]) and (table, sid, field) not in changed:
                    assert (table, sid, field) in flagged, (table, sid, field, raw.at[sid, field], std_text)
    assert checked > 20000


def test_a_clean_world_passes_through_with_no_change_and_no_flag(tmp_path):
    """No false repair: the same engine with every defect off produces an empty ledger."""
    spec = small_spec(daily_rows=200, scan_share={"invoices": 0, "bank": 0}, baseline={"days": 8, "warmup_days": 24}).without_defects()
    eng = Engine(spec, seed=SEED + 2, synth_root=tmp_path / "s", registry_root=tmp_path / "r")
    eng.build_through(END)
    res = run_quality(eng.root, None, run_id="clean")
    changing = [r for r in res["ledger"].rows if r["action"] in CHANGING]
    assert changing == [] and res["summary"]["rows_not_used"] == {t: 0 for t in res["std"]}
    assert [r["rule"] for r in res["ledger"].rows] == []


def test_a_run_is_deterministic(run):
    eng, res, _, _ = run
    again = run_quality(eng.root, None, run_id="qtest")
    assert again["ledger"].rows == res["ledger"].rows and again["queue"].rows == res["queue"].rows
    assert again["summary"]["by_rule_action"] == res["summary"]["by_rule_action"]


def test_the_review_queue_holds_what_was_flagged_with_the_proposed_value(run):
    _, res, _, _ = run
    kinds = {r["kind"] for r in res["queue"].rows}
    assert {"scale", "sign", "negative_hours", "blank_time"} <= kinds
    scale = [r for r in res["queue"].rows if r["kind"] == "scale"]
    assert scale and all(r["status"] == "open" and r["proposed"] != "" and r["current"] != r["proposed"] for r in scale)


# ---- scoring against truth (evaluation code only): regression guards from the first measured run --------------------------------

@pytest.fixture(scope="module")
def scores(run):
    eng, res, _, _ = run
    return evaluate_standardise_and_rules(res, eng.root)


@pytest.mark.parametrize("op", ["date_format", "number_format", "malformed_id", "period_error", "inverted_pricing_window",
                                "invoice_unit_label", "price_unit_label", "unknown_benchmark", "float_noise"])
def test_formatting_and_label_errors_are_found_and_repaired_exactly(scores, op):
    s = scores[op]
    assert s["damaged"] >= 4 and s["recall"] >= 0.97 and s["repair_accuracy"] >= 0.97 and s["precision"] >= 0.97, (op, s)


def test_detect_only_classes_are_found(scores):
    for op in ("missing_quality_flag", "internal_snapshot_official", "blank_event_time", "negative_hours", "id_reuse", "sign_error"):
        assert scores[op]["recall"] >= 0.95, (op, scores[op])


def test_scale_slips_are_found_with_few_false_flags_and_correct_proposals(scores):
    s = scores["scale_1000"]
    assert s["damaged"] >= 20 and s["recall"] >= 0.80 and s["precision"] >= 0.95        # bank and FX groups are too wide to call
    assert s["proposals"] > 0 and s["proposals_correct"] == s["proposals"]


def test_duplicates_are_found_without_false_merges(scores):
    assert scores["duplicates"]["recall"] == 1.0 and scores["duplicates"]["precision"] == 1.0


def test_account_currency_mismatches_are_repaired(scores):
    s = scores["account_currency_mismatch"]
    assert s["damaged"] >= 3 and s["repair_accuracy"] >= 0.8


def test_no_change_was_made_to_a_cell_no_operator_damaged(scores):
    assert scores["false_repairs"]["on_undamaged_cells"] == 0 and scores["false_repairs"]["changing_rows"] > 300


def test_the_quality_package_depends_on_neither_the_generator_nor_the_truth():
    forbidden = ("deal_finance.synthetic", "deal_finance.evaluation")
    paths = [p for sub in ("quality", "linkage") for p in (PROJECT_ROOT / "deal_finance" / sub).glob("*.py")]
    assert any(p.parent.name == "linkage" for p in paths)
    for path in paths:
        for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            mods = [a.name for a in n.names] if isinstance(n, ast.Import) else [n.module] if isinstance(n, ast.ImportFrom) and n.module else []
            assert not [m for m in mods if m.startswith(forbidden)], (path.name, mods)


def test_the_cli_refuses_in_demo_mode(monkeypatch):
    import config
    from deal_finance.quality import __main__ as cli
    monkeypatch.setattr(config, "DEMO_MODE", True)
    with pytest.raises(SystemExit, match="disabled in DEMO_MODE"):
        cli.main([])
    assert isinstance(Path(cli.__file__), Path) and dt.date.today()

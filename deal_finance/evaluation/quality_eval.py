"""Score the data-quality stages against the synthetic truth. This module reads the truth stores; nothing that
cleans may import it.

For every mess operator it reports: how many cells were damaged (truth), how many the ledger detected (recall), how many
ended with
exactly the original value (repair accuracy), and how many ledger rows of the matching rule family hit a damaged cell (precision).
It also counts false repairs: ledger changes on cells that no operator damaged.
"""
from __future__ import annotations

import datetime as dt
import json
from collections import defaultdict
from pathlib import Path

import pandas as pd

from deal_finance.evaluation import truth_reader as tr
from deal_finance.quality.ledger import CHANGING, SCHEMA as LEDGER_SCHEMA
from deal_finance.quality.standardise import cell_text

# mess operator -> the rule names that address it
FAMILY = {
    "date_format": ["std.date"], "number_format": ["std.number"], "malformed_id": ["std.id"], "id_reuse": ["std.id_format"],
    "period_error": ["rule.period"], "float_noise": ["rule.precision"], "inverted_pricing_window": ["rule.window"],
    "scale_1000": ["rule.scale"], "sign_error": ["rule.sign"], "invoice_unit_label": ["rule.unit_invoice"],
    "price_unit_label": ["rule.unit_price"], "unknown_benchmark": ["rule.benchmark"],
    "missing_quality_flag": ["rule.quality_flag"],
    "internal_snapshot_official": ["rule.snapshot"], "account_currency_mismatch": ["rule.account_ccy"],
    "negative_hours": ["rule.negative_hours"], "blank_event_time": ["rule.blank_time"],
}
DETECT_ONLY = {"missing_quality_flag", "internal_snapshot_official", "blank_event_time", "negative_hours", "id_reuse"}


def _same(std_value, original: str) -> bool:
    if original == "":
        return cell_text(std_value) == ""
    try:
        o = float(original)
        return abs(float(std_value) - o) <= 1e-6 * max(1.0, abs(o))
    except (TypeError, ValueError):
        pass
    if isinstance(std_value, (dt.date, dt.datetime)):
        return cell_text(std_value) == original
    return cell_text(std_value) == original


def _same_text(proposed: str, original: str) -> bool:
    try:
        return abs(float(proposed) - float(original)) <= 1e-6 * max(1.0, abs(float(original)))
    except ValueError:
        return proposed == original


def _source_id(drop_date: str, location: dict) -> str | None:
    return f"{drop_date}/{location['file']}:{location['row']}" if location and "row" in location else None


def evaluate_standardise_and_rules(run: dict, synth_root) -> dict:
    truth = Path(synth_root) / "_truth"
    mess = tr.read_mess_truth(truth)
    locs = tr.read_locations(truth)
    std = {t: df.set_index("source_id") for t, df in run["std"].items()}
    ledger = pd.DataFrame(run["ledger"].rows, columns=[f.name for f in LEDGER_SCHEMA])      # an empty ledger is a valid input
    by_cell = defaultdict(list)
    for r in ledger.itertuples():
        by_cell[(r.table, r.source_id, r.field)].append(r)
    cells = mess[mess["column"] != "*"].copy()
    # a duplicate is copied AFTER the other damage, so the copy carries the original's damaged cells: they count as damaged too
    copies = mess[(mess["column"] == "*") & mess["detail"].str.contains("copy of ")]
    extra = []
    for c in copies.itertuples():
        orig_uid = c.detail.split("copy of ")[1].split(" ")[0]
        for r in cells[cells["row_uid"] == orig_uid].itertuples():
            extra.append({"drop_date": c.drop_date, "table": r.table, "row_uid": c.row_uid, "row_number": c.row_number,
                          "column": r.column, "original": r.original, "corrupted": r.corrupted, "operator": r.operator,
                          "detail": "inherited from the original row"})
    cells = pd.concat([cells, pd.DataFrame(extra)], ignore_index=True) if extra else cells
    cells["source_id"] = [_source_id(d, locs.get(u)) for d, u in zip(cells["drop_date"], cells["row_uid"])]
    truth_cells = {(r.table, r.source_id, r.column) for r in cells.itertuples() if r.source_id}

    out = {}
    for op, rules in FAMILY.items():
        sub = cells[(cells["operator"] == op) & cells["source_id"].notna()]
        if op == "float_noise":      # 24000.0 printed for 24000 has the same value: no damage once parsed
            sub = sub[[abs(float(a) - float(b)) > 0 for a, b in zip(sub["original"], sub["corrupted"])]]
        n = len(sub)
        detected = repaired = proposed_ok = proposed_n = 0
        for r in sub.itertuples():
            hits = [x for x in by_cell.get((r.table, r.source_id, r.column), []) if x.rule in rules]
            detected += bool(hits)
            for x in hits:                       # a flagged value that carries a proposed correction: is the proposal right?
                prop = json.loads(x.evidence).get("proposed", "") if x.action == "flag" else ""
                if prop != "":
                    proposed_n += 1
                    proposed_ok += _same_text(prop, r.original)
                    break
            if op not in DETECT_ONLY and r.source_id in std[r.table].index:
                v = std[r.table].at[r.source_id, r.column] if r.column in std[r.table].columns else None
                repaired += _same(v, r.original)
        family_rows = ledger[ledger["rule"].isin(rules)]
        fam_cells = {(x.table, x.source_id, x.field) for x in family_rows.itertuples() if x.field != "*"}
        tp = sum((t, s, f) in {(x.table, x.source_id, x.column) for x in sub.itertuples()} for t, s, f in fam_cells)
        out[op] = {"damaged": n, "detected": detected, "recall": round(detected / n, 4) if n else None,
                   "proposals": proposed_n, "proposals_correct": proposed_ok,
                   "repaired_exact": None if op in DETECT_ONLY else repaired,
                   "repair_accuracy": None if op in DETECT_ONLY or not n else round(repaired / n, 4),
                   "family_cells": len(fam_cells), "family_hits": tp,
                   "precision": round(tp / len(fam_cells), 4) if fam_cells else None}
    # duplicates: truth rows are inserted copies
    dups = mess[(mess["column"] == "*")]
    dup_ids = {_source_id(d, locs.get(u)) for d, u in zip(dups["drop_date"], dups["row_uid"])}
    flagged = {x.source_id for x in ledger.itertuples() if x.rule.startswith("dedupe.")}
    out["duplicates"] = {"inserted": len(dup_ids), "flagged": len(flagged), "found": len(dup_ids & flagged),
                         "recall": round(len(dup_ids & flagged) / len(dup_ids), 4) if dup_ids else None,
                         "precision": round(len(dup_ids & flagged) / len(flagged), 4) if flagged else None}
    # false repairs: a changing ledger row on a cell that no operator damaged
    changing = ledger[ledger["action"].isin(CHANGING)]
    false_rows = [x for x in changing.itertuples() if (x.table, x.source_id, x.field) not in truth_cells]
    total_cells = sum(len(df) * len(df.columns) for df in run["std"].values())
    out["false_repairs"] = {"changing_rows": len(changing), "on_undamaged_cells": len(false_rows),
                            "rate_per_cell": round(len(false_rows) / total_cells, 6),
                            "by_rule": dict(pd.Series([x.rule for x in false_rows]).value_counts()) if false_rows else {}}
    return out

"""Scoring the line-level repair (Phase 3B step 1) against the mess truth. Evaluation code: the only place that reads the truth
for this stage.

Two measures, BEFORE the stage (the state the pipeline reached without it, rebuilt by reverting the lines.* ledger rows) and
AFTER it:
 - trade deal ids: the cells the mess operators damaged (corrupted_id, missing_id on trades.deal_id): how many are right before
 and after, what the stage repaired
   right and wrong, what it flagged; FALSE repairs = a lines.deal change to a cell nobody damaged, or to a wrong value.
 - scale slips (operator scale_1000): found (repaired or flagged with a proposal), repaired exactly, repair accuracy, and false
 repairs on clean cells.
Every rate has its count."""

from __future__ import annotations

from collections import Counter, defaultdict

import pandas as pd

from deal_finance.evaluation.quality_eval import _same
from deal_finance.evaluation.quality_eval_ids import _damaged_cells

CHANGING = ("repair", "derive")


def _rate(k, n):
    return None if not n else round(k / n, 4)


def score_lines(run: dict, synth_root) -> dict:
    cells = _damaged_cells(synth_root)
    std = {t: df.set_index("source_id") for t, df in run["std"].items()}
    by_cell = defaultdict(list)
    for r in run["ledger"].rows:
        by_cell[(r["table"], r["source_id"], r["field"])].append(r)

    def final(table, sid, col):
        return std[table].at[sid, col] if sid in std[table].index else None

    def before(table, sid, col):
        rows = [r for r in by_cell.get((table, sid, col), []) if r["rule"].startswith("lines.") and r["action"] in CHANGING]
        if rows:
            return rows[0]["before"]
        return final(table, sid, col)

    out = {}
    # ---- deal ids on trades
    t = "ctrm_etrm_trades"
    d = cells[(cells["table"] == t) & (cells["column"] == "deal_id") & cells["operator"].isin(["corrupted_id", "missing_id"])]
    keys = {(r.source_id) for r in d.itertuples()}
    c = Counter()
    for r in d.itertuples():
        orig = r.original
        b, a = before(t, r.source_id, "deal_id"), final(t, r.source_id, "deal_id")
        c["damaged"] += 1
        c["right_before"] += int(_same(b, orig))
        c["right_after"] += int(_same(a, orig))
        rows = [x for x in by_cell.get((t, r.source_id, "deal_id"), []) if x["rule"] == "lines.deal"]
        for x in rows:
            if x["action"] in CHANGING:
                c["stage_repaired_right" if _same(x["after"], orig) else "stage_repaired_wrong"] += 1
            elif x["action"] == "flag":
                q = [
                    y
                    for y in run["queue"].rows
                    if y["table"] == t and y["source_id"] == r.source_id and y["field"] == "deal_id" and y["kind"] == "line"
                ]
                c["stage_flagged"] += 1
                c["stage_flagged_proposal_right"] += int(any(_same(y["proposed"], orig) for y in q))
    false_changes = [
        x for x in run["ledger"].rows if x["rule"] == "lines.deal" and x["action"] in CHANGING and x["source_id"] not in keys
    ]
    c["false_repairs_on_undamaged_cells"] = len(false_changes)
    c["stage_changes_total"] = sum(1 for x in run["ledger"].rows if x["rule"] == "lines.deal" and x["action"] in CHANGING)
    out["trade_deal_id"] = {
        **c,
        "right_before_rate": _rate(c["right_before"], c["damaged"]),
        "right_after_rate": _rate(c["right_after"], c["damaged"]),
        "repair_accuracy": _rate(c["stage_repaired_right"], c["stage_repaired_right"] + c["stage_repaired_wrong"]),
    }
    # ---- scale slips
    s = cells[cells["operator"] == "scale_1000"]
    slip_keys = {(r.table, r.source_id, r.column) for r in s.itertuples()}
    groups = {"trades_quantity": ("ctrm_etrm_trades", "quantity_mt"), "trades_price": ("ctrm_etrm_trades", "price_usd_mt")}
    for name in ("trades_quantity", "trades_price", "all_tables"):
        sub = s if name == "all_tables" else s[(s["table"] == groups[name][0]) & (s["column"] == groups[name][1])]
        k = Counter()
        for r in sub.itertuples():
            rows = by_cell.get((r.table, r.source_id, r.column), [])
            lines_rows = [x for x in rows if x["rule"] == "lines.scale"]
            fin = final(r.table, r.source_id, r.column)
            bef = before(r.table, r.source_id, r.column)
            k["slips"] += 1
            exact_after, exact_before = bool(_same(fin, r.original)), bool(_same(bef, r.original))
            k["repaired_exact_before"] += int(exact_before)
            k["repaired_exact_after"] += int(exact_after)
            k["flagged_not_repaired_before"] += int(
                (not exact_before) and any(x["action"] == "flag" and not x["rule"].startswith("lines.") for x in rows)
            )
            new_flag = any(x["action"] == "flag" and x["rule"].startswith("lines.") for x in rows)
            k["found_after"] += int(exact_after or any(x["action"] == "flag" for x in rows))
            k["found_before"] += int(
                exact_before or any(x["action"] == "flag" and not x["rule"].startswith("lines.") for x in rows)
            )
            k["stage_repaired_right"] += int(any(x["action"] in CHANGING and _same(x["after"], r.original) for x in lines_rows))
            k["stage_repaired_wrong"] += int(
                any(x["action"] in CHANGING and not _same(x["after"], r.original) for x in lines_rows)
            )
            k["stage_flagged_only"] += int(new_flag and not exact_after)
        out[f"scale_{name}"] = {
            **k,
            "recall_found_before": _rate(k["found_before"], k["slips"]),
            "recall_found_after": _rate(k["found_after"], k["slips"]),
            "recall_repaired_before": _rate(k["repaired_exact_before"], k["slips"]),
            "recall_repaired_after": _rate(k["repaired_exact_after"], k["slips"]),
            "repair_accuracy": _rate(k["stage_repaired_right"], k["stage_repaired_right"] + k["stage_repaired_wrong"]),
        }
    fs = [
        x
        for x in run["ledger"].rows
        if x["rule"] == "lines.scale" and x["action"] in CHANGING and (x["table"], x["source_id"], x["field"]) not in slip_keys
    ]
    out["scale_false_repairs_on_clean_cells"] = len(fs)
    out["scale_stage_changes_total"] = sum(
        1 for x in run["ledger"].rows if x["rule"] == "lines.scale" and x["action"] in CHANGING
    )
    return out


__all__ = ["score_lines", "pd"]

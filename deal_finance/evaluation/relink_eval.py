"""Scoring the line re-linking (Phase 3E) against the clean world. Evaluation code: the clean trade lines (the standardised
trades with every damaged cell restored, phase3d_report) are the truth of line identity. Nothing that cleans may import it.

Per world: the rows the stage re-linked and whether each joined a row of its own true line (RIGHT) or only rows of other
lines (FALSE MERGE); the orphans (usable rows whose key differs from their clean key) that have a true line in the data
(another usable row of that clean line) and how many of them end in a group with a mate and no row of another line; the
clean lines split over several keys, and the keys that hold several clean lines, before and after."""

from __future__ import annotations

import pandas as pd

CHANGING = ("repair", "derive")


def line_structure(trades: pd.DataFrame, clean: pd.DataFrame) -> dict:
    c = clean.drop_duplicates("source_id").set_index("source_id")["trade_line_key"]
    t = trades[trades["dq_use"] & trades["source_id"].isin(c.index)].copy()
    t["clean_key"] = t["source_id"].map(c)
    split = t.groupby("clean_key")["trade_line_key"].nunique()
    merged = t.groupby("trade_line_key")["clean_key"].nunique()
    return {
        "rows": int(len(t)),
        "clean_lines": int(t["clean_key"].nunique()),
        "lines_split_over_several_keys": int((split > 1).sum()),
        "keys_holding_several_lines": int((merged > 1).sum()),
        "orphans": int((t["trade_line_key"] != t["clean_key"]).sum()),
    }


def score_relink(before: pd.DataFrame, after: pd.DataFrame, ledger_rows: list, clean: pd.DataFrame) -> dict:
    c = clean.drop_duplicates("source_id").set_index("source_id")["trade_line_key"]
    a = after[after["dq_use"] & after["source_id"].isin(c.index)].set_index("source_id")
    b = before[before["dq_use"] & before["source_id"].isin(c.index)].set_index("source_id")
    a_clean = c.reindex(a.index)
    groups = a.groupby("trade_line_key").groups
    changes = [r for r in ledger_rows if r["rule"] == "lines.relink" and r["action"] in CHANGING]
    flags = [r for r in ledger_rows if r["rule"] == "lines.relink" and r["action"] == "flag"]
    right = false = 0
    for r in changes:
        sid = r["source_id"]
        if sid not in a.index:
            continue
        mates = [s for s in groups[a.at[sid, "trade_line_key"]] if s != sid]
        if any(a_clean[s] == a_clean[sid] for s in mates):
            right += 1
        else:
            false += 1
    # orphans that have a true line: another usable row of the same clean line exists in the state
    n_in_line = b.assign(ck=c.reindex(b.index)).groupby("ck")["trade_line_key"].transform("size")
    orphan_b = b["trade_line_key"] != c.reindex(b.index)
    has_line = orphan_b & (n_in_line > 1)
    ok = bad = 0
    for sid in has_line.index[has_line]:
        mates = [s for s in groups[a.at[sid, "trade_line_key"]] if s != sid]
        mine = [s for s in mates if a_clean[s] == a_clean[sid]]
        other = [s for s in mates if a_clean[s] != a_clean[sid]]
        if mine and not other:
            ok += 1
        elif other:
            bad += 1
    n_ch = len(changes)
    return {
        "changes": n_ch,
        "flags": len(flags),
        "changes_right": right,
        "changes_false_merge": false,
        "false_merge_share": (false / n_ch) if n_ch else 0.0,
        "orphans_with_a_true_line": int(has_line.sum()),
        "orphans_with_a_true_line_right": ok,
        "orphans_with_a_true_line_in_a_group_with_another_line": bad,
        "right_share_of_orphans_with_a_line": (ok / int(has_line.sum())) if int(has_line.sum()) else None,
        "structure_before": line_structure(before, clean),
        "structure_after": line_structure(after, clean),
    }

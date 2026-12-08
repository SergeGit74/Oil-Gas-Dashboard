"""Score checkpoint 2 (ids, deals, names) against the truth. Evaluation code: it reads the truth stores.

Ids: for each damaged unique-id cell (corrupted, missing, reused): repaired exactly, repaired wrongly, queued, or left; by id
column and by
corruption type. A collision is UNRECOVERABLE when the clean world holds another record identical on every other column: no
method could
tell the two apart, so a repair of one is scored as an error and a tie sent to review as correct. Calibration: of the repairs
made at each
stated probability, the share that were exactly right. Deals and names are scored the same way (names also against a withheld
master).
"""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

import pandas as pd

from deal_finance.evaluation import truth_reader as tr
from deal_finance.evaluation.quality_eval import _source_id
from deal_finance.quality.ledger import CHANGING
from deal_finance.quality.names import NAME_COLUMNS

UNIQUE_ID_COLUMNS = {
    "ctrm_etrm_trades": "trade_id",
    "invoice_settlement": "invoice_no",
    "terminal_events": "voyage_id",
    "erp_accounting": "document_no",
    "bank_statements": "bank_txn_id",
}
HIDDEN = ("_uid", "_kind", "_withheld", "_deal")


def _damaged_cells(synth_root) -> pd.DataFrame:
    """Damaged cells with source ids, copies included (a duplicate is made after the damage, so it carries it)."""
    truth = Path(synth_root) / "_truth"
    mess, locs = tr.read_mess_truth(truth), tr.read_locations(truth)
    cells = mess[mess["column"] != "*"].copy()
    extra = []
    for c in mess[(mess["column"] == "*") & mess["detail"].str.contains("copy of ")].itertuples():
        orig = c.detail.split("copy of ")[1].split(" ")[0]
        for r in cells[cells["row_uid"] == orig].itertuples():
            extra.append(
                {
                    "drop_date": c.drop_date,
                    "table": r.table,
                    "row_uid": c.row_uid,
                    "row_number": c.row_number,
                    "column": r.column,
                    "original": r.original,
                    "corrupted": r.corrupted,
                    "operator": r.operator,
                    "detail": r.detail,
                }
            )
    if extra:
        cells = pd.concat([cells, pd.DataFrame(extra)], ignore_index=True)
    cells["source_id"] = [_source_id(d, locs.get(u)) for d, u in zip(cells["drop_date"], cells["row_uid"])]
    return cells[cells["source_id"].notna()]


def _unrecoverable(synth_root, cells: pd.DataFrame) -> set:
    """(table, source_id) of collision-damaged rows whose clean record is identical to another record apart from the id."""
    truth = Path(synth_root) / "_truth"
    out = set()
    for table, idc in UNIQUE_ID_COLUMNS.items():
        clean = tr.read_clean(truth, table)
        if clean.empty:
            continue
        cols = [c for c in clean.columns if c not in HIDDEN and c != idc]
        sig = clean[cols].astype(str).agg("|".join, axis=1)
        clean = clean.assign(_sig=sig)
        dup_sig = set(sig[sig.duplicated(keep=False)])
        hits = cells[(cells["table"] == table) & (cells["column"] == idc) & (cells["detail"] == "collision")]
        by_uid = clean.set_index("_uid")["_sig"]
        for r in hits.itertuples():
            uid = r.row_uid.split("#")[0]
            if uid in by_uid.index and by_uid.at[uid] in dup_sig:
                out.add((table, r.source_id))
    return out


def evaluate_ids_deals_names(run: dict, synth_root, withheld_master: set | None = None) -> dict:
    cells = _damaged_cells(synth_root)
    std = {t: df.set_index("source_id") for t, df in run["std"].items()}
    ledger = pd.DataFrame(run["ledger"].rows)
    by_cell = defaultdict(list)
    for r in ledger.itertuples():
        by_cell[(r.table, r.source_id, r.field)].append(r)
    unrec = _unrecoverable(synth_root, cells)
    out = {"ids": {}, "deals": {}, "names": {}}

    def outcome(table, sid, col, original):
        final = std[table].at[sid, col] if sid in std[table].index else None
        rows = by_cell.get((table, sid, col), [])
        if final == original and not any(x.action in CHANGING for x in rows):
            return "left_flagged" if rows else "left_unseen"  # not changed (never damaged in a way we touched)
        if final == original:
            return "repaired_exact"
        if any(x.action in CHANGING for x in rows):
            return "repaired_wrong"
        return "queued" if rows else "left_unseen"

    # ---- unique ids
    id_cells = cells[
        [
            (r.column == UNIQUE_ID_COLUMNS.get(r.table)) and r.operator in ("corrupted_id", "missing_id", "id_reuse")
            for r in cells.itertuples()
        ]
    ]
    ids = defaultdict(lambda: defaultdict(int))
    queue_by_cell = {}
    for q in (run["queue"].rows if run.get("queue") is not None else []):
        queue_by_cell.setdefault((q["table"], q["source_id"], q["field"]), q)

    def bucket(table, sid, col, original, o):
        """Three-way split of a damaged id: exact repair / queued with the correct candidate ranked first / not detected.
        Also kept apart: repaired wrongly, and queued without the correct candidate (a tie or a wrong one)."""
        if o == "repaired_exact":
            return "split_exact_repair"
        if o == "repaired_wrong":
            return "split_repaired_wrong"
        q = queue_by_cell.get((table, sid, col))
        if q is not None:
            if q["proposed"] == original:
                return "split_queued_correct_first"
            cands = json.loads(q["evidence"]).get("candidates", {}) if q.get("evidence") else {}
            # a tie lists its rivals unranked; the truth is one of them
            if original and original.removesuffix("-REV") in cands:
                return "split_queued_tie_truth_among_candidates"
            return "split_queued_without_correct_candidate"
        return "split_not_detected"

    for r in id_cells.itertuples():
        kind = "collision" if r.detail == "collision" else r.operator if r.operator != "corrupted_id" else f"corrupted:{r.detail}"
        o = outcome(r.table, r.source_id, r.column, r.original)
        if (r.table, r.source_id) in unrec:
            kind_u = "collision_unrecoverable"
            ids[kind_u]["damaged"] += 1
            ids[kind_u][o] += 1  # (no method can know which of two identical records it is)
            ids[kind_u]["auto_repaired_counted_as_error"] += int(o in ("repaired_exact", "repaired_wrong"))
            ids[kind_u]["sent_to_review_counted_correct"] += int(o in ("queued", "left_flagged"))
            continue
        b = bucket(r.table, r.source_id, r.column, r.original, o)
        for key in (kind, "ALL_RECOVERABLE", f"column:{r.table}.{r.column}"):
            ids[key]["damaged"] += 1
            ids[key][o] += 1
            ids[key][b] += 1
    damaged_ids = {(r.table, r.source_id, r.column) for r in id_cells.itertuples()}
    changing = ledger[(ledger["rule"] == "ids.group") & ledger["action"].isin(CHANGING)] if len(ledger) else ledger
    false_ids = [x for x in changing.itertuples() if (x.table, x.source_id, x.field) not in damaged_ids]
    for key, d in ids.items():
        n = d["damaged"]
        d["recall_exact"] = round(d["repaired_exact"] / n, 4) if n else None
        d["queued_or_flagged"] = d["queued"] + d["left_flagged"]
    out["ids"] = {k: dict(v) for k, v in ids.items()}
    out["ids"]["false_repairs"] = {"on_undamaged_id_cells": len(false_ids), "changing_rows": len(changing)}
    # calibration: repairs by stated probability
    cal = defaultdict(lambda: [0, 0])
    for x in changing.itertuples():
        b = "0.90-0.95" if x.confidence < 0.95 else ("0.95-0.98" if x.confidence < 0.98 else "0.98+")
        good = (x.table, x.source_id, x.field) in damaged_ids and std[x.table].at[x.source_id, x.field] == id_cells[
            (id_cells["table"] == x.table) & (id_cells["source_id"] == x.source_id)
        ]["original"].iloc[0]
        cal[b][0] += 1
        cal[b][1] += int(good)
    out["ids"]["calibration"] = {
        b: {"repairs": n, "exactly_right": g, "observed": round(g / n, 3) if n else None} for b, (n, g) in sorted(cal.items())
    }

    # ---- deals
    deal_cells = cells[(cells["column"] == "deal_id") & cells["operator"].isin(["corrupted_id", "missing_id"])]
    deals = defaultdict(lambda: defaultdict(int))
    for r in deal_cells.itertuples():
        o = outcome(r.table, r.source_id, "deal_id", r.original)
        for key in (r.table, "ALL"):
            deals[key]["damaged"] += 1
            deals[key][o] += 1
    for d in deals.values():
        d["recall_exact"] = round(d["repaired_exact"] / d["damaged"], 4) if d["damaged"] else None
    out["deals"] = {k: dict(v) for k, v in deals.items()}
    damaged_deals = {(r.table, r.source_id) for r in deal_cells.itertuples()}
    deal_changes = ledger[(ledger["rule"] == "deals.profile")] if len(ledger) else ledger
    out["deals"]["false_repairs"] = {
        "on_undamaged_deal_cells": sum((x.table, x.source_id) not in damaged_deals for x in deal_changes.itertuples()),
        "changing_rows": len(deal_changes),
    }

    # ---- names (every name cell; the true name is the clean value)
    truth = Path(synth_root) / "_truth"
    names = defaultdict(int)
    withheld = withheld_master or set()
    wh = defaultdict(int)
    for table, cols in NAME_COLUMNS.items():
        clean = tr.read_clean(truth, table)
        locs = tr.read_locations(truth)
        for rec in clean.to_dict("records"):
            loc = locs.get(rec["_uid"])
            if not loc or "row" not in loc:
                continue
            sid = f"{_drop_of(rec['_uid'])}/{loc['file']}:{loc['row']}"
            for col in cols:
                true = rec[col]
                if not true or sid not in std[table].index:
                    continue
                final = std[table].at[sid, col]
                rows = [x for x in by_cell.get((table, sid, col), []) if x.rule.startswith("names.")]
                status = (
                    "not_in_master"
                    if any(x.rule == "names.not_in_master" for x in rows)
                    else "review"
                    if any(x.rule == "names.review" for x in rows)
                    else "accepted"
                    if any(x.rule == "names.master" for x in rows)
                    else "silent"
                )
                if true in withheld:
                    wh["rows"] += 1
                    wh["false_match"] += int(final != true and status == "accepted")
                    wh["review"] += int(status == "review")
                    wh["not_in_master"] += int(status == "not_in_master")
                    wh["silent_unchanged"] += int(status == "silent" and final == true)
                else:
                    names["rows"] += 1
                    names["changed_wrongly"] += int(status == "accepted" and final != true)
                    names["review"] += int(status == "review")
                    names["not_in_master"] += int(status == "not_in_master")
    nv = cells[cells["operator"] == "name_variant"]
    vo = defaultdict(int)
    for r in nv.itertuples():
        if r.original in withheld:
            continue
        o = outcome(r.table, r.source_id, r.column, r.original)
        rows = by_cell.get((r.table, r.source_id, r.column), [])
        tag = (
            "accepted_correct"
            if o == "repaired_exact"
            else "accepted_wrong"
            if o == "repaired_wrong"
            else "review"
            if any(x.rule == "names.review" for x in rows)
            else "not_in_master"
            if any(x.rule == "names.not_in_master" for x in rows)
            else "left"
        )
        vo["damaged"] += 1
        vo[tag] += 1
    vo = dict(vo)
    vo["accuracy"] = round(vo.get("accepted_correct", 0) / vo["damaged"], 4) if vo.get("damaged") else None
    vo["error_rate_on_accepted"] = round(
        vo.get("accepted_wrong", 0) / max(1, vo.get("accepted_correct", 0) + vo.get("accepted_wrong", 0)), 4
    )
    out["names"] = {"damaged_variants": vo, "all_name_cells": dict(names), "withheld_from_master": dict(wh)}
    qrows = run["queue"].rows if run.get("queue") is not None else []
    days = set()
    for df in run["std"].values():
        if "recorded_at" in df.columns:
            days |= set(df["recorded_at"].dropna())
    n_items = sum(q["kind"] in ("name", "new_party") for q in qrows)
    out["names"]["review_volume"] = {"queue_items": n_items, "drop_days_loaded": len(days),
                                     "items_per_drop_day": round(n_items / len(days), 2) if days else None}
    return out


def _drop_of(uid: str) -> str:
    """The recorded date is the last part of a clean row's uid (table|key|kind|date)."""
    return uid.rsplit("|", 1)[-1]


__all__ = ["evaluate_ids_deals_names", "json"]

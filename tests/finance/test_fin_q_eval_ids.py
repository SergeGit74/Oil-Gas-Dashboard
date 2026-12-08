"""The checkpoint 2 scoring code on tiny hand-built truths: a perfect repairer, a useless one, one that damages a clean id, and an
unrecoverable collision (two clean records identical but for the id)."""
import datetime as dt
import json

import pandas as pd
from test_fin_q_eval import FakeLedger

from deal_finance.evaluation.quality_eval_ids import evaluate_ids_deals_names
from deal_finance.synthetic.truth import TruthWriter

DAY = dt.date(2026, 9, 10)
FILE = "01_trades.csv"
T = "ctrm_etrm_trades"
UIDS = ("u1", "u2", "u3", "u4", "u5")
CLEAN_IDS = {"u1": "TR-100001", "u2": "TR-100002", "u3": "TR-100003", "u4": "TR-100004", "u5": "TR-100005"}


def mess(uid, column, original, corrupted, operator, detail=""):
    return {"table": T, "row_uid": uid, "column": column, "original": original, "corrupted": corrupted, "operator": operator, "detail": detail}


def build(tmp_path):
    w = TruthWriter(tmp_path / "_truth")
    rows = [mess("u1", "trade_id", "TR-100001", "TR-10001", "corrupted_id", "dropped_digit"),
            mess("u2", "trade_id", "TR-100002", "", "missing_id"),
            mess("u3", "trade_id", "TR-100003", "TR-100004", "corrupted_id", "collision"),
            mess("u5", "deal_id", "DL-1005", "DL-1055", "corrupted_id", "substitution")]
    # u3 and u4 are identical on every column but the id: an unrecoverable collision
    clean = {T: [{"_uid": u, "trade_id": CLEAN_IDS[u], "deal_id": "DL-1005", "counterparty": "Quillon Ridge Trading",
                  "quantity_mt": "5000" if u in ("u3", "u4") else str(1000 * int(u[1:]))} for u in UIDS]}
    row_numbers = {(T, u): n for n, u in enumerate(UIDS, start=1)}
    w.write_drop(DAY, rows, [], [], clean, [], row_numbers, {u: {"file": FILE, "row": n} for (_, u), n in row_numbers.items()})
    return tmp_path


def sid(n):
    return f"{DAY.isoformat()}/{FILE}:{n}"


def run_of(ids: dict, deal5: str, ledger_rows):
    """std trades frame: trade ids by row number, row 5's deal id."""
    recs = [{"source_id": sid(n), "row_key": f"k{n}", "trade_id": v, "deal_id": "DL-1005" if n != 5 else deal5,
             "counterparty": "Quillon Ridge Trading"} for n, v in ids.items()]
    empty = {t: pd.DataFrame({"source_id": [], "row_key": [], "deal_id": [], "counterparty": []})
             for t in ("invoice_settlement", "terminal_events", "erp_accounting", "bank_statements")}
    return {"std": {T: pd.DataFrame(recs), **empty}, "ledger": FakeLedger(ledger_rows)}


def entry(n, field, rule, action, before, after, conf=0.97):
    return {"table": T, "source_id": sid(n), "row_key": f"k{n}", "field": field, "rule": rule, "action": action, "before": before,
            "after": after, "confidence": conf, "evidence": json.dumps({})}


def fake_ledger(rows):
    class L(FakeLedger):
        pass
    return pd.DataFrame(rows) if rows else pd.DataFrame(columns=["table", "source_id", "row_key", "field", "rule", "action", "before",
                                                                    "after", "confidence", "evidence"])


def score(tmp_path, ids, deal5, rows):
    class Rows:
        def __init__(self, r):
            self.rows = r
    return evaluate_ids_deals_names(run_of(ids, deal5, rows) | {"ledger": Rows(rows)}, build(tmp_path))


GOOD = {1: "TR-100001", 2: "TR-100002", 3: "TR-100003", 4: "TR-100004", 5: "TR-100005"}
DAMAGED = {1: "TR-10001", 2: "", 3: "TR-100004", 4: "TR-100004", 5: "TR-100005"}


def test_a_perfect_repairer_recovers_every_recoverable_id_and_the_deal_and_makes_no_false_repair(tmp_path):
    rows = [entry(1, "trade_id", "ids.group", "repair", "TR-10001", "TR-100001"),
            entry(2, "trade_id", "ids.group", "derive", "", "TR-100002"),
            entry(5, "deal_id", "deals.profile", "repair", "DL-1055", "DL-1005", 0.8)]
    ev = score(tmp_path, GOOD | {3: "TR-100004"}, "DL-1005", rows)
    i = ev["ids"]
    assert i["ALL_RECOVERABLE"]["damaged"] == 2 and i["ALL_RECOVERABLE"]["repaired_exact"] == 2 and i["ALL_RECOVERABLE"]["recall_exact"] == 1.0
    assert i["collision_unrecoverable"]["damaged"] == 1                              # u3 vs u4: identical but for the id
    assert i["false_repairs"] == {"on_undamaged_id_cells": 0, "changing_rows": 2}
    assert ev["deals"]["ALL"]["repaired_exact"] == 1 and ev["deals"]["false_repairs"]["on_undamaged_deal_cells"] == 0


def test_a_repairer_that_does_nothing_scores_zero_recall(tmp_path):
    ev = score(tmp_path, DAMAGED, "DL-1055", [])
    assert ev["ids"]["ALL_RECOVERABLE"]["repaired_exact"] == 0 and ev["ids"]["ALL_RECOVERABLE"]["recall_exact"] == 0.0
    assert ev["deals"]["ALL"]["repaired_exact"] == 0 and ev["ids"]["false_repairs"]["changing_rows"] == 0


def test_a_wrong_repair_and_a_change_to_a_clean_id_are_counted(tmp_path):
    rows = [entry(1, "trade_id", "ids.group", "repair", "TR-10001", "TR-100099"),
            entry(5, "trade_id", "ids.group", "repair", "TR-100005", "TR-100006")]
    ev = score(tmp_path, GOOD | {1: "TR-100099", 5: "TR-100006", 3: "TR-100004"}, "DL-1005", rows)
    assert ev["ids"]["ALL_RECOVERABLE"]["repaired_wrong"] == 1
    assert ev["ids"]["false_repairs"]["on_undamaged_id_cells"] == 1


def test_repairing_an_unrecoverable_collision_is_an_error_and_queueing_it_is_not(tmp_path):
    bad = score(tmp_path / "a", GOOD | {3: "TR-100003", 4: "TR-100004"}, "DL-1005",
                [entry(3, "trade_id", "ids.group", "repair", "TR-100004", "TR-100003")])
    assert bad["ids"]["collision_unrecoverable"]["auto_repaired_counted_as_error"] == 1    # even a lucky guess is not a method
    ok = score(tmp_path / "b", DAMAGED, "DL-1005", [entry(3, "trade_id", "ids.tie", "flag", "TR-100004", "TR-100004", 0.4)])
    c = ok["ids"]["collision_unrecoverable"]
    assert c["sent_to_review_counted_correct"] == 1 and c.get("auto_repaired_counted_as_error", 0) == 0

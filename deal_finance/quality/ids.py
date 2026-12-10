"""S3: repair identifiers from the OTHER fields of the same record. The raw layer is never touched; the repaired id lives in the
standardised frame and every change is a ledger row with its candidates, runner-up and probability.

Rows that describe one real record share a group key (fields other than the id). If they carry more than one id, the ids are
rivals.
The probability that the majority id is right comes from a model of independent corruption (see config/quality.yaml, `ids`):
    odds(y over x) = A ** (k_y - k_x)  x  support_odds ** (support_y - support_x)  x  sequence factor      (A from the
    corruption rates)
    p = (1 - key_collision_prior) * odds / (1 + odds)
An exact tie has odds 1 unless support or the sequence feature (ablation only) breaks it. Two ids that each appear in two or
more rows of
a group are two records that happen to share a key: nothing is changed. A change is made only at or above
`auto_accept_probability`;
between `review_floor` and that, the row is queued with the candidate; below, ties and unknowns are queued without one.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter

import numpy as np
from rapidfuzz.distance import Levenshtein

from deal_finance.quality.ledger import Ledger
from deal_finance.quality.review import ReviewQueue
from deal_finance.quality.standardise import id_widths

SPECS = {
    "ctrm_etrm_trades": {"id": "trade_id", "key": ["deal_id", "trade_type", "counterparty", "quantity_mt", "trade_date"]},
    # the invoice DATE is part of the key (log row 26): rows of one invoice share it (the "Paid" update copies the row), and a
    # duplicate invoice under another number is dated days later, so it must not be grouped with the original
    "invoice_settlement": {
        "id": "invoice_no",
        "key": ["deal_id", "vendor", "service", "invoice_line", "amount_usd", "invoice_date"],
    },
    "terminal_events": {"id": "voyage_id", "key": ["deal_id", "vessel", "terminal", "quantity_mt"]},
    "erp_accounting": {"id": "document_no", "key": ["deal_id", "vendor_customer", "amount", "currency", "description"]},
}


def base_id(value: str) -> str:
    """A reversal's number is its accrual's number plus -REV: they are one id for matching."""
    return value[:-4] if value.endswith("-REV") else value


def numeric_part(value: str):
    m = re.search(r"(\d+)(?:-REV)?$", value)
    return int(m.group(1)) if m else None


def model_probability(k_y: int, k_x: int, s_y: int, s_x: int, seq_factor: float, cfg: dict) -> float:
    """Probability that y (not x) is the true id. See the module docstring."""
    c = cfg["ids"]
    a = (1 - c["assumed_corruption_rate"]) / (c["assumed_corruption_rate"] * c["corruption_to_specific_id"])
    cap = c["support_cap_rows"]
    log_odds = (k_y - k_x) * np.log(a) + (min(s_y, cap) - min(s_x, cap)) * np.log(c["support_odds_per_row"]) + np.log(seq_factor)
    odds = float(np.exp(np.clip(log_odds, -50, 50)))
    return (1 - c["key_collision_prior"]) * odds / (1 + odds)


def _sequence_factor(df, deal, col, in_group_ids: set, y: str, x: str, cfg: dict) -> float:
    """Which of y and x sits nearer the numbering block of the deal's other ids? Learned from the data: the span is the median
    gap."""
    ref = sorted(
        {numeric_part(base_id(v)) for v in df.loc[df["deal_id"] == deal, col] if v and base_id(v) not in in_group_ids} - {None}
    )
    vy, vx = numeric_part(y), numeric_part(x)
    if len(ref) < 2 or vy is None or vx is None:
        return 1.0
    span = max(1.0, float(np.median(np.diff(ref))))
    dy, dx = min(abs(vy - r) for r in ref), min(abs(vx - r) for r in ref)
    odds = cfg["ids"]["sequence_odds"]
    return odds if dx - dy > span else (1.0 / odds if dy - dx > span else 1.0)


PHASE5_TABLES = ("invoice_settlement", "ctrm_etrm_trades")  # where a duplicate is a meaningful anomaly candidate


def possible_duplicates(ledger, tables: tuple = PHASE5_TABLES):
    """The Phase 5 view of the `ids.possible_duplicate` flags: one row per flagged row, BOTH numbers, kept as two or merged.

    Restricted to invoices and trades: a damaged voyage or ERP id that stays well-formed looks exactly like two real numbers,
    so the     flag is noise there. The LEDGER flag stays on every table."""
    import json

    import pandas as pd

    rows = []
    for r in ledger.rows:
        if r["rule"] == "ids.possible_duplicate" and r["table"] in tables:
            ev = json.loads(r["evidence"])
            rows.append(
                {
                    "table": r["table"],
                    "source_id": r["source_id"],
                    "number_as_delivered": r["before"],
                    "numbers": " / ".join(ev["numbers"]),
                    "kept_as_two": bool(ev["kept_as_two"]),
                    "probability": r["confidence"],
                    "veto_state": ev.get("veto_state"),
                }
            )
    return pd.DataFrame(
        rows, columns=["table", "source_id", "number_as_delivered", "numbers", "kept_as_two", "probability", "veto_state"]
    )


def _possible_duplicate(ledger, queue, table, sid, rk, idc, row_id, other, p, ev, kept_as_two: bool) -> None:
    """Flag a pair of WELL-FORMED, different ids that share a record key: a duplicate looks exactly like this. Visible to
    Phase 5 as an anomaly candidate: a ledger flag and a review item naming BOTH numbers; the number as delivered stays in the
    raw layer."""
    numbers = sorted({row_id, other})
    note = (
        "kept as two records (the counterpart evidence says there are several)"
        if kept_as_two
        else "merged by the id repair: the number as delivered is in the raw layer and in this row's `before`"
    )
    ledger.add(
        table,
        sid,
        rk,
        idc,
        row_id,
        row_id,
        "flag",
        "ids.possible_duplicate",
        p,
        {"numbers": numbers, "kept_as_two": kept_as_two, "note": note, "veto_state": ev.get("veto_state")},
    )
    queue.add(
        "id_possible_duplicate",
        table,
        sid,
        idc,
        row_id,
        other,
        f"possible duplicate: {numbers[0]} and {numbers[1]} share one record key",
        p,
        0.0,
        {"numbers": numbers, "kept_as_two": kept_as_two},
    )


def repair_ids(std: dict, cfg: dict, ledger: Ledger, queue: ReviewQueue, use_sequence: bool = False, veto=None) -> dict:
    """Repair, derive or queue ids table by table. Returns counts by outcome.

    `veto` (optional, see linkage/veto.py): an object whose `evidence(table, key, ids, has_blank)` returns (state, counterparts,
    potential records). VETO keeps every id and queues the group; in strict mode a repair that is not CONFIRMed goes to review;
    otherwise the repair stands. Any repair merging two WELL-FORMED, different ids also writes an `ids.possible_duplicate` flag
    naming both numbers (a duplicate invoice looks like this), whatever the veto said."""
    ic = cfg["ids"]
    counts = Counter()
    for table, spec in SPECS.items():
        df, idc = std[table], spec["id"]
        use = df[df["dq_use"]]
        prefix = cfg["id_fields"][table][idc]
        width = id_widths(use, table, cfg).get(idc)
        valid_pat = re.compile(rf"^{prefix}-\d{{{width}}}$" if width else rf"^{prefix}-\d+$")
        # rows per (deal, base id) over the whole column, for the support evidence
        deal_counts = Counter(zip(use["deal_id"], use[idc].map(base_id)))
        for key, grp in use.groupby(spec["key"], dropna=False):
            ids = grp[idc].map(base_id)
            nonblank = ids[ids != ""]
            if nonblank.nunique() == 0 and (ids == "").sum() <= 1:
                continue
            vc = Counter(nonblank)
            if sum(1 for n in vc.values() if n >= 2) >= 2:
                counts["distinct_records_in_group"] += 1  # two ids each backed by several rows: two records, one key
                continue
            if len(vc) == 0:
                counts["no_id_in_group"] += 1
                continue
            if len(vc) == 1 and (ids == "").sum() == 0 and valid_pat.match(next(iter(vc))):
                continue  # all rows agree on a well-formed id
            ranked = sorted(vc.items(), key=lambda t: (-t[1], t[0]))
            if len(vc) >= 3 and not (ranked[0][1] >= 3 and ranked[0][1] >= 3 * ranked[1][1]):
                counts["multi_id_group_skipped"] += 1  # equal lots: several records, one key; no single id dominates
                continue
            valid_ranked = [(i, k) for i, k in ranked if valid_pat.match(i)]
            if not valid_ranked:
                counts["no_well_formed_id_in_group"] += 1  # nothing here can donate an id
                for idx in grp.index:
                    if grp.at[idx, idc] != "":
                        ledger.add(
                            table,
                            grp.at[idx, "source_id"],
                            grp.at[idx, "row_key"],
                            idc,
                            grp.at[idx, idc],
                            grp.at[idx, idc],
                            "flag",
                            "ids.no_donor",
                            0.0,
                            {"note": "the id is malformed and no row of the record has a well-formed one"},
                        )
                continue
            winner, k_win = valid_ranked[0]
            deal = grp["deal_id"].iloc[0]
            decisions = {}  # loser id -> (winner, p, evidence)
            for loser in [i for i in set(ids) if i != winner]:
                k_lose = vc.get(loser, 0)
                near = loser == "" or Levenshtein.distance(loser, winner) <= ic["support_edit_distance_max"]
                malformed = loser != "" and not valid_pat.match(loser)
                far = loser != "" and not malformed and Levenshtein.distance(loser, winner) > ic["repair_edit_distance_max"]
                s_w = max(0, deal_counts.get((deal, winner), 0) - k_win) if near else 0
                s_l = max(0, deal_counts.get((deal, loser), 0) - k_lose) if (near and loser) else 0
                seq = _sequence_factor(use, deal, idc, set(vc) | {""}, winner, loser, cfg) if (use_sequence and loser) else 1.0
                p = model_probability(k_win, k_lose, s_w, s_l, seq, cfg)
                if malformed:
                    p = 1 - ic["key_collision_prior"]  # an id that fails the column's format cannot be the true one
                elif far:
                    p = min(p, ic["review_floor"])  # too far apart to be one corruption: a person decides
                if k_win == k_lose and p < 0.5 and not malformed:  # an exact tie the evidence cannot break
                    p = min(p, 0.5 * (1 - ic["key_collision_prior"]))
                decisions[loser] = (
                    winner,
                    p,
                    {
                        "candidates": dict(vc),
                        "support": {winner: s_w, loser: s_l},
                        "sequence_factor": seq,
                        "runner_up": loser or None,
                        "group_size": len(grp),
                        "winner_rows": k_win,
                        "loser_rows": k_lose,
                        "probability": round(p, 4),
                    },
                )
            vstate = None  # the veto's evidence for this group, computed once and only if needed
            for idx in grp.index:
                row_id = grp.at[idx, idc]
                loser = base_id(row_id)
                if loser not in decisions:
                    continue
                win, p, ev = decisions[loser]
                suffix = "-REV" if row_id.endswith("-REV") else ""
                # a blank reversal/accrual: it takes the suffix its partner lacks
                if table == "erp_accounting" and row_id == "":
                    partner_rev = [x for x in grp[idc] if x]
                    suffix = "-REV" if partner_rev and not partner_rev[0].endswith("-REV") else ""
                new = win + suffix
                sid, rk = grp.at[idx, "source_id"], grp.at[idx, "row_key"]
                if p >= ic["auto_accept_probability"]:
                    action = "derive" if row_id == "" else "repair"
                    if veto is not None:
                        if vstate is None:
                            vstate = veto.evidence(table, key, set(vc), bool((ids == "").any()))
                        state, n_cp, n_pot = vstate
                        counts["veto_" + state.lower().replace(" ", "_")] += 1
                        ev = {**ev, "veto_state": state, "counterparts": n_cp, "potential_records": n_pot}
                        if state == "VETO" or (veto.strict and state != "CONFIRM"):
                            rule = "ids.veto" if state == "VETO" else "ids.strict_review"
                            why = (
                                "as many counterpart records as ids: several records, not one record with a damaged id"
                                if state == "VETO"
                                else "strict mode: the repair is not confirmed by the counterpart evidence"
                            )
                            ledger.add(table, sid, rk, idc, row_id, row_id, "flag", rule, p, {**ev, "proposed": new})
                            queue.add("id_veto" if state == "VETO" else "id", table, sid, idc, row_id, new, why, p, 0.0, ev)
                            counts["vetoed" if state == "VETO" else "strict_review"] += 1
                            if state == "VETO" and loser and valid_pat.match(loser) and valid_pat.match(win):
                                _possible_duplicate(ledger, queue, table, sid, rk, idc, row_id, new, p, ev, kept_as_two=True)
                                counts["possible_duplicate"] += 1
                            continue
                    ledger.add(table, sid, rk, idc, row_id, new, action, "ids.group", p, ev)
                    df.at[idx, idc] = new
                    counts["derived" if row_id == "" else "repaired"] += 1
                    if action == "repair" and loser and valid_pat.match(loser) and valid_pat.match(win) and loser != win:
                        _possible_duplicate(ledger, queue, table, sid, rk, idc, row_id, new, p, ev, kept_as_two=False)
                        counts["possible_duplicate"] += 1
                elif p >= ic["review_floor"]:
                    ledger.add(table, sid, rk, idc, row_id, row_id, "flag", "ids.review", p, {**ev, "proposed": new})
                    queue.add(
                        "id", table, sid, idc, row_id, new, "a likely id repair below the auto-accept probability", p, 0.0, ev
                    )
                    counts["queued_with_candidate"] += 1
                else:
                    ledger.add(table, sid, rk, idc, row_id, row_id, "flag", "ids.tie", p, {**ev, "proposed": ""})
                    queue.add(
                        "id_tie",
                        table,
                        sid,
                        idc,
                        row_id,
                        "",
                        "rows of one record carry different ids and nothing says which is right",
                        p,
                        0.0,
                        ev,
                    )
                    counts["tie_unresolved"] += 1
    for table, spec in SPECS.items():  # blank ids no group could fill
        df, idc = std[table], spec["id"]
        for idx in df.index[df["dq_use"] & (df[idc] == "")]:
            ledger.add(
                table,
                df.at[idx, "source_id"],
                df.at[idx, "row_key"],
                idc,
                "",
                "",
                "flag",
                "ids.missing",
                0.0,
                {"note": "no other row of the record carries the id"},
            )
            queue.add(
                "id_missing", table, df.at[idx, "source_id"], idc, "", "", "id is blank and nothing else says what it was", 0.0
            )
            counts["missing_unfilled"] += 1
    # a line key for every trade row: the id when it is a trade id, else a hash of the record key (flagged as derived)
    t = std["ctrm_etrm_trades"]
    pat = re.compile(r"^TR-\d+$")
    keys, derived = [], []
    for idx in t.index:
        tid = t.at[idx, "trade_id"]
        if pat.match(tid):
            keys.append(tid)
            derived.append(False)
        else:
            basis = "|".join(str(t.at[idx, c]) for c in SPECS["ctrm_etrm_trades"]["key"])
            keys.append("LK-" + hashlib.sha1(basis.encode()).hexdigest()[:10])
            derived.append(True)
            counts["line_key_derived"] += 1
    t["trade_line_key"], t["trade_line_key_derived"] = keys, derived
    return dict(counts)

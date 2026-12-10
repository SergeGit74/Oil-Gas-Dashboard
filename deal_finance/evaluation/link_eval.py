"""Score linkage, the id veto and the derived deal ids against the TRUTH (evaluation code: it is the only place that reads the
link truth).

DEFINITIONS (fixed before the first 3e scoring run):
  link / record pair   one (left record, right record) pair the engine linked, or one pair the truth says belongs together, as
  RECORD keys (a trade's
                       versions, an invoice line and its "Paid" update, a voyage's events are one record; ids as repaired by the
                       pipeline).
  precision            of the engine's record pairs in a band, the share that are true pairs; the count behind it (pairs and
  true pairs) is always reported.
  recall               of the TRUE pairs both of whose records the engine had in its candidate frames ("findable"), the share
  the engine linked in the band.
  auto+review          the union of the AUTO and REVIEW links: what a person would see; it measures how much of the truth the
  engine puts in front of one.
  as-of day D          a true pair counts only if both its rows were recorded on or before D, and an engine link only if its
  later row was.
The engine's L4 links a payment to ERP POSTINGS; the truth links it to INVOICE LINES, so the true L4 pairs are COMPOSED (payment
to line, line to its
ERP invoice posting) and the number of true payment-line pairs that compose is reported (`l4_coverage`).
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path

import pandas as pd

from deal_finance.evaluation import truth_reader as tr
from deal_finance.evaluation.link_truth import link_pairs
from deal_finance.evaluation.veto_patterns import PATTERNS, classify_wrong_repair, inside_reach

PROB_BANDS = (("p>=0.95", 0.95, 2.0), ("0.5<=p<0.95", 0.5, 0.95), ("p<0.5", -1.0, 0.5))


def _rate(k: int, n: int):
    return round(k / n, 4) if n else None


# ------------------------------------------------------------------------------------------------------------ pure scoring of
# record pairs
def score_pairs(links: pd.DataFrame, true_pairs: set, findable: set) -> dict:
    """links: one row per engine record pair with left_record, right_record, band ("auto" or "review"), p_used, estimator.
    Counts first, rates next."""
    out: dict = {"true_pairs": len(true_pairs), "findable_pairs": len(findable)}
    if len(links):
        ordered = links.assign(_a=(links["band"] != "auto").astype(int)).sort_values("_a", kind="stable")
        ordered = ordered.drop_duplicates(["left_record", "right_record"])
    else:
        ordered = links
    pairs = [(a, b) for a, b in zip(ordered["left_record"], ordered["right_record"])] if len(ordered) else []
    band = list(ordered["band"]) if len(ordered) else []
    is_true = [p in true_pairs for p in pairs]
    for name, sel in (("auto", lambda b: b == "auto"), ("review", lambda b: b == "review"), ("auto_review", lambda b: True)):
        n = sum(1 for b in band if sel(b))
        k = sum(1 for b, t in zip(band, is_true) if sel(b) and t)
        out[name] = {"n": n, "true": k, "precision": _rate(k, n)}
    found_auto = {p for p, b in zip(pairs, band) if b == "auto"} & findable
    found_all = set(pairs) & findable
    out["recall_auto"] = {"found": len(found_auto), "of": len(findable), "rate": _rate(len(found_auto), len(findable))}
    out["recall_auto_review"] = {"found": len(found_all), "of": len(findable), "rate": _rate(len(found_all), len(findable))}
    by: dict = {}
    if len(ordered):
        for label, lo, hi in PROB_BANDS:
            sub = {}
            for est in sorted(set(ordered["estimator"])):
                m = [
                    (p, t)
                    for p, t, pu, e in zip(pairs, is_true, ordered["p_used"], ordered["estimator"])
                    if e == est and lo <= pu < hi
                ]
                sub[est] = {"n": len(m), "true": sum(t for _, t in m), "precision": _rate(sum(t for _, t in m), len(m))}
            by[label] = sub
    out["by_probability"] = by
    return out


def score_splits(engine: list, truth_share: dict, tol: float = 0.02) -> dict:
    """engine: [(payment record, engine share)]; truth_share: {record: true share}. Of the engine's split parts (share < 1), how
    many carry the true share."""
    parts = [(r, s) for r, s in engine if s is not None and s < 0.999]
    ok = sum(1 for r, s in parts if r in truth_share and abs(truth_share[r] - s) <= tol)
    return {
        "engine_split_parts": len(parts),
        "share_matches_truth": ok,
        "rate": _rate(ok, len(parts)),
        "true_split_parts": sum(1 for s in truth_share.values() if s < 0.999),
    }


# ------------------------------------------------------------------------------------------------------------ reading the truth
def day_of(uid: str) -> str:
    """The recorded day of a row, from its uid (a mess-operator copy carries a "#dup" suffix after the day)."""
    return uid.rsplit("|", 1)[-1].split("#")[0]


class Truth:
    def __init__(self, synth_root):
        self.dir = Path(synth_root) / "_truth"
        self.links = tr.read_links(self.dir)
        self.loc = tr.read_locations(self.dir)
        self._clean: dict = {}

    def sid(self, uid: str):
        loc = self.loc.get(uid)
        return f"{day_of(uid)}/{loc['file']}:{loc['row']}" if loc and "row" in loc else None

    def clean(self, table: str) -> pd.DataFrame:
        if table not in self._clean:
            df = tr.read_clean(self.dir, table)
            self._clean[table] = df.set_index("_uid") if len(df) else df
        return self._clean[table]

    def anomaly_uids(self, kind: str) -> set:
        a = tr.read_anomalies(self.dir)
        out: set = set()
        for u, t in zip(a["uids"], a["type"]) if len(a) else []:
            if t == kind:
                out |= set(json.loads(u))
        return out


def true_record_pairs(truth: Truth, r2r: dict, day: str) -> dict:
    """True RECORD pairs as of `day` (ISO string): L3, L4 (composed), L6, L1, with the L4 composition coverage and the true
    payment shares."""
    p = link_pairs(truth.links)
    if p.empty:
        return {t: set() for t in ("L3", "L4", "L6", "L1")} | {"l4_coverage": {}, "l4_share": {}}
    p = p[(p["uid_a"].map(day_of) <= day) & (p["uid_b"].map(day_of) <= day)]

    def rk(uid):
        sid = truth.sid(uid)
        return r2r.get(uid.split("|")[0], {}).get(sid) if sid else None

    def pairs_of(df):
        return {(a, b) for a, b in ((rk(x), rk(y)) for x, y in zip(df["uid_a"], df["uid_b"])) if a and b}

    l3 = p[(p["link_type"] == "L3") & (p["role_a"] == "invoice_line") & (p["role_b"] == "erp_invoice")]
    line_to_post = defaultdict(set)
    for a, b in zip(l3["uid_a"], l3["uid_b"]):
        line_to_post[a].add(b)
    l4 = p[(p["link_type"] == "L4")]
    composed, n_pl, n_with, n_none = set(), 0, 0, 0
    for a, b in zip(l4["uid_a"], l4["uid_b"]):
        n_pl += 1
        posts = line_to_post.get(b, set())
        if not posts:
            n_none += 1
            continue
        n_with += 1
        for q in posts:
            ra, rb = rk(a), rk(q)
            if ra and rb:
                composed.add((ra, rb))
    share = {rk(a): float(s) for a, s in zip(l4["uid_a"], l4["share"]) if rk(a) and s == s}
    l6 = p[(p["link_type"] == "L6") & (p["role_a"] == "settlement") & p["role_b"].isin(["trade_buy", "trade_sell"])]
    l1 = p[(p["link_type"] == "L1") & p["role_a"].isin(["trade_buy", "trade_sell"]) & (p["role_b"] == "voyage_event")]
    return {
        "L3": pairs_of(l3),
        "L4": composed,
        "L6": pairs_of(l6),
        "L1": pairs_of(l1),
        "l4_share": share,
        "l4_coverage": {
            "true_payment_line_pairs": n_pl,
            "line_has_an_erp_posting_asof": n_with,
            "line_without_a_posting_asof": n_none,
            "composed_record_pairs": len(composed),
            "rate": _rate(n_with, n_pl),
        },
    }


def findable_pairs(true: dict, frames: dict) -> dict:
    """The true pairs whose BOTH records are in the engine's candidate frames (`frames`: {name: set of record keys})."""
    side = {
        "L3": ("lines", "postings"),
        "L4": ("payments", "postings"),
        "L6": ("settlements", "trades"),
        "L1": ("trades", "voyages"),
    }
    return {t: {(a, b) for a, b in true[t] if a in frames[side[t][0]] and b in frames[side[t][1]]} for t in side}


# ------------------------------------------------------------------------------------------------------------ what the
# unexplained is
def diagnose_unlinked(
    unlinked: list, rights_of: dict, left_info: dict, right_info: dict, taken: set, band: tuple, true_share: dict
) -> dict:
    """Classify each unlinked LEFT record by the first rule that fits (order fixed before scoring):
      no_true_counterpart_asof        the truth has no counterpart recorded by the day scored
      counterpart_not_in_candidate_frame  a true counterpart is not among the engine's candidates (filtered, undated, or its id
      repaired elsewhere)
      split_part_not_recognised       the true share is below 1 (a part of a split) and the amounts do not add up here
      amount_differs                  the amounts of the true counterparts do not equal the record's amount
      counterpart_off_lag_band        the amounts agree but the lag is outside the learned band
      counterpart_taken_by_another_link  a true counterpart is already linked to another record
      other
    left_info: {record: (amount in cents, date)}; right_info: same for rights."""
    out: Counter = Counter()
    for rec in unlinked:
        rights = rights_of.get(rec, set())
        if not rights:
            out["no_true_counterpart_asof"] += 1
        elif any(r not in right_info for r in rights):
            out["counterpart_not_in_candidate_frame"] += 1
        else:
            amt, dte = left_info.get(rec, (None, None))
            total = sum(right_info[r][0] for r in rights)
            if true_share.get(rec, 1.0) < 0.999 and total != amt:
                out["split_part_not_recognised"] += 1
            elif total != amt:
                out["amount_differs"] += 1
            elif any(
                not (band[0] <= (dte - right_info[r][1]) <= band[1])
                for r in rights
                if dte == dte and right_info[r][1] == right_info[r][1]
            ):
                out["counterpart_off_lag_band"] += 1
            elif any(r in taken for r in rights):
                out["counterpart_taken_by_another_link"] += 1
            else:
                out["other"] += 1
    return {"n": len(unlinked), "by_cause": dict(out)}


# ------------------------------------------------------------------------------------------------------------ the veto
def score_veto(decisions: list) -> dict:
    """decisions: one dict per id repair or derive the id stage proposed: {table, trade_type, state (CONFIRM/VETO/NO EVIDENCE or
    None when the veto is
        off), outcome ("applied", "vetoed" or "strict_review"), written (the id written or proposed), clean, before, real_ids}.
        Returns counts by
        inside/outside the veto's reach: applied right/wrong, wrong repairs PREVENTED (vetoed and wrong), right repairs WRONGLY
        vetoed, wrong repairs NOT
        SEEN (applied, wrong), strict-mode reviews, and the pattern of every wrong written id."""
    out = {"inside": Counter(), "outside": Counter()}
    patterns = {"inside": Counter(), "outside": Counter()}
    for d in decisions:
        zone = "inside" if inside_reach(d["table"], d.get("trade_type")) else "outside"
        right = d["written"] == d["clean"]
        o = d["outcome"]
        if o == "applied":
            out[zone]["applied_right" if right else "applied_wrong_not_seen"] += 1
        elif o == "vetoed":
            out[zone]["vetoed_wrong_prevented" if not right else "vetoed_right_wrongly"] += 1
        else:
            out[zone]["strict_review_wrong" if not right else "strict_review_right"] += 1
        if not right:
            patterns[zone][classify_wrong_repair(d["before"], d["written"], d["clean"], d["table"], d["real_ids"])] += 1
    return {z: {"counts": dict(out[z]), "wrong_by_pattern": {k: patterns[z].get(k, 0) for k in PATTERNS}} for z in out}


# ------------------------------------------------------------------------------------------------------------ deal ids
def score_deal_ids(derived: list, conflicts: list, proposals: list) -> dict:
    """derived: [(written, true deal)]. conflicts: [{own, linked, true, planted_wrong_deal, link_right}] for established-id
    conflicts
        flagged and left unchanged. proposals: [(proposed, true deal)] for REVIEW-link proposals. A conflict is classified by the
        truth:
          own_id_right_link_wrong       the row's own established id is the true deal and the LINK was wrong (the linked record is
          another deal's)
          own_id_right_source_damaged   the own id is the true deal and the link is RIGHT: the linked record's own deal id is
          damaged (it collided
                                        with another established deal). Added after the smoke run: the first label could not tell
                                        the two apart.
          own_id_right_link_unknown     the own id is right and the linked source could not be checked
          planted_wrong_deal            the row is a planted wrong-deal invoice (its own id is the wrong one, by design) and the
          link says the truth
          own_id_damaged_link_right     the own id is not the true deal (damaged, collided with another deal) and the link says
          the
          true deal
          both_differ_from_truth        neither the own id nor the link is the true deal"""
    c: Counter = Counter()
    for x in conflicts:
        if x["own"] == x["true"]:
            lr = x.get("link_right")
            c[
                "own_id_right_source_damaged"
                if lr
                else ("own_id_right_link_wrong" if lr is False else "own_id_right_link_unknown")
            ] += 1
        elif x["linked"] == x["true"]:
            c["planted_wrong_deal" if x.get("planted_wrong_deal") else "own_id_damaged_link_right"] += 1
        else:
            c["both_differ_from_truth"] += 1
    right = sum(1 for w, t in derived if w == t)
    pr = sum(1 for w, t in proposals if w == t)
    return {
        "derived": {"n": len(derived), "right": right, "rate": _rate(right, len(derived))},
        "conflicts_flagged": {"n": len(conflicts), "by_truth": dict(c)},
        "review_proposals": {"n": len(proposals), "right": pr, "rate": _rate(pr, len(proposals))},
    }


# ------------------------------------------------------------------------------------------------------------ names
def name_repetition(items: list) -> dict:
    """items: [(day, unresolved string)] of the names review queue. How often does the same string come back on another day?"""
    days: dict = defaultdict(set)
    n: Counter = Counter()
    for d, s in items:
        days[s].add(d)
        n[s] += 1
    repeat = [s for s, ds in days.items() if len(ds) >= 2]
    return {
        "items": len(items),
        "distinct_strings": len(days),
        "strings_on_two_or_more_days": len(repeat),
        "items_of_those_strings": sum(n[s] for s in repeat),
        "share_of_items": _rate(sum(n[s] for s in repeat), len(items)),
    }


# ------------------------------------------------------------------------------------------------------------ scan-only rows
def scan_only_link_coverage(truth: "Truth") -> dict:
    """Do the link truth and the structured files cover the rows that exist ONLY as a scan (a withheld invoice or bank advice)?
    A scan-only row has no row in
        the CSV files (its location is a scan file), so a linker that reads the files cannot see it: the share of true link pairs
        that involve one is the
        CEILING on the reconciliation uplift that extracting the scans could give (Phase 4 does the extraction; nothing here
        links a
        scan)."""
    scan = {u for u, loc in truth.loc.items() if "scan" in loc}
    members = set(truth.links["uid"]) if len(truth.links) else set()
    pairs = link_pairs(truth.links)
    out: dict = {
        "scan_only_rows": len(scan),
        "by_table": dict(Counter(u.split("|")[0] for u in scan)),
        "with_link_members": len(scan & members),
        "true_pairs_all_types": len(pairs),
    }
    if len(pairs):
        involve = pairs[pairs["uid_a"].isin(scan) | pairs["uid_b"].isin(scan)]
        other = [b if a in scan else a for a, b in zip(involve["uid_a"], involve["uid_b"])]
        out["pairs_involving_a_scan_only_row"] = len(involve)
        out["share_of_true_pairs"] = _rate(len(involve), len(pairs))
        out["counterpart_is_in_the_structured_files"] = sum(1 for u in other if u not in scan and truth.sid(u))
        out["by_link_type"] = {
            t: {"pairs": int((pairs["link_type"] == t).sum()), "involving_a_scan": int((involve["link_type"] == t).sum())}
            for t in sorted(set(pairs["link_type"]))
        }
    return out

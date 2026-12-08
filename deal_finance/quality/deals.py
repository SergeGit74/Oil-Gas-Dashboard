"""S3b: resolve deal ids that are blank or wrong. A deal id is repaired only if the row fits the candidate deal's PROFILE.

A deal's profile is built from rows whose deal id is established (seen in at least `established_min_rows` rows): its parties
(counterparties and vendors), commodity, lot quantities, vessels and terminals, and a date window. A row votes for a candidate
deal on each
field where it agrees with that profile, and a row that shares its record id (its trade id, invoice number or voyage id) with
other rows adds
the deal those siblings agree on. A repair needs `min_fields_agree` fields, a margin over the runner-up, and, for a wrong id, an
established deal within `deal_edit_distance_max` edits. Numbers that are merely adjacent to an existing deal (a new deal
numbered next to its
neighbour) are not evidence: the profile has to agree. A genuinely new deal (a non-established id carried by rows in more than
one table, or
by several consistent rows) is left alone and not queued. Bank movements and the other ERP rows need linked amounts, so they
wait for linkage.
"""

from __future__ import annotations

import datetime as dt
from collections import Counter, defaultdict

from rapidfuzz.distance import Levenshtein

from deal_finance.quality.ledger import Ledger
from deal_finance.quality.review import ReviewQueue

TABLES = ("ctrm_etrm_trades", "invoice_settlement", "terminal_events")
DEFERRED = ("erp_accounting", "bank_statements")
SIBLING_ID = {"ctrm_etrm_trades": "trade_id", "invoice_settlement": "invoice_no", "terminal_events": "voyage_id"}


def _date(v):
    if v is None or v != v:
        return None
    return v.date() if isinstance(v, dt.datetime) else v


def row_facts(table: str, r) -> dict:
    """The comparable facts of a row, as {field: value}; a missing value is omitted."""
    if table == "ctrm_etrm_trades":
        f = {
            "party": r["counterparty"],
            "commodity": r["commodity"],
            "quantity": r["quantity_mt"],
            "date": _date(r["trade_date"]),
        }
    elif table == "invoice_settlement":
        f = {"party": r["vendor"], "date": _date(r["invoice_date"])}
        if r["unit"] == "MT":
            f["quantity"] = r["quantity"]
    else:
        ts = r["event_time"]
        f = {"vessel": r["vessel"], "terminal": r["terminal"], "quantity": r["quantity_mt"], "date": _date(ts)}
    return {k: v for k, v in f.items() if v is not None and v == v and v != ""}


class Profiles:
    """Deal profiles. Full mode: built from every row in `std`. Daily mode (`state` and `day` given): the history comes from
    the per-deal state table (rows recorded before `day`) and only the rows recorded ON `day` are read from `std`, so a deal
    older than the loaded window keeps its profile."""

    def __init__(self, std: dict, cfg: dict, state=None, day=None):
        self.cfg = cfg
        total = Counter()
        tables_of = defaultdict(set)
        facts = defaultdict(lambda: defaultdict(Counter))
        daily = state is not None and day is not None
        if daily:
            from deal_finance.quality.state import apply_state

            apply_state(state[state["day"] < day], total, tables_of, facts)
        for t, df in std.items():
            if "deal_id" not in df.columns or df.empty:
                continue
            sub = df[df["dq_use"] & (df["deal_id"] != "")]
            if daily:
                sub = sub[sub["recorded_at"] == day]
            for d in sub["deal_id"]:
                total[d] += 1
                tables_of[d].add(t)
            if t in TABLES:
                for _, r in sub.iterrows():
                    for k, v in row_facts(t, r).items():
                        facts[r["deal_id"]][k][v] += 1
        self.total, self.tables_of = total, tables_of
        self.established = {d for d, n in total.items() if n >= cfg["ids"]["established_min_rows"]}
        self.p = {d: facts[d] for d in self.established if d in facts}

    def _window(self, deal: str, drop=None):
        days = sorted((self.p[deal].get("date") or Counter()).elements()) if deal in self.p else []
        if drop is not None and drop in days:
            days.remove(drop)
        if not days:
            return None
        return days[0] - dt.timedelta(days=1), days[-1] + dt.timedelta(days=self.cfg["deals"]["window_days"])

    def agree(self, deal: str, facts: dict, own: bool = False) -> tuple:
        """(number of fields that agree, number of fields compared). Date agrees if inside the deal's window.
        own=True: the row is itself part of this deal's profile, so its own contribution is removed (leave-one-out): a wrong row
        that carries an established id must not vote for that id."""
        prof = self.p.get(deal)
        if not prof:
            return 0, len(facts)
        n = 0
        for k, v in facts.items():
            if k == "date":
                w = self._window(deal, v if own else None)
                n += bool(w and w[0] <= v <= w[1])
            elif k in prof:
                n += prof[k].get(v, 0) - (1 if own else 0) > 0
        return n, len(facts)


def resolve_deals(std: dict, cfg: dict, ledger: Ledger, queue: ReviewQueue, state=None, day=None) -> dict:
    dc, ic = cfg["deals"], cfg["ids"]
    prof = Profiles(std, cfg, state, day)
    counts = Counter()
    est = sorted(prof.established)
    for table in TABLES:
        df = std[table]
        sib = SIBLING_ID[table]
        sib_deals = defaultdict(Counter)
        for idx in df.index[df["dq_use"]]:
            if df.at[idx, "deal_id"] in prof.established and df.at[idx, sib]:
                sib_deals[df.at[idx, sib]][df.at[idx, "deal_id"]] += 1
        for idx in df.index[df["dq_use"]]:
            cur = df.at[idx, "deal_id"]
            facts = row_facts(table, df.loc[idx])
            if cur in prof.established:
                a, n = prof.agree(cur, facts, own=True)
                if n < dc["min_fields_agree"] or a > dc["suspicious_max_agree"]:
                    continue  # fits its deal (or too little to judge)
                # established but the profile disagrees: a collision with another deal
                cands = est
                reason = "an established deal id whose profile does not fit the row"
            elif cur == "":
                cands, reason = est, "blank deal id"
            else:
                near = [d for d in est if Levenshtein.distance(cur, d) <= ic["deal_edit_distance_max"]]
                tables_seen = prof.tables_of.get(cur, set())
                a_near = max((prof.agree(d, facts)[0] for d in near), default=0)
                if (len(tables_seen) >= 2 or prof.total.get(cur, 0) >= 2) and a_near < dc["min_fields_agree"]:
                    # a consistent id that is simply new, however close its number
                    counts["new_deal_left_alone"] += 1
                    continue
                cands, reason = near, "deal id not established and close to an established one"
            scored = []
            votes = sib_deals.get(df.at[idx, sib]) if df.at[idx, sib] else None
            top_sib = votes.most_common(1)[0][0] if votes else None
            for d in cands:
                a, _ = prof.agree(d, facts, own=(d == cur))
                scored.append((a + (1 if d == top_sib else 0), d))
            scored.sort(key=lambda t: (-t[0], t[1]))
            sid, rk = df.at[idx, "source_id"], df.at[idx, "row_key"]
            ev = {"reason": reason, "top": [{"deal": d, "fields": s} for s, d in scored[:3]], "fields_compared": len(facts)}
            conflict = cur in prof.established  # a valid, established id that the row does not fit
            if conflict and scored and scored[0][0] >= dc["min_fields_agree"] and scored[0][1] != cur:
                # NEVER repaired: a row booked on one deal that fits another is exactly what a cost-reallocation anomaly looks
                # like
                # (docs/VERIFICATION_LOG.md row 20). It is flagged for a person with the better-fitting deal as the proposal.
                ledger.add(
                    table,
                    sid,
                    rk,
                    "deal_id",
                    cur,
                    cur,
                    "flag",
                    "deals.conflict",
                    scored[0][0] / (len(facts) + 1),
                    {**ev, "proposed": scored[0][1]},
                )
                queue.add(
                    "deal",
                    table,
                    sid,
                    "deal_id",
                    cur,
                    scored[0][1],
                    "booked on an established deal but the row fits another deal's profile: a wrong id or a reallocation",
                    scored[0][0] / (len(facts) + 1),
                    0.0,
                    ev,
                )
                counts["conflict_flagged"] += 1
            elif (
                scored
                and scored[0][0] >= dc["min_fields_agree"]
                and (len(scored) == 1 or scored[0][0] - scored[1][0] >= dc["margin_fields"])
                and scored[0][1] != cur
            ):
                best = scored[0][1]
                conf = scored[0][0] / (len(facts) + 1)
                ledger.add(table, sid, rk, "deal_id", cur, best, "derive" if cur == "" else "repair", "deals.profile", conf, ev)
                df.at[idx, "deal_id"] = best
                counts["derived" if cur == "" else "repaired"] += 1
            elif cur == "" or cur not in prof.established or conflict:
                ledger.add(
                    table,
                    sid,
                    rk,
                    "deal_id",
                    cur,
                    cur,
                    "flag",
                    "deals.unresolved",
                    0.0,
                    {**ev, "proposed": scored[0][1] if scored and scored[0][0] >= dc["min_fields_agree"] - 1 else ""},
                )
                queue.add("deal", table, sid, "deal_id", cur, "", reason + "; the profile does not settle it", 0.0, 0.0, ev)
                counts["queued"] += 1
    for table in DEFERRED:
        df = std[table]
        for idx in df.index[df["dq_use"] & ~df["deal_id"].isin(prof.established)]:
            ledger.add(
                table,
                df.at[idx, "source_id"],
                df.at[idx, "row_key"],
                "deal_id",
                df.at[idx, "deal_id"],
                df.at[idx, "deal_id"],
                "flag",
                "deals.deferred",
                0.0,
                {"note": "needs linked amounts (the linkage stage)"},
            )
            counts["deferred_to_linkage"] += 1
    return dict(counts)

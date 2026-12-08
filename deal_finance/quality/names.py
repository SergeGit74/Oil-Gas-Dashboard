"""S4: match names to a master list. Accept only on a high score with a clear margin; otherwise queue, or say "not in the master".

A name that is not in the master list is never forced onto the nearest one: it stays as written, is flagged, and is queued as a
possible
new party. The master list is `config/vocabulary.yaml` (the generator's invented names): a real master would be messier and
incomplete.
Scores are rapidfuzz `ratio` (0 to 100) between normalised names (lower case, punctuation and legal suffixes removed).
"""

from __future__ import annotations

from dataclasses import dataclass

from rapidfuzz import fuzz, process

from deal_finance.quality.ledger import Ledger
from deal_finance.quality.review import ReviewQueue
from deal_finance.schemas.names import load_vocabulary, normalize_name

NAME_COLUMNS = {
    "ctrm_etrm_trades": ["counterparty"],
    "erp_accounting": ["vendor_customer"],
    "invoice_settlement": ["vendor"],
    "bank_statements": ["counterparty"],
}


def norm(name: str) -> str:
    return " ".join(normalize_name(name))


def master_names() -> list:
    v = load_vocabulary()
    return list(v["counterparties"]) + list(v["vendors"])


@dataclass
class Match:
    status: str  # exact, accepted, review, not_in_master
    best: str | None
    best_score: float
    runner_up: str | None
    runner_score: float
    margin: float


class Matcher:
    def __init__(self, master: list, cfg: dict):
        self.cfg = cfg["names"]
        self.master = list(master)
        self.keys = [norm(m) for m in self.master]
        self._cache: dict = {}

    def match(self, text: str) -> Match:
        if text in self._cache:
            return self._cache[text]
        n = norm(text)
        scored = process.extract(n, self.keys, scorer=fuzz.ratio, limit=2)
        best_i, best = scored[0][2], scored[0][1]
        run_i, run = (scored[1][2], scored[1][1]) if len(scored) > 1 else (None, 0.0)
        margin = best - run
        if text in self.master:
            status = "exact"
        elif best >= self.cfg["accept_score"] and margin >= self.cfg["accept_margin"]:
            status = "accepted"
        elif best >= self.cfg["review_floor"]:
            status = "review"
        else:
            status = "not_in_master"
        m = Match(
            status, self.master[best_i], float(best), None if run_i is None else self.master[run_i], float(run), float(margin)
        )
        self._cache[text] = m
        return m


def match_names(std: dict, cfg: dict, ledger: Ledger, queue: ReviewQueue, master: list | None = None) -> dict:
    """Apply the matcher to every name column. Accepted matches are written (ledger row); review and not-in-master are kept and
    queued.
        Returns counts by status."""
    matcher = Matcher(master if master is not None else master_names(), cfg)
    counts = {"exact": 0, "accepted": 0, "review": 0, "not_in_master": 0}
    for table, cols in NAME_COLUMNS.items():
        df = std[table]
        for col in cols:
            for idx in df.index:
                text = df.at[idx, col]
                if not text:
                    continue
                m = matcher.match(text)
                counts[m.status] += 1
                if m.status == "exact":
                    continue
                ev = {
                    "best": m.best,
                    "score": m.best_score,
                    "runner_up": m.runner_up,
                    "runner_score": m.runner_score,
                    "margin": m.margin,
                }
                sid, rk = df.at[idx, "source_id"], df.at[idx, "row_key"]
                if m.status == "accepted":
                    ledger.add(table, sid, rk, col, text, m.best, "repair", "names.master", min(1.0, m.best_score / 100), ev)
                    df.at[idx, col] = m.best
                else:
                    rule = "names.review" if m.status == "review" else "names.not_in_master"
                    ledger.add(
                        table,
                        sid,
                        rk,
                        col,
                        text,
                        text,
                        "flag",
                        rule,
                        m.best_score / 100,
                        {**ev, "proposed": m.best if m.status == "review" else ""},
                    )
                    queue.add(
                        "name" if m.status == "review" else "new_party",
                        table,
                        sid,
                        col,
                        text,
                        m.best if m.status == "review" else "",
                        "close to more than one master name or below the accept score"
                        if m.status == "review"
                        else "not close enough to any master name",
                        m.best_score / 100,
                        0.0,
                        ev,
                    )
    return counts

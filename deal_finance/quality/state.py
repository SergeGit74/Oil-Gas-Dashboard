"""The per-deal state table: what the deal-profile stage needs to remember about a deal's whole life when a daily run only loads a
bounded history window.

A long Parquet table in the registry, one row per (deal, day, table, field, value) with a count `n`. Day `D`'s rows are written
from the
rows recorded on `D`, using their FINAL standardised values, so the table is built only from standardised data and the ledger
(rows
whose deal id the ledger flagged as conflicting or unresolved are left out). It never reads the truth or the generator.

Idempotent: updating day `D` first removes every row of day `D`, so running a day twice gives the same table. Rebuilding from
the full
history is the same function applied to each day, so a rebuilt table equals the daily-updated one (tested).
"""

from __future__ import annotations

import datetime as dt
from collections import Counter
from pathlib import Path

import pandas as pd

from deal_finance.quality.deals import TABLES, row_facts

STATE_FILE = "deal_state.parquet"
COLUMNS = ["deal_id", "day", "table", "field", "value", "n"]
DEAL_FLAG_RULES = ("deals.conflict", "deals.unresolved", "deals.deferred")


def _enc(v) -> str:
    if isinstance(v, dt.datetime):
        v = v.date()
    return (
        v.isoformat()
        if isinstance(v, dt.date)
        else str(float(v))
        if isinstance(v, (int, float)) and not isinstance(v, bool)
        else str(v)
    )


def _dec(field: str, text: str):
    if field == "date":
        return dt.date.fromisoformat(text)
    if field == "quantity":
        return float(text)
    return text


def flagged_deal_cells(ledger) -> set:
    """(table, source_id) of rows whose deal id the ledger flagged: they do not feed profiles."""
    return {(r["table"], r["source_id"]) for r in ledger.rows if r["rule"] in DEAL_FLAG_RULES}


def contributions(std: dict, day: dt.date, flagged: set | frozenset = frozenset()) -> pd.DataFrame:
    """The state rows that day `day`'s rows add, from final standardised values."""
    n = Counter()
    for t, df in std.items():
        if "deal_id" not in df.columns or df.empty:
            continue
        sub = df[(df["recorded_at"] == day) & df["dq_use"] & (df["deal_id"] != "")]
        for _, r in sub.iterrows():
            if (t, r["source_id"]) in flagged:
                continue
            n[(r["deal_id"], t, "rows", "")] += 1
            if t in TABLES:
                for k, v in row_facts(t, r).items():
                    n[(r["deal_id"], t, k, _enc(v))] += 1
    recs = [{"deal_id": d, "day": day, "table": t, "field": f, "value": v, "n": c} for (d, t, f, v), c in sorted(n.items())]
    return pd.DataFrame(recs, columns=COLUMNS)


def empty_state() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "deal_id": pd.Series(dtype=str),
            "day": pd.Series(dtype=object),
            "table": pd.Series(dtype=str),
            "field": pd.Series(dtype=str),
            "value": pd.Series(dtype=str),
            "n": pd.Series(dtype="int64"),
        }
    )


def load_state(path) -> pd.DataFrame:
    p = Path(path)
    if not p.exists():
        return empty_state()
    df = pd.read_parquet(p)
    df["day"] = df["day"].map(
        lambda x: x if isinstance(x, dt.date) and not isinstance(x, dt.datetime) else pd.Timestamp(x).date()
    )
    return df


def _sorted(df: pd.DataFrame) -> pd.DataFrame:
    return df.sort_values(["day", "deal_id", "table", "field", "value"], kind="stable").reset_index(drop=True)


def merge_day(state: pd.DataFrame, day: dt.date, new_rows: pd.DataFrame) -> pd.DataFrame:
    """The state with day `day` replaced by `new_rows` (idempotent)."""
    keep = state[state["day"] != day]
    return _sorted(pd.concat([keep, new_rows], ignore_index=True)) if len(new_rows) or len(keep) else empty_state()


def update_state(path, std: dict, day: dt.date, flagged: set | frozenset = frozenset()) -> pd.DataFrame:
    """Apply day `day` to the table at `path` and write it back atomically."""
    state = merge_day(load_state(path), day, contributions(std, day, flagged))
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    state.to_parquet(tmp, engine="pyarrow", index=False)
    tmp.replace(p)
    return state


def rebuild_state(std: dict, days, flagged: set | frozenset = frozenset()) -> pd.DataFrame:
    """The table built from scratch: the same per-day function over every day."""
    state = empty_state()
    for d in sorted(days):
        state = merge_day(state, d, contributions(std, d, flagged))
    return state


def apply_state(state: pd.DataFrame, total: Counter, tables_of: dict, facts: dict) -> None:
    """Add a state table's counts to the accumulators `Profiles` uses (row totals, tables seen, facts by deal, field, value)."""
    for r in state.itertuples(index=False):
        if r.field == "rows":
            total[r.deal_id] += int(r.n)
            tables_of[r.deal_id].add(r.table)
        else:
            facts[r.deal_id][r.field][_dec(r.field, r.value)] += int(r.n)

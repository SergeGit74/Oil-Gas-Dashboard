"""Canonical, as-of views over the CLEANED tables (std_*.parquet written by the quality run). SQL lives in pnl/sql/*.sql and
runs in DuckDB over pandas
frames; nothing here reads the truth stores or the raw layer, and every view is filtered by `recorded_at <= T` (a plain date
means the end of that day)."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import duckdb
import pandas as pd

from deal_finance.pnl import erp_pairing
from deal_finance.settings import load_yaml

SQL_DIR = Path(__file__).resolve().parent / "sql"
STATUS_RANK = {"Provisional": 0, "Confirmed": 1, "Amended": 2, "Settled": 3}
SERVICE_LINE = {
    "Freight": "freight",
    "Storage": "storage",
    "Inspection": "inspection",
    "Agency": "agency",
    "Demurrage": "demurrage",
}
FILES = {
    "trades": "ctrm_etrm_trades",
    "erp": "erp_accounting",
    "invoices": "invoice_settlement",
    "bank": "bank_statements",
    "terminal": "terminal_events",
}


def read_sql(name: str) -> str:
    return (SQL_DIR / f"{name}.sql").read_text(encoding="utf-8")


def _day(x):
    return x if isinstance(x, dt.date) and not isinstance(x, dt.datetime) else pd.Timestamp(x).date()


def load_clean(clean_dir) -> dict:
    """The standardised tables of one quality run: {'trades', 'erp', 'invoices', 'bank', 'terminal'} plus 'links' and 'unlinked'
    when present."""
    d = Path(clean_dir)
    out = {k: pd.read_parquet(d / f"std_{v}.parquet") for k, v in FILES.items()}
    out["trades"]["status_rank"] = out["trades"]["status"].map(STATUS_RANK).fillna(0).astype(int)
    for k, col in (
        ("trades", "recorded_at"),
        ("erp", "recorded_at"),
        ("invoices", "recorded_at"),
        ("bank", "recorded_at"),
        ("terminal", "recorded_at"),
    ):
        out[k][col] = out[k][col].map(_day)
    out["quarantined"] = quarantine(out)
    out["trades"], out["trade_rows_deal_changed"] = modal_line_deal(out["trades"])
    for name in ("links", "unlinked"):
        p = d / f"dq_{name}.parquet"
        out[name] = pd.read_parquet(p) if p.exists() else pd.DataFrame()
    return out


def quarantine(frames: dict) -> pd.DataFrame:
    """Rows whose value is beyond the configured physical limits (config pnl.yaml canonical.plausibility).
    They get dq_use False so no view uses them, and are returned as exceptions (table, source id, field, value, limit):
    never silently used, never silently dropped."""
    lim = load_yaml("pnl.yaml")["canonical"]["plausibility"]
    rows = []
    checks = (("trades", "quantity_mt", lim["max_trade_quantity_mt"]), ("trades", "price_usd_mt", lim["max_trade_price_usd_mt"]),
              ("erp", "amount", lim["max_amount_usd"]), ("invoices", "amount_usd", lim["max_amount_usd"]))
    for table, col, limit in checks:
        df = frames[table]
        bad = df[df["dq_use"] & (df[col].astype(float) > limit)]
        for r in bad.itertuples(index=False):
            rows.append((table, r.source_id, col, float(getattr(r, col)), float(limit)))
        df.loc[bad.index, "dq_use"] = False
    return pd.DataFrame(rows, columns=["table", "source_id", "field", "value", "limit"])


def modal_line_deal(trades: pd.DataFrame) -> tuple:
    """One deal id per trade line: the most common non-blank id over the line's usable versions (ties: the earliest version).
    Returns the frame with
        `deal_id_raw` kept and the number of ROWS whose deal id changed (reported, never silent; config pnl.yaml
        canonical.trade_line_deal)."""
    t = trades.copy()
    t["deal_id_raw"] = t["deal_id"]
    use = t[t["dq_use"] & (t["deal_id"].astype(str) != "")].sort_values(["recorded_at", "source_id"])

    def decided(s):
        vc = s.value_counts()
        top = set(vc[vc == vc.max()].index)
        return next(v for v in s if v in top) if len(top) == 1 else None

    m = use.groupby("trade_line_key")["deal_id"].agg(decided)
    # a tie is broken by the siblings: the candidate deal with most OTHER decided lines of the same trade date and counterparty
    # (then the earliest version)
    sib = use[use["trade_line_key"].isin(m.dropna().index)].assign(d=lambda x: x["trade_line_key"].map(m))
    support = sib.drop_duplicates("trade_line_key").groupby(["trade_date", "counterparty", "d"]).size()
    for key in m[m.isna()].index:
        rows = use[use["trade_line_key"] == key]
        cands = list(dict.fromkeys(rows["deal_id"]))  # in order of first appearance = earliest first
        first = rows.iloc[0]
        score = {d: support.get((first["trade_date"], first["counterparty"], d), 0) for d in cands}
        m[key] = max(cands, key=lambda d: (score[d], -cands.index(d)))
    t["deal_id"] = t["trade_line_key"].map(m).fillna(t["deal_id"])
    return t, int((t["deal_id"] != t["deal_id_raw"]).sum())


class Canonical:
    """DuckDB connection over the cleaned frames. `as_of(T)` returns the latest-version frames for T; `first(T)` the entry
    (first-recorded) versions."""

    def __init__(self, frames: dict):
        self.frames = frames
        self.con = duckdb.connect()
        for k in FILES:
            self.con.register(k, frames[k])

    def _q(self, name: str, T) -> pd.DataFrame:
        return self.con.execute(read_sql(name), [_day(T)]).df()

    def as_of(self, T) -> dict:
        erp = self._q("erp_unique_content" if erp_pairing.enabled() else "erp_unique", T)
        return {"trades": self._q("latest_trades", T), "invoices": self._q("latest_invoices", T), "erp": erp}

    def first(self, T) -> dict:
        return {"trades": self._q("first_trades", T), "invoices": self._q("first_invoices", T)}

    def erp_repeats(self, T) -> int:
        """Rows dropped because a document number repeats (reported, never silent)."""
        e = self.frames["erp"]
        e = e[e["dq_use"] & (e["recorded_at"] <= _day(T))]
        return int(len(e) - e["document_no"].nunique())

"""Builders for the data-quality tests (a uniquely named module)."""
import datetime as dt

import pandas as pd

from deal_finance.quality.ledger import Ledger
from deal_finance.quality.review import ReviewQueue
from deal_finance.quality.rules import Ctx
from deal_finance.quality.run import quality_config
from deal_finance.quality.standardise import standardise_table
from deal_finance.schemas.sources import SOURCE_CONTRACTS

CFG = quality_config()
DAY = dt.date(2026, 9, 10)


def raw_frame(table: str, rows: list, drop: dt.date = DAY) -> pd.DataFrame:
    """Raw string rows -> a raw frame with lineage; missing columns are blank."""
    cols = list(SOURCE_CONTRACTS[table].column_names)
    recs = []
    for n, r in enumerate(rows, start=1):
        rec = {c: str(r.get(c, "")) for c in cols}
        sid = f"{drop.isoformat()}/{table}.csv:{n}"
        rec.update({"source_system": table, "source_filename": f"baseline/{drop.isoformat()}/{table}.csv", "source_row": n,
                    "source_id": sid, "row_key": f"k{n:04d}", "recorded_at": drop, "drop_kind": "baseline",
                    "ingested_at": "x", "is_synthetic": True})
        recs.append(rec)
    lineage = ["source_system", "source_filename", "source_row", "source_id", "row_key", "recorded_at", "drop_kind", "ingested_at",
               "is_synthetic"]
    return pd.DataFrame(recs, columns=cols + lineage)


def s1(table: str, rows: list, cfg=None):
    """Run S1 on rows: returns (std frame, ledger, queue)."""
    ledger, queue = Ledger("t"), ReviewQueue("t")
    return standardise_table(table, raw_frame(table, rows), cfg or CFG, ledger, queue), ledger, queue


def ctx_for(tables: dict, cfg=None):
    """tables: {name: rows}. Returns (Ctx, ledger, queue) with S1 already run on every table."""
    cfg = cfg or CFG
    ledger, queue = Ledger("t"), ReviewQueue("t")
    std = {t: standardise_table(t, raw_frame(t, rows), cfg, ledger, queue) for t, rows in tables.items()}
    for t in SOURCE_CONTRACTS:
        if t not in std:
            std[t] = standardise_table(t, raw_frame(t, []), cfg, ledger, queue)
    return Ctx(std, cfg, ledger, queue), ledger, queue


def rules_of(ledger: Ledger, name: str) -> list:
    return [r for r in ledger.rows if r["rule"] == name]


def std_for(tables: dict, cfg=None):
    """S1 only, for every table: (std dict, ledger, queue). `tables` maps a table name to raw rows."""
    c, ledger, queue = ctx_for(tables, cfg)
    return c.std, ledger, queue


def raw_hashes(tables: dict) -> dict:
    """Hash of each raw frame, to prove the raw layer is not touched by a later stage."""
    return {t: int(pd.util.hash_pandas_object(raw_frame(t, rows).astype(str), index=False).sum()) for t, rows in tables.items()}

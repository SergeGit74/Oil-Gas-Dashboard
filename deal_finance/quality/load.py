"""S0: read every drop as text, with lineage. The raw layer is never modified.

A drop folder's date is the rows' recorded_at. `source_id` is `<drop date>/<file name>:<row number in the file>`; `row_key` is a
hash of it. `ingested_at` is a run parameter (not the wall clock) so a run is reproducible.
"""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
from pathlib import Path

import pandas as pd

from deal_finance.ingestion.discovery import classify_file
from deal_finance.schemas.sources import SOURCE_CONTRACTS

DROP_FOLDERS = ("history", "baseline", "batches")
LINEAGE = ("source_system", "source_filename", "source_row", "source_id", "row_key", "recorded_at", "drop_kind", "ingested_at",
           "is_synthetic")


def list_drops(root, days: tuple | None = None) -> list:
    """[(date, kind, folder)] oldest first: history, baseline and batch drops under the synth folder.
    `days=(first, last)` keeps only the drops dated within that closed range (a bounded window)."""
    out = []
    for name in DROP_FOLDERS:
        base = Path(root) / name
        if base.is_dir():
            for d in sorted(p for p in base.iterdir() if p.is_dir()):
                kind = {"history": "history", "baseline": "baseline", "batches": "batch"}[name]
                out.append((dt.date.fromisoformat(d.name), kind, d))
    if days is not None:
        out = [t for t in out if days[0] <= t[0] <= days[1]]
    return sorted(out, key=lambda t: t[0])


def raw_checksum(root, days: tuple | None = None) -> str:
    """One hash over every raw file (CSVs and scans) under the drop folders: equal before and after a run proves
    nothing was touched."""
    h = hashlib.sha256()
    for _, _, folder in list_drops(root, days):
        for p in sorted(x for x in folder.rglob("*") if x.is_file()):
            h.update(p.relative_to(root).as_posix().encode())
            h.update(p.read_bytes())
    return h.hexdigest()


def load_raw(root, ingested_at: str, days: tuple | None = None) -> dict:
    """{table: DataFrame of strings + lineage columns}, rows in drop order then file order. `days=(first, last)` loads only
    the drops in that range (the history window plus the day, in a daily run)."""
    rows = {t: [] for t in SOURCE_CONTRACTS}
    for day, kind, folder in list_drops(root, days):
        for path in sorted(folder.glob("*.csv")):
            table = classify_file(path.name)
            if table is None:
                raise ValueError(f"unclassified file in a drop: {path}")
            with open(path, newline="", encoding="utf-8") as f:
                reader = csv.reader(f)
                header = next(reader)
                for n, rec in enumerate(reader, start=1):
                    row = dict(zip(header, rec))
                    sid = f"{day.isoformat()}/{path.name}:{n}"
                    row.update({"source_system": table, "source_filename": f"{folder.parent.name}/{day.isoformat()}/{path.name}",
                                "source_row": n, "source_id": sid, "row_key": hashlib.sha1(sid.encode()).hexdigest()[:16],
                                "recorded_at": day, "drop_kind": kind, "ingested_at": ingested_at, "is_synthetic": True})
                    rows[table].append(row)
    out = {}
    for table, recs in rows.items():
        cols = list(SOURCE_CONTRACTS[table].column_names) + list(LINEAGE)
        df = pd.DataFrame(recs, columns=cols)
        for c in SOURCE_CONTRACTS[table].column_names:
            df[c] = df[c].fillna("").astype(str) if len(df) else df[c]
        out[table] = df
    return out

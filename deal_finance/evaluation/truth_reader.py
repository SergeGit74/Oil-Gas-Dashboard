"""The only reader of the synthetic truth stores. Evaluation code (scoring cleaning, matching, forecasts, detectors) uses
this; nothing that cleans, matches, forecasts or detects may import it."""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq


def _days(base: Path, days=None) -> list:
    all_days = sorted(p.name for p in Path(base).iterdir() if p.is_dir()) if Path(base).is_dir() else []
    return [d for d in all_days if days is None or d in days]


def _concat(base, name, days=None) -> pd.DataFrame:
    frames = [pq.read_table(Path(base) / d / name).to_pandas() for d in _days(base, days) if (Path(base) / d / name).exists()]
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def read_mess_truth(base, days=None) -> pd.DataFrame:
    return _concat(base, "mess_truth.parquet", days)


def read_anomalies(base, days=None) -> pd.DataFrame:
    return _concat(base, "anomalies.parquet", days)


def read_scans(base, days=None) -> pd.DataFrame:
    return _concat(base, "scans.parquet", days)


def read_links(base, days=None) -> pd.DataFrame:
    """Link truth: one row per member of a linked record (link_id, link_type, uid, table, role, share, deal_id)."""
    return _concat(base, "links.parquet", days)


def read_clean(base, table: str, days=None) -> pd.DataFrame:
    return _concat(base, f"clean_{table}.parquet", days)


def read_facts(base, days=None) -> list:
    out = []
    for d in _days(base, days):
        f = Path(base) / d / "facts.json"
        if f.exists():
            out.extend(json.loads(f.read_text(encoding="utf-8")))
    return out


def read_locations(base, days=None) -> dict:
    """uid of a clean row -> {file, row} in the structured files or {scan} for a withheld record."""
    out = {}
    for d in _days(base, days):
        f = Path(base) / d / "locations.json"
        if f.exists():
            out.update(json.loads(f.read_text(encoding="utf-8")))
    return out


def read_global(base, name: str):
    return json.loads((Path(base) / f"{name}.json").read_text(encoding="utf-8"))

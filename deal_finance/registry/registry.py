"""Small registries kept as Parquet files in the finance output folder (not in the shared dashboard database).

Written by the scheduler side; read with pandas + pyarrow only, so the dashboard needs no DuckDB. Writes are atomic
(temporary file, then replace) and keyed, so repeating a write for the same key replaces the row instead of adding one.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from deal_finance.settings import registry_dir

SCHEMAS = {
    "finance_runs": pa.schema([
        ("run_id", pa.string()), ("desk_date", pa.string()), ("started_at", pa.string()), ("finished_at", pa.string()),
        ("status", pa.string()), ("seed", pa.int64()), ("baseline_id", pa.string()), ("config_hash", pa.string()),
        ("code_version", pa.string()), ("n_checks", pa.int64()), ("n_failed", pa.int64()), ("published", pa.bool_()),
        ("message", pa.string()),
    ]),
    "synthetic_batches": pa.schema([
        ("batch_id", pa.string()), ("batch_date", pa.string()), ("seed", pa.int64()), ("n_rows", pa.int64()),
        ("n_documents", pa.int64()), ("checksum", pa.string()), ("created_at", pa.string()),
        ("kind", pa.string()), ("events_only", pa.bool_()),
    ]),
    # the baseline is anchored once and then frozen: later changes to the configured end date are ignored
    "synthetic_baseline": pa.schema([
        ("baseline_id", pa.string()), ("baseline_start", pa.string()), ("baseline_end", pa.string()),
        ("baseline_days", pa.int64()), ("history_start", pa.string()), ("warmup_days", pa.int64()),
        ("seed", pa.int64()), ("profile", pa.string()), ("spec_fingerprint", pa.string()),
        ("anchor_mode", pa.string()), ("created_at", pa.string()), ("n_rows", pa.int64()),
    ]),
}
KEYS = {"finance_runs": ["run_id"], "synthetic_batches": ["batch_id"], "synthetic_baseline": ["baseline_id"]}
LATEST_FILE = "latest.json"


def _path(name: str, base_dir=None) -> Path:
    if name not in SCHEMAS:
        raise KeyError(f"unknown registry {name!r}")
    return Path(base_dir or registry_dir()) / f"{name}.parquet"


def read(name: str, base_dir=None) -> pd.DataFrame:
    """The registry as a DataFrame; an empty frame with the right columns when nothing was written yet."""
    path = _path(name, base_dir)
    if not path.exists():
        return SCHEMAS[name].empty_table().to_pandas()
    return pq.read_table(path).to_pandas()


def upsert(name: str, record: dict, base_dir=None) -> pd.DataFrame:
    """Insert a row or replace the row with the same key. Unknown fields are an error; missing fields become null."""
    schema = SCHEMAS[name]
    unknown = set(record) - set(schema.names)
    if unknown:
        raise ValueError(f"unknown fields for {name}: {sorted(unknown)}")
    key = KEYS[name]
    if any(record.get(k) in (None, "") for k in key):
        raise ValueError(f"{name} needs {key}")
    # existing rows come from pyarrow (nulls stay None); going through pandas 3 would turn them into NaN floats
    path = _path(name, base_dir)
    existing = pq.read_table(path).to_pylist() if path.exists() else []
    rows = [r for r in existing if any(r[k] != record[k] for k in key)]
    rows.append({f: record.get(f) for f in schema.names})
    table = pa.Table.from_pylist(rows, schema=schema)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    pq.write_table(table, tmp)
    os.replace(tmp, path)
    return table.to_pandas()


def set_latest(run_id: str, base_dir=None) -> None:
    """Move the `latest` pointer (called only after a run passed the publish gate). A JSON file, not a symlink."""
    path = Path(base_dir or registry_dir()).parent / LATEST_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"run_id": run_id}), encoding="utf-8")
    os.replace(tmp, path)


def latest_run_id(base_dir=None) -> str | None:
    path = Path(base_dir or registry_dir()).parent / LATEST_FILE
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8")).get("run_id")

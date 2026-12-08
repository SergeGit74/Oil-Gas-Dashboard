"""Read-only access to the finance outputs for the dashboard. pandas + pyarrow only: this module must never import
duckdb (tests block it). It reads the `latest` run's Parquet files and the registries; it never runs the pipeline.

SYNTHETIC DATA ONLY: anything shown from here must carry the synthetic-data banner.
"""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from deal_finance import registry
from deal_finance.settings import output_dir


def _base(base_dir) -> Path:
    return Path(base_dir) if base_dir else output_dir()


def latest_run_id(base_dir=None) -> str | None:
    return registry.latest_run_id(_base(base_dir) / "registry")


def run_dir(run_id: str, base_dir=None) -> Path:
    return _base(base_dir) / "runs" / run_id


def read_table(name: str, run_id: str | None = None, base_dir=None) -> pd.DataFrame:
    """One Parquet table of a run (default: the latest run)."""
    run_id = run_id or latest_run_id(base_dir)
    if run_id is None:
        raise FileNotFoundError("no finance run has been published yet")
    path = run_dir(run_id, base_dir) / f"{name}.parquet"
    if not path.exists():
        raise FileNotFoundError(f"table {name!r} not found in run {run_id}")
    return pd.read_parquet(path, engine="pyarrow")


def manifest(run_id: str | None = None, base_dir=None) -> dict:
    run_id = run_id or latest_run_id(base_dir)
    if run_id is None:
        raise FileNotFoundError("no finance run has been published yet")
    return json.loads((run_dir(run_id, base_dir) / "manifest.json").read_text(encoding="utf-8"))


def runs(base_dir=None) -> pd.DataFrame:
    return registry.read("finance_runs", _base(base_dir) / "registry")

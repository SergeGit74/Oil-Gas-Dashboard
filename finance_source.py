# ruff: noqa: E501
"""Where the Deal Finance page reads its data from, chosen once per page load. SYNTHETIC DATA ONLY. pandas + pyarrow only (never DuckDB).

live      the `latest` PUBLISHED run in the finance output folder (a failed or gate-failed run never moves `latest`), when not in DEMO_MODE.
snapshot  the committed folder demo/finance (or FINANCE_SNAPSHOT_DIR): meta file, Parquet tables, manifest.json, measured_results.json; every file's sha256 is checked.
none      nothing to show: the page says so.
DEMO_MODE serves the snapshot only. Nothing here writes."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

import config

ROOT = Path(__file__).resolve().parent
META = "finance_snapshot_meta.json"
RESULTS_FILE = "measured_results.json"


@dataclass(frozen=True)
class Source:
    kind: str                 # live | snapshot | none
    folder: Path | None = None
    run_id: str | None = None
    problem: str | None = None


def snapshot_dir() -> Path:
    raw = (config.get("FINANCE_SNAPSHOT_DIR", "") or "").strip()
    return Path(raw) if raw else ROOT / "demo" / "finance"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def check_snapshot(folder: Path) -> str | None:
    """None when the snapshot is usable, else a plain sentence saying what is wrong."""
    meta = Path(folder) / META
    if not meta.exists():
        return "The finance snapshot is missing (no meta file)."
    try:
        info = json.loads(meta.read_text(encoding="utf-8"))
        for name, digest in info["files"].items():
            p = Path(folder) / name
            if not p.exists():
                return f"The finance snapshot is incomplete: {name} is missing."
            if sha256(p) != digest:
                return f"The finance snapshot was changed: {name} does not match its checksum."
    except (OSError, ValueError, KeyError) as exc:
        return f"The finance snapshot cannot be read ({type(exc).__name__})."
    return None


def choose(out_dir=None) -> Source:
    if not config.DEMO_MODE:
        try:
            import finance_store
            from deal_finance.settings import output_dir

            base = Path(out_dir) if out_dir else output_dir()
            rid = finance_store.latest_run_id(base)
            if rid and (base / "runs" / rid / "manifest.json").exists():
                return Source("live", base / "runs" / rid, rid)
        except Exception:
            pass
    folder = snapshot_dir()
    problem = check_snapshot(folder)
    if problem:
        return Source("none", None, None, problem)
    meta = json.loads((folder / META).read_text(encoding="utf-8"))
    return Source("snapshot", folder, meta.get("run_id"))


def manifest(src: Source) -> dict:
    return json.loads((src.folder / "manifest.json").read_text(encoding="utf-8"))


def table(src: Source, name: str) -> pd.DataFrame:
    """One Parquet table of the run; an empty frame when the run does not have it."""
    p = src.folder / f"{name}.parquet"
    return pd.read_parquet(p, engine="pyarrow") if p.exists() else pd.DataFrame()


def pnl_snapshot(src: Source) -> pd.DataFrame:
    files = sorted(src.folder.glob("pnl_snapshot_*.parquet"))
    return pd.read_parquet(files[-1]) if files else pd.DataFrame()


def results(src: Source | None = None) -> dict:
    for p in ([src.folder / RESULTS_FILE] if src and src.folder else []) + [ROOT / "finance_views" / RESULTS_FILE]:
        if p.exists():
            return json.loads(p.read_text(encoding="utf-8"))
    return {}


def age_hours(m: dict, now=None) -> float | None:
    try:
        return ((now or datetime.now(timezone.utc)) - datetime.fromisoformat(m["finished_at"])).total_seconds() / 3600
    except (KeyError, ValueError, TypeError):
        return None

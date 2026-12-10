"""Bitemporal as-of reproduction. pnl_as_of(T, basis) uses only rows with recorded_at <= T (a plain date means the end of that
day) and is deterministic: the same T on
later, larger data gives the same table. A daily snapshot is stored as Parquet with a checksum; verify_snapshot recomputes it
and compares; leakage_check proves no
row after T entered any as-of view. SYNTHETIC."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pandas as pd

from deal_finance.pnl.canonical import Canonical, _day
from deal_finance.pnl.deal_view import deal_summary


def pnl_as_of(can: Canonical, T, fx, basis: str = "v1") -> pd.DataFrame:
    return deal_summary(can, T, fx, basis).sort_values("deal_id").reset_index(drop=True)


def checksum(df: pd.DataFrame) -> str:
    h = pd.util.hash_pandas_object(df.round(6).astype(str), index=False).values.tobytes()
    return hashlib.sha256(h).hexdigest()[:16]


def write_snapshot(can: Canonical, T, fx, basis: str, out_dir) -> dict:
    df = pnl_as_of(can, T, fx, basis)
    p = Path(out_dir) / f"pnl_snapshot_{_day(T).isoformat()}_{basis}.parquet"
    p.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(p, index=False)
    return {"path": str(p), "rows": len(df), "checksum": checksum(df), "as_of": _day(T).isoformat(), "basis": basis}


def verify_snapshot(can: Canonical, T, fx, basis: str, snapshot: dict) -> bool:
    """True when pnl_as_of(T, basis) today equals the snapshot stored when T was the latest day (the regression the brief asks
    for)."""
    now = pnl_as_of(can, T, fx, basis)
    stored = pd.read_parquet(snapshot["path"])
    return checksum(now) == snapshot["checksum"] and checksum(stored) == snapshot["checksum"]


def leakage_check(can: Canonical, T) -> dict:
    """The latest recorded_at in every as-of view; none may be after T."""
    cur, first = can.as_of(T), can.first(T)
    worst = {}
    for name, df in (
        ("trades", cur["trades"]),
        ("invoices", cur["invoices"]),
        ("erp", cur["erp"]),
        ("first_trades", first["trades"]),
        ("first_invoices", first["invoices"]),
    ):
        worst[name] = None if df.empty else _day(max(df["recorded_at"]))
    bad = {k: v for k, v in worst.items() if v is not None and v > _day(T)}
    return {"latest_recorded_at": {k: (None if v is None else str(v)) for k, v in worst.items()}, "leaks": bad}


def frames_through(frames: dict, T) -> dict:
    """The cleaned frames physically cut at T (rows recorded after T removed): what the system held on day T. Used to prove that
    pnl_as_of(T) on later, larger data equals the figure computed when T was the latest day."""
    out = dict(frames)
    for k in ("trades", "erp", "invoices", "bank", "terminal"):
        df = frames[k]
        out[k] = df[df["recorded_at"] <= _day(T)].copy() if "recorded_at" in df.columns else df
    return out

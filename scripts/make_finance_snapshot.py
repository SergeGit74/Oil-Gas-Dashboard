# ruff: noqa: E501
"""Builds the committed-style finance snapshot (default demo/finance/) from ONE published run. SYNTHETIC. Read-only on the finance output folder.

Usage: python scripts/make_finance_snapshot.py [--run-id ID] [--base outputs/finance] [--out demo/finance]
Refuses: a run that is not published (status published and the registry says published), a size over the cap, or a secret/e-mail/path scan match.
Keeps only the tables the page uses; caps the review queue (top 500 by priority) and the anomaly list (top 300 by priority and impact)."""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from deal_finance import registry  # noqa: E402
from finance_source import META, RESULTS_FILE, sha256  # noqa: E402

TABLES = ["recon_layers", "recon_to_gl_items", "forecasts", "anomalies", "review_queue", "deal_pnl_view", "open_invoices", "dq_profile", "forecast_history"]
CAP_BYTES = 5_000_000
REVIEW_TOP, ANOMALY_TOP, ANOMALY_PER_TYPE = 500, 300, 40
SCAN = [re.compile(p) for p in (r"sk-[A-Za-z0-9]{16,}", r"[\w.+-]+@[\w-]+\.[\w.-]+", r"[A-Za-z]:\\Users", r"/home/\w+", r"(?i)api[_-]?key\s*[:=]", r"(?i)password\s*[:=]")]


class SnapshotRefused(RuntimeError):
    pass


def capped_anomalies(df: pd.DataFrame) -> pd.DataFrame:
    """Up to 40 per type (by priority, then impact: the largest slips stay visible), so every anomaly type appears; the total stays within the 300 cap (the lowest-ranked rows go first)."""
    d = df.assign(_r=df["investigation_priority"].map({"High": 0, "Medium": 1, "Low": 2}).fillna(3)).sort_values(["_r", "financial_impact"], ascending=[True, False])
    cap = ANOMALY_PER_TYPE
    while True:
        out = d.groupby("anomaly_type", sort=False).head(cap)
        if len(out) <= ANOMALY_TOP or cap == 1:
            return out.head(ANOMALY_TOP).drop(columns="_r")
        cap -= 1


def scan(folder: Path) -> list:
    hits = []
    for p in sorted(folder.iterdir()):
        text = p.read_bytes().decode("utf-8", "ignore") if p.suffix == ".json" else "\n".join(map(str, pd.read_parquet(p).astype(str).to_numpy().ravel().tolist()))
        for rx in SCAN:
            if rx.search(text):
                hits.append((p.name, rx.pattern))
    return hits


def build(base: Path, out: Path, run_id: str | None = None) -> dict:
    base = Path(base)
    reg = registry.read("finance_runs", base / "registry")
    run_id = run_id or registry.latest_run_id(base / "registry")
    if not run_id:
        raise SnapshotRefused("no published run")
    row = reg[reg["run_id"] == run_id]
    if row.empty or not bool(row.iloc[0]["published"]) or row.iloc[0]["status"] != "published":
        raise SnapshotRefused(f"run {run_id} is not a published run")
    run = base / "runs" / run_id
    tmp = Path(str(out) + ".building")
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir(parents=True)
    try:
        shutil.copy(run / "manifest.json", tmp / "manifest.json")
        for snap in run.glob("pnl_snapshot_*.parquet"):
            shutil.copy(snap, tmp / snap.name)
        for t in TABLES:
            if not (run / f"{t}.parquet").exists():
                continue
            df = pd.read_parquet(run / f"{t}.parquet")
            if t == "review_queue":
                df = df.sort_values("priority", ascending=False).head(REVIEW_TOP)
                df = df.drop(columns=[c for c in ("evidence",) if c in df.columns])
            if t == "anomalies":
                df = capped_anomalies(df)
            df.to_parquet(tmp / f"{t}.parquet", index=False)
        shutil.copy(ROOT / "finance_views" / RESULTS_FILE, tmp / RESULTS_FILE)
        size = sum(p.stat().st_size for p in tmp.iterdir())
        if size > CAP_BYTES:
            raise SnapshotRefused(f"snapshot is {size} bytes, over the {CAP_BYTES} cap")
        hits = scan(tmp)
        if hits:
            raise SnapshotRefused(f"secret/e-mail/path scan matched: {hits[:3]}")
        m = json.loads((tmp / "manifest.json").read_text(encoding="utf-8"))
        meta = {"run_id": run_id, "desk_day": m["desk_day"], "code_version": m["code_version"], "config_hash": m["config_hash"], "captured_at": m.get("finished_at"),
                "synthetic": True, "bytes": size, "files": {p.name: sha256(p) for p in sorted(tmp.iterdir())}}
        (tmp / META).write_text(json.dumps(meta, indent=1), encoding="utf-8")
        if out.exists():
            shutil.rmtree(out)
        tmp.rename(out)
        return meta
    finally:
        if tmp.exists():
            shutil.rmtree(tmp, ignore_errors=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-id")
    ap.add_argument("--base", default=str(ROOT / "outputs" / "finance"))
    ap.add_argument("--out", default=str(ROOT / "demo" / "finance"))
    a = ap.parse_args(argv)
    try:
        meta = build(Path(a.base), Path(a.out), a.run_id)
    except SnapshotRefused as exc:
        print("REFUSED:", exc)
        return 1
    print(f"snapshot of run {meta['run_id']} ({meta['desk_day']}), {meta['bytes']} bytes, {len(meta['files'])} files -> {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

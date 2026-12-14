# ruff: noqa: E501
"""The run manifest: run id, code version, config hash, seed, desk day, batches, row counts, check results, per-stage timings, the gate result and the
child process facts. Written as manifest.json inside the run folder. Light module: standard library only."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path


def code_version() -> str:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            cwd=Path(__file__).resolve().parents[2],
        )
        return out.stdout.strip() or "unknown"
    except Exception:
        return "unknown"


def config_hash(*configs) -> str:
    return hashlib.sha256(json.dumps(configs, sort_keys=True, default=str).encode()).hexdigest()[:16]


class RunManifest:
    def __init__(self, run_id: str, desk_day: dt.date, seed: int, config_hash_: str, clock=time.time):
        self.clock = clock
        self.data = {
            "run_id": run_id,
            "desk_day": desk_day.isoformat(),
            "seed": int(seed),
            "config_hash": config_hash_,
            "code_version": code_version(),
            "started_at": dt.datetime.now(dt.timezone.utc).isoformat(),
            "stages": [],
            "tables": {},
            "batches": [],
            "checks": [],
            "walk": {},
            "gate": None,
            "status": "running",
            "child": {},
        }
        self._t0 = clock()

    @contextmanager
    def stage(self, name: str, rows_in: int | None = None):
        rec = {
            "stage": name,
            "start": dt.datetime.now(dt.timezone.utc).isoformat(),
            "rows_in": rows_in,
            "rows_out": None,
            "status": "running",
            "seconds": None,
            "extra": {},
        }
        self.data["stages"].append(rec)
        t0 = self.clock()

        class _H:
            extra = rec["extra"]

            @property
            def rows_out(self):
                return rec["rows_out"]

            @rows_out.setter
            def rows_out(self, v):
                rec["rows_out"] = None if v is None else int(v)

        try:
            yield _H()
            rec["status"] = "ok"
        except BaseException as exc:
            rec["status"] = "failed"
            rec["extra"]["error"] = f"{type(exc).__name__}: {exc}"[:500]
            raise
        finally:
            rec["seconds"] = round(self.clock() - t0, 3)
            rec["end"] = dt.datetime.now(dt.timezone.utc).isoformat()

    def finish(self, status: str) -> dict:
        self.data["status"] = status
        self.data["finished_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
        self.data["seconds_total"] = round(self.clock() - self._t0, 3)
        return self.data

    def write(self, folder) -> Path:
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        p = folder / "manifest.json"
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=1, default=str), encoding="utf-8")
        tmp.replace(p)
        return p

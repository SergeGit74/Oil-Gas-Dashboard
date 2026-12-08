"""The run manifest: every stage records its wall-clock time and its row counts (from Phase 3 on, as agreed).

`Manifest.stage(name, ...)` is a context manager. On exit it stores: seconds (wall clock), rows_in, rows_out, ledger rows added,
review
items added, and any extra facts the stage reports (for example the history window used). The numbers are about the run, not
about the
data: they are not part of what a determinism test compares.
"""

from __future__ import annotations

import time
from contextlib import contextmanager


class StageHandle:
    def __init__(self, name: str, rows_in, ledger, queue):
        self.name, self.rows_in, self.rows_out = name, rows_in, None
        self.extra: dict = {}
        self._ledger0 = len(ledger.rows) if ledger is not None else 0
        self._queue0 = len(queue.rows) if queue is not None else 0
        self._ledger, self._queue = ledger, queue
        self._t0 = time.perf_counter()

    def finish(self) -> dict:
        rec = {
            "stage": self.name,
            "seconds": round(time.perf_counter() - self._t0, 4),
            "rows_in": self.rows_in,
            "rows_out": self.rows_out,
            "ledger_rows_added": (len(self._ledger.rows) - self._ledger0) if self._ledger is not None else None,
            "review_items_added": (len(self._queue.rows) - self._queue0) if self._queue is not None else None,
        }
        rec.update(self.extra)
        return rec


class Manifest:
    def __init__(self, run_id: str, mode: str = "full", **context):
        self.run_id, self.mode, self.context = run_id, mode, context
        self.stages: list = []
        self._t0 = time.perf_counter()

    @contextmanager
    def stage(self, name: str, rows_in=None, ledger=None, queue=None):
        h = StageHandle(name, rows_in, ledger, queue)
        try:
            yield h
        finally:
            self.stages.append(h.finish())

    def to_dict(self) -> dict:
        return {
            "run_id": self.run_id,
            "mode": self.mode,
            **self.context,
            "total_seconds": round(time.perf_counter() - self._t0, 4),
            "stages": list(self.stages),
        }


def rows_total(frames: dict, only_used: bool = False) -> int:
    """Number of rows over a {table: frame} dict (optionally only the rows a stage may use)."""
    if only_used:
        return int(sum(df["dq_use"].sum() for df in frames.values() if "dq_use" in df.columns))
    return int(sum(len(df) for df in frames.values()))

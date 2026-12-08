"""The review queue: items a person should look at. The pipeline keeps the value of a queued item and says why."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

SCHEMA = pa.schema([("item_id", pa.string()), ("run_id", pa.string()), ("kind", pa.string()), ("table", pa.string()),
                    ("source_id", pa.string()), ("field", pa.string()), ("current", pa.string()), ("proposed", pa.string()),
                    ("reason", pa.string()), ("confidence", pa.float64()), ("priority", pa.float64()), ("evidence", pa.string()),
                    ("status", pa.string())])


class ReviewQueue:
    def __init__(self, run_id: str):
        self.run_id, self.rows = run_id, []

    def add(self, kind: str, table: str, source_id: str, field: str, current, proposed, reason: str,
            confidence: float, priority: float = 0.0, evidence=None) -> None:
        self.rows.append({"item_id": f"R{len(self.rows) + 1:07d}", "run_id": self.run_id, "kind": kind, "table": table,
                          "source_id": source_id, "field": field, "current": "" if current is None else str(current),
                          "proposed": "" if proposed is None else str(proposed), "reason": reason,
                          "confidence": float(confidence),
                          "priority": float(priority), "evidence": json.dumps(evidence or {}, sort_keys=True, default=str),
                          "status": "open"})

    def write(self, path) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        pq.write_table(pa.Table.from_pylist(self.rows, schema=SCHEMA), tmp)
        os.replace(tmp, path)

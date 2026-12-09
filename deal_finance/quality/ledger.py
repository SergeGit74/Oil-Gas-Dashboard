"""The data-quality ledger: one row for every change or flag. Nothing is overwritten without a row; the raw layer is
never touched.

Columns: ledger_id, run_id, table, source_id, row_key, field, before, after, action, rule, model, confidence, evidence.
Actions: standardise (a format change, certain), repair (a value change above the repair threshold), flag (kept, marked),
downgrade (a label weakened because it cannot be trusted), derive (a value filled from other fields).
link (a record linked to another: changes no value), flag also marks a REVIEW link; `link.*` rules come from the linkage stage.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

SCHEMA = pa.schema([("ledger_id", pa.string()), ("run_id", pa.string()), ("table", pa.string()), ("source_id", pa.string()),
                    ("row_key", pa.string()), ("field", pa.string()), ("before", pa.string()), ("after", pa.string()),
                    ("action", pa.string()), ("rule", pa.string()), ("model", pa.string()), ("confidence", pa.float64()),
                    ("evidence", pa.string())])
CHANGING = ("standardise", "repair", "downgrade", "derive")


class Ledger:
    def __init__(self, run_id: str):
        self.run_id, self.rows = run_id, []

    def add(self, table: str, source_id: str, row_key: str, field: str, before, after, action: str, rule: str,
            confidence: float, evidence=None, model: str = "") -> None:
        self.rows.append({"ledger_id": f"L{len(self.rows) + 1:08d}", "run_id": self.run_id, "table": table,
                          "source_id": source_id,
                          "row_key": row_key, "field": field, "before": "" if before is None else str(before),
                          "after": "" if after is None else str(after), "action": action, "rule": rule, "model": model,
                          "confidence": float(confidence), "evidence": json.dumps(evidence or {}, sort_keys=True, default=str)})

    def to_table(self) -> pa.Table:
        return pa.Table.from_pylist(self.rows, schema=SCHEMA)

    def write(self, path) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        pq.write_table(self.to_table(), tmp)
        os.replace(tmp, path)

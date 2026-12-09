"""WRITE-ONLY truth stores for the synthetic engine (mess_truth, synthetic_truth, clean rows, scan facts).

Only the runner imports this module, and only `deal_finance.evaluation.truth_reader` reads what it writes. Cleaners,
matchers, detectors, features and the dashboard must not touch either (tests/finance/test_fin_synth_truth.py scans for it).
This is a guard against accidental use, not a security boundary: the files are ordinary Parquet and JSON on disk.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

MESS_SCHEMA = pa.schema([("drop_date", pa.string()), ("table", pa.string()), ("row_uid", pa.string()),
                         ("row_number", pa.int64()), ("column", pa.string()), ("original", pa.string()),
                         ("corrupted", pa.string()), ("operator", pa.string()), ("detail", pa.string())])
ANOMALY_SCHEMA = pa.schema([("drop_date", pa.string()), ("anomaly_id", pa.string()), ("type", pa.string()),
                            ("deal_id", pa.string()), ("scenario", pa.string()), ("size_usd", pa.float64()),
                            ("uids", pa.string()), ("locations", pa.string()), ("detail", pa.string())])
SCAN_SCHEMA = pa.schema([("drop_date", pa.string()), ("file", pa.string()), ("doc_type", pa.string()), ("key", pa.string()),
                         ("fields", pa.string())])
LINK_SCHEMA = pa.schema([("drop_date", pa.string()), ("link_id", pa.string()), ("link_type", pa.string()), ("uid", pa.string()),
                         ("table", pa.string()), ("role", pa.string()), ("share", pa.float64()), ("deal_id", pa.string())])


def _atomic_write_table(table: pa.Table, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    pq.write_table(table, tmp)
    os.replace(tmp, path)


def _atomic_write_text(text: str, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


class TruthWriter:
    def __init__(self, base_dir):
        self.base = Path(base_dir)

    def write_global(self, name: str, obj) -> None:
        _atomic_write_text(json.dumps(obj, indent=2, sort_keys=True, default=str), self.base / f"{name}.json")

    def write_links(self, day, links: list) -> None:
        """Link truth for the rows recorded on `day` (one member row per linked row). A separate file: nothing else is touched."""
        iso = day.isoformat()
        rows = [{"drop_date": iso, **m} for m in links]
        _atomic_write_table(pa.Table.from_pylist(rows, schema=LINK_SCHEMA), self.base / iso / "links.parquet")

    def write_drop(self, day, mess_rows: list, anomalies: list, facts: list, clean_rows: dict, scans: list,
                   row_numbers: dict, locations: dict) -> None:
        d = self.base / day.isoformat()
        iso = day.isoformat()
        mess = [{"drop_date": iso, "table": r["table"], "row_uid": r["row_uid"],
                 "row_number": int(row_numbers.get((r["table"], r["row_uid"]), 0)), "column": r["column"],
                 "original": r["original"], "corrupted": r["corrupted"], "operator": r["operator"], "detail": r["detail"]}
                for r in mess_rows]
        _atomic_write_table(pa.Table.from_pylist(mess, schema=MESS_SCHEMA), d / "mess_truth.parquet")
        an = [{"drop_date": iso, "anomaly_id": f"{iso}-{i:03d}", "type": a["type"], "deal_id": a["deal_id"],
               "scenario": a.get("scenario", ""), "size_usd": float(a["size_usd"]), "uids": json.dumps(a["uids"]),
               "locations": json.dumps([locations.get(u) for u in a["uids"]]), "detail": a.get("detail", "")}
              for i, a in enumerate(anomalies)]
        _atomic_write_table(pa.Table.from_pylist(an, schema=ANOMALY_SCHEMA), d / "anomalies.parquet")
        _atomic_write_text(json.dumps(facts, indent=2, sort_keys=True, default=str), d / "facts.json")
        _atomic_write_text(json.dumps(locations, sort_keys=True), d / "locations.json")
        sc = [{"drop_date": iso, "file": s["file"], "doc_type": s["doc_type"], "key": s["key"],
               "fields": json.dumps(s["fields"], default=str)} for s in scans]
        _atomic_write_table(pa.Table.from_pylist(sc, schema=SCAN_SCHEMA), d / "scans.parquet")
        for table, rows in clean_rows.items():
            cols = sorted({k for r in rows for k in r}) or ["_uid"]
            schema = pa.schema([(c, pa.string()) for c in cols])
            _atomic_write_table(pa.Table.from_pylist([{c: str(r.get(c, "")) for c in cols} for r in rows], schema=schema),
                                d / f"clean_{table}.parquet")

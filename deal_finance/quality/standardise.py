"""S1: standardise formats. Type the columns, trim text, parse dates and numbers with explicit format detection, bring
identifiers to their canonical form. A change is recorded in the ledger only when the raw text was not already canonical
(ISO date, plain number, canonical id, trimmed text). Nothing is inferred from another field here: account and currency,
names and ids' meaning are left for the rules that have the evidence (S2 to S4).
"""
from __future__ import annotations

import datetime as dt
from collections import Counter

import pandas as pd

from deal_finance.quality import parse
from deal_finance.quality.ledger import Ledger
from deal_finance.quality.review import ReviewQueue
from deal_finance.schemas.sources import SOURCE_CONTRACTS


def num_text(x) -> str:
    """The text form used in the ledger for a number. It round-trips exactly (shortest repr), so a change as small as float noise
    stays visible in before and after; whole numbers print without a decimal point."""
    if x is None or (isinstance(x, float) and x != x):
        return ""
    x = float(x)
    return str(int(x)) if x == int(x) and abs(x) < 1e15 else repr(x)


def cell_text(value) -> str:
    if value is None or (isinstance(value, float) and value != value) or value is pd.NaT:
        return ""
    if isinstance(value, (dt.datetime, dt.date)):
        return parse.iso(value)
    if isinstance(value, float):
        return num_text(value)
    return str(value)


def id_widths(raw: pd.DataFrame, table: str, cfg: dict) -> dict:
    """Modal digit width per id column, from rows already in strict form (so extra zero padding can be recognised)."""
    out = {}
    for col, prefix in cfg["id_fields"].get(table, {}).items():
        pat = parse.id_pattern(prefix)
        widths = [len(v.split("-")[1]) for v in raw[col] if pat.match(v)]
        if len(widths) >= cfg["id_min_group"]:
            out[col] = Counter(widths).most_common(1)[0][0]
    return out


def standardise_table(table: str, raw: pd.DataFrame, cfg: dict, ledger: Ledger, queue: ReviewQueue) -> pd.DataFrame:
    contract = SOURCE_CONTRACTS[table]
    widths = id_widths(raw, table, cfg)
    idcols = cfg["id_fields"].get(table, {})
    data = {c: [] for c in contract.column_names}
    flags = []
    for rec in raw.to_dict("records"):
        row_flags = []
        for col, kind in contract.columns:
            text, sid, rk = rec[col], rec["source_id"], rec["row_key"]
            if col in idcols:
                clean = parse.clean_text(text)
                canon, rules = parse.canonical_id(clean, idcols[col], widths.get(col))
                if text != clean:
                    rules = ["whitespace", *rules]
                value = canon if canon is not None else clean
                if rules and canon is not None:
                    ledger.add(table, sid, rk, col, text, value, "standardise", "std.id", cfg["confidence"]["standardise"],
                               {"applied": rules})
                elif clean and canon is None:
                    row_flags.append(f"{col}:id_format")
                    ledger.add(table, sid, rk, col, text, text, "flag", "std.id_format", 1.0, {"prefix": idcols[col]})
                data[col].append(value)
            elif kind == "date" or kind == "timestamp":
                parser = parse.parse_timestamp if kind == "timestamp" else parse.parse_date
                value, fmt, status = parser(text, cfg["formats"]["timestamp" if kind == "timestamp" else "date"])
                data[col].append(value)
                canonical = parse.ISO_TIMESTAMP.match(text) if kind == "timestamp" else parse.ISO_DATE.match(text)
                if status == "ok" and not canonical:
                    ledger.add(table, sid, rk, col, text, parse.iso(value), "standardise", "std.date",
                               cfg["confidence"]["standardise"], {"format": fmt})
                elif status in ("ambiguous", "unparseable", "date_only"):
                    row_flags.append(f"{col}:{status}")
                    ledger.add(table, sid, rk, col, text, "", "flag", "std.date", 1.0, {"status": status})
                    if status != "date_only":
                        queue.add("date", table, sid, col, text, "", f"date is {status}", 0.0, 0.0)
            elif kind in ("float", "int"):
                value, style, status = parse.parse_number(text)
                data[col].append(value)
                if status == "ok" and style != "plain":
                    ledger.add(table, sid, rk, col, text, num_text(value), "standardise", "std.number",
                               cfg["confidence"]["standardise"], {"style": style})
                elif status in ("ambiguous", "unparseable"):
                    row_flags.append(f"{col}:{status}")
                    ledger.add(table, sid, rk, col, text, "", "flag", "std.number", 1.0, {"status": status})
                    queue.add("number", table, sid, col, text, "", f"number is {status}", 0.0, 0.0)
            else:
                clean = parse.clean_text(text)
                data[col].append(clean)
                if clean != text:
                    ledger.add(table, sid, rk, col, text, clean, "standardise", "std.text", cfg["confidence"]["standardise"], {})
        flags.append(row_flags)
    std = pd.DataFrame(data)
    for col, kind in contract.columns:
        if kind in ("float", "int"):
            std[col] = pd.to_numeric(std[col], errors="coerce").astype("float64")
    for c in ("source_system", "source_filename", "source_row", "source_id", "row_key", "recorded_at", "drop_kind"):
        std[c] = raw[c].to_numpy()
    std["dq_flags"] = [";".join(f) for f in flags]
    std["dq_dup_of"] = ""
    std["dq_use"] = True
    return std


def standardise(raw: dict, cfg: dict, ledger: Ledger, queue: ReviewQueue) -> dict:
    return {t: standardise_table(t, df, cfg, ledger, queue) for t, df in raw.items()}

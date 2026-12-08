"""Mess operators: defects to be REPAIRED (identifier, name, format, unit and scale problems). SYNTHETIC DATA ONLY.

Each operator works on raw string rows, changes a cell at a configured rate and logs (table, row uid, column, original,
corrupted, operator, detail) to the mess log. A cell is changed at most once per drop (`touched`). The log is the only place
the damage is recorded: cleaners and matchers never see it (tests/finance/test_fin_synth_truth.py). Anomalies (things to be
investigated, not repaired) are planted elsewhere (lifecycle.py, world.py) and go to a different truth store.
"""
from __future__ import annotations

import datetime as dt
import re

from deal_finance.synthetic.lifecycle import rng_for

def known_names() -> list:
    from deal_finance.schemas.names import load_vocabulary
    v = load_vocabulary()
    return list(v["counterparties"]) + list(v["vendors"])


UNIQUE_ID = {"ctrm_etrm_trades": ["trade_id"], "erp_accounting": ["document_no"], "invoice_settlement": ["invoice_no"],
             "bank_statements": ["bank_txn_id"], "terminal_events": ["voyage_id"]}
DEAL_ID = {t: ["deal_id"] for t in UNIQUE_ID}
NAME_COLUMNS = {"ctrm_etrm_trades": ["counterparty"], "erp_accounting": ["vendor_customer"], "invoice_settlement": ["vendor"],
                "bank_statements": ["counterparty"]}
AMOUNT_COLUMNS = {"ctrm_etrm_trades": ["quantity_mt", "price_usd_mt"], "erp_accounting": ["amount"],
                  "invoice_settlement": ["quantity", "amount_usd"], "bank_statements": ["amount"],
                  "terminal_events": ["quantity_mt"], "price_feeds": ["price_usd_bbl_or_mt"]}
DATE_COLUMNS = {"ctrm_etrm_trades": ["trade_date", "pricing_start", "pricing_end"], "erp_accounting": ["posting_date"],
                "invoice_settlement": ["invoice_date"], "bank_statements": ["value_date"], "price_feeds": ["timestamp"]}
MONEY_COLUMNS = {"erp_accounting": ["amount"], "invoice_settlement": ["amount_usd"], "bank_statements": ["amount"],
                 "price_feeds": ["price_usd_bbl_or_mt"]}
ACCOUNTS = ["USD-OPER", "EUR-OPER", "AED-OPER"]
INVOICE_UNITS = ["LS", "MT", "DAY"]
DATE_FORMATS = ["%d/%m/%Y", "%m-%d-%Y", "%d %b %Y", "%Y/%m/%d", "%d.%m.%Y"]


class MessLog:
    def __init__(self):
        self.rows: list = []
        self.touched: set = set()

    def free(self, table, row, column) -> bool:
        return (table, row["_uid"], column) not in self.touched

    def change(self, table, row, column, new, operator, detail="") -> None:
        old = row[column]
        if new == old:                      # a no-op is neither damage nor a log row (e.g. a thousands separator on 500.00)
            return
        self.touched.add((table, row["_uid"], column))
        row[column] = new
        self.rows.append({"table": table, "row_uid": row["_uid"], "column": column, "original": old, "corrupted": new,
                          "operator": operator, "detail": detail})

    def event(self, table, row_uid, operator, detail) -> None:
        self.rows.append({"table": table, "row_uid": row_uid, "column": "*", "original": "", "corrupted": "inserted_row",
                          "operator": operator, "detail": detail})


def _cells(raw, table, columns, require_value=True):
    for row in raw.get(table, []):
        for col in columns:
            if col in row and (row[col] != "" or not require_value):
                yield row, col


# ---- value transformations -------------------------------------------------

def _digits(value: str):
    m = re.match(r"^(.*?)(\d+)(\D*)$", value)
    return m.groups() if m else None


def corrupt_id(value: str, rng) -> tuple:
    """A plausible-looking wrong id: substitution, transposition, dropped or inserted digit, or changed trailing digits."""
    parts = _digits(value)
    if not parts:
        return value + "X", "trailing"
    pre, num, post = parts
    kinds = ["substitution", "transposition", "dropped_digit", "inserted_digit", "trailing"]
    kind = kinds[int(rng.integers(0, len(kinds)))]
    n = list(num)
    if kind == "transposition":
        pairs = [i for i in range(len(n) - 1) if n[i] != n[i + 1]]
        if pairs:
            i = pairs[int(rng.integers(0, len(pairs)))]
            n[i], n[i + 1] = n[i + 1], n[i]
        else:
            kind = "substitution"
    if kind == "substitution":
        i = int(rng.integers(0, len(n)))
        n[i] = str((int(n[i]) + int(rng.integers(1, 10))) % 10)
    elif kind == "dropped_digit" and len(n) > 2:
        del n[int(rng.integers(0, len(n)))]
    elif kind == "inserted_digit":
        n.insert(int(rng.integers(0, len(n) + 1)), str(int(rng.integers(0, 10))))
    elif kind == "trailing":
        n[-2:] = list(f"{int(rng.integers(0, 100)):02d}")
    new = pre + "".join(n) + post
    if new == value:
        n = list(num)
        n[-1] = str((int(n[-1]) + 1) % 10)
        new, kind = pre + "".join(n) + post, "substitution"
    return new, kind


def malform_id(value: str, rng) -> tuple:
    parts = _digits(value)
    if not parts:
        return value.lower(), "lowercase"
    pre, num, post = parts
    choice = int(rng.integers(0, 5))
    if choice == 0:
        return value.lower(), "lowercase"
    if choice == 1:
        return pre.rstrip("-") + num + post, "no_hyphen"
    if choice == 2:
        return pre + "0" + num + post, "extra_zero"
    if choice == 3:
        return pre + " " + num + post, "space"
    if "0" in num:
        return pre + num.replace("0", "O", 1) + post, "letter_O"
    return pre.lower() + num + post, "lowercase_prefix"


def vary_name(value: str, rng) -> tuple:
    words = value.split()
    choice = int(rng.integers(0, 8))
    if choice == 0:
        return value + " Ltd", "suffix_added"
    if choice == 1:
        return value + " Co.", "suffix_added"
    if choice == 2:
        return value.upper(), "uppercase"
    if choice == 3 and len(words) > 1:
        return " ".join(words[:-1]) + " " + words[-1][:-1], "truncated_word"
    if choice == 4:
        w = max(range(len(words)), key=lambda i: len(words[i]))
        word = words[w]
        spots = [i for i in range(1, len(word) - 2) if word[i] != word[i + 1]]
        if spots:
            i = spots[int(rng.integers(0, len(spots)))]
            words[w] = word[:i] + word[i + 1] + word[i] + word[i + 2:]
            return " ".join(words), "transposed_letters"
    if choice == 5 and len(words) > 2:
        return words[0] + " " + words[1][0] + ". " + " ".join(words[2:]), "abbreviated"
    if choice == 6:
        w = max(range(len(words)), key=lambda i: len(words[i]))
        vowels = [i for i, ch in enumerate(words[w]) if ch in "aeiou" and i > 0]
        if vowels:
            i = vowels[int(rng.integers(0, len(vowels)))]
            words[w] = words[w][:i] + words[w][i + 1:]
            return " ".join(words), "dropped_vowel"
    return value.replace(" ", ""), "spaces_removed"


def _num(value: str) -> float:
    return float(value)


def _scaled(value: str, factor: float) -> str:
    v = _num(value) * factor
    return f"{v:.2f}" if "." in value else str(int(round(v)))


# ---- the operator pipeline -------------------------------------------------

def apply_mess(raw: dict, spec, seed: int, day: dt.date, log: MessLog | None = None) -> MessLog:
    """Apply every operator to `raw` (table -> list of string rows) in a fixed order. Returns the log."""
    log = log or MessLog()

    def rng(name):
        return rng_for(seed, "mess", name, day.isoformat())

    def hits(name, rate=None):
        r = rng(name)
        p = spec.mess_rate(name) if rate is None else rate
        return r, p

    # id reuse: the sample's repeating trade_id (a deal-level id copied into the line key)
    r, p = hits("id_reuse")
    for row, col in _cells(raw, "ctrm_etrm_trades", ["trade_id"]):
        if r.random() < p and log.free("ctrm_etrm_trades", row, col) and row["deal_id"]:
            log.change("ctrm_etrm_trades", row, col, row["deal_id"], "id_reuse", "trade_id replaced by the deal id")

    # corrupted unique identifiers (and the deal id as a foreign key); a share collide with another valid id
    r, p = hits("corrupted_id")
    coll = spec.mess_rate("corrupted_collision_share")
    for table in UNIQUE_ID:
        cols = UNIQUE_ID[table] + DEAL_ID[table]
        pool = {c: sorted({row[c] for row in raw.get(table, []) if row.get(c)}) for c in cols}
        for row, col in _cells(raw, table, cols):
            if r.random() < p and log.free(table, row, col):
                others = [v for v in pool[col] if v != row[col]]
                if others and r.random() < coll:
                    log.change(table, row, col, others[int(r.integers(0, len(others)))], "corrupted_id", "collision")
                else:
                    new, kind = corrupt_id(row[col], r)
                    log.change(table, row, col, new, "corrupted_id", kind)

    r, p = hits("malformed_id")
    for table in UNIQUE_ID:
        for row, col in _cells(raw, table, UNIQUE_ID[table] + DEAL_ID[table]):
            if r.random() < p and log.free(table, row, col):
                new, kind = malform_id(row[col], r)
                log.change(table, row, col, new, "malformed_id", kind)

    r, p = hits("missing_id")
    for table in UNIQUE_ID:
        for row, col in _cells(raw, table, UNIQUE_ID[table] + DEAL_ID[table]):
            if r.random() < p and log.free(table, row, col):
                log.change(table, row, col, "", "missing_id")

    r, p = hits("name_variant")
    master = set(known_names())
    for table, cols in NAME_COLUMNS.items():
        for row, col in _cells(raw, table, cols):
            if r.random() < p and log.free(table, row, col):
                for _ in range(8):           # a typo is never another entity's exact name (an ambiguity, not a defect)
                    new, kind = vary_name(row[col], r)
                    if new != row[col] and new not in master:
                        log.change(table, row, col, new, "name_variant", kind)
                        break

    r, p = hits("scale_1000")
    for table, cols in AMOUNT_COLUMNS.items():
        for row, col in _cells(raw, table, cols):
            if r.random() < p and log.free(table, row, col):
                log.change(table, row, col, _scaled(row[col], 1000), "scale_1000", "x1000")
    r, p = hits("sign_error")
    for table, cols in MONEY_COLUMNS.items():
        for row, col in _cells(raw, table, cols):
            if r.random() < p and log.free(table, row, col) and not row[col].startswith("-"):
                log.change(table, row, col, "-" + row[col], "sign_error")

    r, p = hits("account_currency_mismatch")
    for row, col in _cells(raw, "bank_statements", ["account"]):
        if r.random() < p and log.free("bank_statements", row, col):
            others = [a for a in ACCOUNTS if not a.startswith(row["currency"])]
            log.change("bank_statements", row, col, others[int(r.integers(0, len(others)))], "account_currency_mismatch")

    r, p = hits("price_unit_label")
    for row, col in _cells(raw, "price_feeds", ["unit"]):
        if r.random() < p and log.free("price_feeds", row, col):
            new = "USD/BBL" if row[col] == "USD/MT" else "USD/MT"
            log.change("price_feeds", row, col, new, "price_unit_label", f"true unit {row[col]}")
    r, p = hits("invoice_unit_label")
    for row, col in _cells(raw, "invoice_settlement", ["unit"]):
        if r.random() < p and log.free("invoice_settlement", row, col):
            others = [u for u in INVOICE_UNITS if u != row[col]]
            log.change("invoice_settlement", row, col, others[int(r.integers(0, len(others)))], "invoice_unit_label",
                       f"true unit {row[col]}")

    r, p = hits("date_format")
    for table, cols in DATE_COLUMNS.items():
        for row, col in _cells(raw, table, cols):
            if r.random() < p and log.free(table, row, col):
                d = dt.date.fromisoformat(row[col])
                fmt = DATE_FORMATS[int(r.integers(0, len(DATE_FORMATS)))]
                log.change(table, row, col, d.strftime(fmt), "date_format", fmt)
    r, p = hits("period_error")
    for row, col in _cells(raw, "erp_accounting", ["period"]):
        if r.random() < p and log.free("erp_accounting", row, col):
            y, m = int(row[col][:4]), int(row[col][5:7])
            m += 1 if r.random() < 0.5 else -1
            y, m = (y + 1, 1) if m == 13 else ((y - 1, 12) if m == 0 else (y, m))
            log.change("erp_accounting", row, col, f"{y:04d}-{m:02d}", "period_error")
    r, p = hits("number_format")
    for table, cols in MONEY_COLUMNS.items():
        for row, col in _cells(raw, table, cols):
            if r.random() < p and log.free(table, row, col) and not row[col].startswith("-"):
                us = f"{_num(row[col]):,.2f}"
                log.change(table, row, col, us if r.random() < 0.5 else us.translate(str.maketrans(",.", ".,")), "number_format")
    r, p = hits("float_noise")
    for row, col in _cells(raw, "invoice_settlement", ["contract_rate"]):
        if r.random() < p and log.free("invoice_settlement", row, col):
            v = _num(row[col])
            log.change("invoice_settlement", row, col, repr(v + float(r.integers(1, 9)) * 3.0e-14), "float_noise")

    r, p = hits("inverted_pricing_window")
    for row in raw.get("ctrm_etrm_trades", []):
        if r.random() < p and row["pricing_start"] != row["pricing_end"] and row["pricing_start"] and row["pricing_end"] \
                and log.free("ctrm_etrm_trades", row, "pricing_start") and log.free("ctrm_etrm_trades", row, "pricing_end"):
            a, b = row["pricing_start"], row["pricing_end"]
            log.change("ctrm_etrm_trades", row, "pricing_start", b, "inverted_pricing_window")
            log.change("ctrm_etrm_trades", row, "pricing_end", a, "inverted_pricing_window")
    r, p = hits("unknown_benchmark")
    for row, col in _cells(raw, "price_feeds", ["benchmark"]):
        if r.random() < p and log.free("price_feeds", row, col):
            log.change("price_feeds", row, col, "UNKNOWN", "unknown_benchmark", f"true benchmark {row[col]}")
    r, p = hits("missing_quality_flag")
    for row, col in _cells(raw, "price_feeds", ["quality_flag"]):
        if r.random() < p and log.free("price_feeds", row, col):
            log.change("price_feeds", row, col, "MISSING", "missing_quality_flag")
    r, p = hits("blank_event_time")
    for row, col in _cells(raw, "terminal_events", ["event_time"]):
        if r.random() < p and log.free("terminal_events", row, col):
            log.change("terminal_events", row, col, "", "blank_event_time")
    r, p = hits("negative_hours")
    for row, col in _cells(raw, "terminal_events", ["actual_operation_hr"]):
        if r.random() < p and log.free("terminal_events", row, col) and not row[col].startswith("-"):
            log.change("terminal_events", row, col, "-" + row[col], "negative_hours")
    r, p = hits("contradictory_status")
    for row in raw.get("ctrm_etrm_trades", []):
        if row["status"] in ("Settled", "Confirmed") and row["pricing_basis"] != "Open" and r.random() < p \
                and log.free("ctrm_etrm_trades", row, "pricing_basis"):
            log.change("ctrm_etrm_trades", row, "pricing_basis", "Open", "contradictory_status", f"status {row['status']}")
    r, p = hits("internal_snapshot_official")
    for row in raw.get("price_feeds", []):
        if row["source"] == "Internal snapshot" and row["assessment_type"] != "Official" and r.random() < p \
                and log.free("price_feeds", row, "assessment_type"):
            log.change("price_feeds", row, "assessment_type", "Official", "internal_snapshot_official")

    # duplicates last, so a copy carries whatever damage the original already has
    for name, tables in (("format_near_duplicate", ("ctrm_etrm_trades", "invoice_settlement")),
                         ("exact_duplicate", ("ctrm_etrm_trades", "invoice_settlement"))):
        r, p = hits(name)
        for table in tables:
            out, n = [], 0
            for row in raw.get(table, []):
                out.append(row)
                if r.random() < p and not row["_uid"].endswith("#dup"):
                    n += 1
                    copy = dict(row)
                    copy["_uid"] = f"{row['_uid']}#dup{name[0]}{n}"
                    if name == "format_near_duplicate":
                        col = NAME_COLUMNS[table][0]
                        copy[col] = row[col].upper() if row[col] and row[col] != row[col].upper() else row[col] + " "
                        log.event(table, copy["_uid"], name, f"copy of {row['_uid']} with {col} reformatted")
                        log.rows.append({"table": table, "row_uid": copy["_uid"], "column": col, "original": row[col],
                                         "corrupted": copy[col], "operator": name, "detail": "reformatted copy"})
                    else:
                        log.event(table, copy["_uid"], name, f"exact copy of {row['_uid']}")
                    out.append(copy)
            raw[table] = out
    return log

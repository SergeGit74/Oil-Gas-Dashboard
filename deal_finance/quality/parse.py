"""Parsing and canonical forms: dates, numbers and identifiers. Pure functions; every ambiguity is reported, never guessed."""
from __future__ import annotations

import datetime as dt
import re
import unicodedata

PLAIN_NUMBER = re.compile(r"^-?\d+(\.\d+)?$")
ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
ISO_TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")


def clean_text(value: str) -> str:
    """Unicode NFKC, trimmed, inner whitespace collapsed. Case is untouched (names are matched later)."""
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", value or "")).strip()


def parse_date(text: str, formats: list) -> tuple:
    """(date or None, format used, status). status: ok, blank, ambiguous (formats disagree), unparseable."""
    text = clean_text(text)
    if not text:
        return None, None, "blank"
    found = {}
    for fmt in formats:
        try:
            d = dt.datetime.strptime(text, fmt).date()
        except ValueError:
            continue
        found.setdefault(d, fmt)
    if not found:
        return None, None, "unparseable"
    if len(found) > 1:
        return None, None, "ambiguous"
    (d, fmt), = found.items()
    return d, fmt, "ok"


def parse_timestamp(text: str, formats: list) -> tuple:
    text = clean_text(text)
    if not text:
        return None, None, "blank"
    for fmt in formats:
        try:
            return dt.datetime.strptime(text, fmt), fmt, "ok"
        except ValueError:
            continue
    d, fmt, status = parse_date(text, ["%Y-%m-%d", "%d/%m/%Y", "%m-%d-%Y", "%d %b %Y", "%Y/%m/%d", "%d.%m.%Y"])
    return (dt.datetime(d.year, d.month, d.day), fmt, "date_only") if status == "ok" else (None, None, status)


def parse_number(text: str) -> tuple:
    """(float or None, style, status). Styles: plain, us (1,234.56), eu (1.234,56), decimal_comma (12,5). A single comma followed
    by exactly three digits is ambiguous (thousands or decimal)."""
    t = clean_text(text).replace(" ", "")
    if not t:
        return None, None, "blank"
    sign = -1.0 if t.startswith("-") else 1.0
    t = t.lstrip("+-")
    if PLAIN_NUMBER.match(t):
        return sign * float(t), "plain", "ok"
    # US grouping is certain with a decimal part ("1,234.50") or two or more groups ("1,234,567"); a lone "1,234" is ambiguous
    if re.fullmatch(r"\d{1,3}(,\d{3})+\.\d+", t) or re.fullmatch(r"\d{1,3}(,\d{3}){2,}", t):
        return sign * float(t.replace(",", "")), "us", "ok"
    if re.fullmatch(r"\d{1,3}(\.\d{3})+(,\d+)?", t):
        return sign * float(t.replace(".", "").replace(",", ".")), "eu", "ok"
    if re.fullmatch(r"\d+,\d{1,2}", t):
        return sign * float(t.replace(",", ".")), "decimal_comma", "ok"
    if re.fullmatch(r"\d+,\d{3}", t):
        return None, None, "ambiguous"
    return None, None, "unparseable"


def iso(value) -> str:
    if value is None:
        return ""
    if isinstance(value, dt.datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    return value.isoformat()


def id_pattern(prefix: str) -> re.Pattern:
    return re.compile(rf"^{prefix}-\d+(-REV)?$")


def canonical_id(text: str, prefix: str, width: int | None) -> tuple:
    """(canonical id or None, [rules applied]). Repairs formatting only: case, spaces, a missing hyphen, the letter O typed for a
    zero, extra zero padding. A well-formed id is returned unchanged; an id with the wrong prefix or no digits is not touched."""
    raw = clean_text(text)
    if not raw:
        return None, []
    rules = []
    t = raw
    if t != t.upper():
        t = t.upper()
        rules.append("case")
    if " " in t:
        t = t.replace(" ", "")
        rules.append("space")
    m = re.fullmatch(rf"({prefix})-?([0-9O]+)(-REV)?", t)
    if not m:
        return None, []
    if "-" not in t[len(prefix):len(prefix) + 1]:
        rules.append("hyphen")
    digits = m.group(2)
    if "O" in digits:
        digits = digits.replace("O", "0")
        rules.append("letter_o")
    if width and len(digits) > width and digits.startswith("0"):
        stripped = digits.lstrip("0")
        if len(stripped) <= width:
            digits = stripped.rjust(width, "0")
            rules.append("zero_padding")
    out = f"{prefix}-{digits}{m.group(3) or ''}"
    return (out, rules) if out != raw else (raw, [])

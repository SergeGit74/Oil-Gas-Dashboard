"""Parsers and canonical forms: every format the operators write is read, and an ambiguity is reported, never guessed."""
import datetime as dt

import pytest

from deal_finance.quality import parse
from deal_finance.settings import load_yaml

FORMATS = load_yaml("quality.yaml")["formats"]


@pytest.mark.parametrize("text", ["2026-09-22", "22/09/2026", "09-22-2026", "22 Sep 2026", "2026/09/22", "22.09.2026"])
def test_every_date_format_the_operators_write_reads_back_to_the_same_day(text):
    d, fmt, status = parse.parse_date(text, FORMATS["date"])
    assert (d, status) == (dt.date(2026, 9, 22), "ok") and fmt


def test_unparseable_blank_and_ambiguous_dates_are_reported_not_guessed():
    assert parse.parse_date("", FORMATS["date"])[2] == "blank"
    assert parse.parse_date("not a date", FORMATS["date"])[2] == "unparseable"
    assert parse.parse_date("31/02/2026", FORMATS["date"])[2] == "unparseable"
    both = ["%d/%m/%Y", "%m/%d/%Y"]                          # a configuration that cannot tell 03/04/2026 apart
    assert parse.parse_date("03/04/2026", both)[2] == "ambiguous"
    assert parse.parse_date("25/04/2026", both) == (dt.date(2026, 4, 25), "%d/%m/%Y", "ok")       # only one reading is possible
    assert parse.parse_date("05/05/2026", both)[2] == "ok"                                        # both readings agree


@pytest.mark.parametrize("text,value,style", [("465000.00", 465000.0, "plain"), ("-12.5", -12.5, "plain"), ("1,234,567.89", 1234567.89, "us"),
                                              ("1.234.567,89", 1234567.89, "eu"), ("500,00", 500.0, "decimal_comma"),
                                              ("1,000.00", 1000.0, "us"), ("1.000,00", 1000.0, "eu"), (" 15.5 ", 15.5, "plain")])
def test_number_styles(text, value, style):
    v, s, status = parse.parse_number(text)
    assert (v, s, status) == (value, style, "ok")


def test_ambiguous_and_bad_numbers_are_not_guessed():
    assert parse.parse_number("1,234")[2] == "ambiguous"           # thousands separator or decimal comma
    assert parse.parse_number("12abc")[2] == "unparseable" and parse.parse_number("")[2] == "blank"


@pytest.mark.parametrize("text,want,rules", [("DL-1005", "DL-1005", []), ("dl-1005", "DL-1005", ["case"]), ("DL1005", "DL-1005", ["hyphen"]),
                                             ("DL- 1005", "DL-1005", ["space"]), ("DL-1O05", "DL-1005", ["letter_o"]),
                                             ("DL-01005", "DL-1005", ["zero_padding"]), ("dl1005", "DL-1005", ["case", "hyphen"]),
                                             ("JE-700123-REV", "JE-700123-REV", []), ("je-700123-rev", "JE-700123-REV", ["case"])])
def test_canonical_ids(text, want, rules):
    prefix = text.upper().replace(" ", "")[:2] if text[:2].upper() in ("DL", "JE") else "DL"
    got, applied = parse.canonical_id(text, prefix, 4 if prefix == "DL" else 6)
    assert got == want and applied == rules


def test_canonical_id_leaves_other_things_alone():
    assert parse.canonical_id("INV-200123", "DL", 4) == (None, [])                  # wrong prefix: not this field's id
    assert parse.canonical_id("", "DL", 4) == (None, [])
    assert parse.canonical_id("DL-10050", "DL", 4) == ("DL-10050", [])               # a five-digit id is not padded or cut
    assert parse.canonical_id("DL-1005", "DL", None) == ("DL-1005", [])               # unknown width: no padding repair


def test_text_cleaning_trims_collapses_and_normalises_unicode():
    assert parse.clean_text("  Quillon   Ridge\tTrading ") == "Quillon Ridge Trading"
    assert parse.clean_text("ＡBC") == "ABC"                                    # full-width A under NFKC
    assert parse.clean_text(None) == ""

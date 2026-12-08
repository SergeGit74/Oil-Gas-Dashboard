"""Settings resolve against the project root; discovery classifies without guessing."""
import importlib

import pytest

from deal_finance import settings
from deal_finance.ingestion import discovery
from deal_finance.schemas.sources import SOURCE_CONTRACTS

SAMPLE_NAMES = {
    "01_CTRM_ETRM_trades.csv": "ctrm_etrm_trades",
    "02_ERP_accounting_entries.csv": "erp_accounting",
    "03_invoice_settlement.csv": "invoice_settlement",
    "04_bank_statements.csv": "bank_statements",
    "05_terminal_events.csv": "terminal_events",
    "06_price_feeds.csv": "price_feeds",
}


def test_import_does_not_raise_and_is_light():
    importlib.reload(settings)


def test_default_source_dir_is_project_root_relative_whatever_the_cwd(tmp_path, monkeypatch):
    monkeypatch.setenv("FINANCE_SOURCE_DATA_DIR", "")
    monkeypatch.chdir(tmp_path)
    assert settings.source_data_dir() == settings.PROJECT_ROOT / "Data"


def test_env_relative_and_absolute_overrides(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FINANCE_SOURCE_DATA_DIR", "somewhere/else")
    assert settings.source_data_dir() == settings.PROJECT_ROOT / "somewhere" / "else"
    monkeypatch.setenv("FINANCE_SOURCE_DATA_DIR", str(tmp_path))
    assert settings.source_data_dir() == tmp_path


def test_missing_folder_is_reported_by_the_caller_not_at_import(tmp_path):
    with pytest.raises(FileNotFoundError, match="source data folder not found"):
        discovery.discover(tmp_path / "nope")


def test_sample_names_classify_to_the_right_sources():
    assert {n: discovery.classify_file(n) for n in SAMPLE_NAMES} == SAMPLE_NAMES
    assert set(SAMPLE_NAMES.values()) == set(SOURCE_CONTRACTS)


def test_ambiguous_and_unknown_names_are_reported_not_guessed(tmp_path):
    for name in ("trades_invoice.csv", "weather.csv", "04_bank_statements.csv"):
        (tmp_path / name).write_text("a\n", encoding="utf-8")
    res = discovery.discover(tmp_path)
    assert "trades_invoice.csv" in res.ambiguous and len(res.ambiguous["trades_invoice.csv"]) == 2
    assert [p.name for p in res.unclassified] == ["weather.csv"]
    assert list(res.classified) == ["bank_statements"]
    assert "price_feeds" in res.missing_sources


def test_word_boundary_matching_does_not_fire_inside_words():
    assert discovery.classify_file("interpret_prices_old.csv") == "price_feeds"
    assert discovery.classify_file("interpretation.csv") is None


def test_header_check_against_contract(tmp_path):
    good = ",".join(SOURCE_CONTRACTS["bank_statements"].column_names)
    f = tmp_path / "04_bank_statements.csv"
    f.write_text(good + "\n", encoding="utf-8")
    assert discovery.header_problems(f, "bank_statements") == []
    f.write_text(good.replace("amount", "amt") + "\n", encoding="utf-8")
    problems = discovery.header_problems(f, "bank_statements")
    assert "missing column: amount" in problems and "unexpected column: amt" in problems


def test_real_sample_headers_match_contracts_when_the_folder_exists():
    folder = settings.source_data_dir()
    if not folder.is_dir():
        pytest.skip("sample folder not present (it is not in git)")
    res = discovery.discover(folder)
    assert not res.missing_sources and not res.ambiguous
    for name, paths in res.classified.items():
        assert discovery.header_problems(paths[0], name) == []

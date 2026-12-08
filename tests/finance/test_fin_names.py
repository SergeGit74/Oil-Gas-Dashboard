"""The invented-name vocabulary must not match well-known trading houses (and the guard itself must work)."""
import pytest

from deal_finance.schemas.names import known_houses, load_vocabulary, matches_known_house, normalize_name


@pytest.mark.parametrize("name", ["Vitol SA", "Trafigura Pte Ltd", "Glencore International AG", "Shell Trading", "BP Oil",
                                  "Vitoll", "Gunvor Group Ltd", "TOTAL"])
def test_guard_catches_real_names_and_close_spellings(name):
    assert matches_known_house(name, known_houses()) is not None


@pytest.mark.parametrize("name", ["Shellbourne Marine", "Bpm Holdings Ltd"])
def test_guard_matches_whole_words_only(name):
    assert matches_known_house(name, known_houses()) is None


def test_every_invented_name_is_clear_of_known_houses():
    vocab = load_vocabulary()
    houses = known_houses()
    names = [n for group in ("counterparties", "vendors", "terminals") for n in vocab[group]]
    assert len(names) >= 12
    clashes = {n: matches_known_house(n, houses) for n in names if matches_known_house(n, houses)}
    assert clashes == {}


def test_vocabulary_has_no_duplicates_and_enough_names():
    vocab = load_vocabulary()
    for group in ("counterparties", "vendors", "terminals", "vessels"):
        names = vocab[group]
        assert len(names) == len({normalize_name(n).__str__() for n in names}) >= 4


def test_sample_names_are_not_reused_in_the_committed_vocabulary():
    sample = {"Meridian Commodities", "Atlas Petroleum", "Gulf Trading Co", "Northstar Energy", "Ocean Freight LLC",
              "Port Services Ltd", "Gulf Inspection"}
    vocab = load_vocabulary()
    used = {n for g in ("counterparties", "vendors") for n in vocab[g]}
    assert used.isdisjoint(sample)

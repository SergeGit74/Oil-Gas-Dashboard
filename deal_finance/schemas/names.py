"""Invented-name vocabulary and the guard that keeps it clear of real trading houses."""
from __future__ import annotations

import difflib
import re

from deal_finance.settings import load_yaml

_LEGAL_SUFFIXES = {"ltd", "limited", "llc", "inc", "co", "corp", "corporation", "plc", "sa", "ag", "gmbh", "pte", "company"}
_SIMILARITY_LIMIT = 0.85


def normalize_name(name: str) -> list:
    """Lower-case words without punctuation and legal suffixes."""
    words = re.findall(r"[a-z0-9]+", str(name).lower())
    return [w for w in words if w not in _LEGAL_SUFFIXES]


def matches_known_house(name: str, houses) -> str | None:
    """The house a name matches, or None. A match is the house's words appearing as whole words in the name, or a
    very similar spelling of the whole name (difflib ratio at least 0.85)."""
    words = normalize_name(name)
    joined = " ".join(words)
    for house in houses:
        h = normalize_name(house)
        if not h:
            continue
        n = len(h)
        if any(words[i:i + n] == h for i in range(len(words) - n + 1)):
            return house
        if difflib.SequenceMatcher(None, joined, " ".join(h)).ratio() >= _SIMILARITY_LIMIT:
            return house
    return None


def load_vocabulary() -> dict:
    """The vocabulary with a derived `vendors` list (every vendor of every service, in file order)."""
    vocab = load_yaml("vocabulary.yaml")
    vocab["vendors"] = [v for names in vocab["vendors_by_service"].values() for v in names]
    return vocab


def known_houses() -> list:
    return load_yaml("known_trading_houses.yaml")["houses"]

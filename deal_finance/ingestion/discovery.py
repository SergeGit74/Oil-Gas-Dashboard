"""Find the source CSV files in a folder and decide which source system each belongs to.

A name is classified only when exactly one source matches one of its words. No match or several matches is reported
(unclassified / ambiguous) and never guessed.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from deal_finance.schemas.sources import SOURCE_CONTRACTS
from deal_finance.settings import source_data_dir


@dataclass
class DiscoveryResult:
    folder: Path
    classified: dict = field(default_factory=dict)    # source name -> [Path, ...]
    unclassified: list = field(default_factory=list)  # [Path, ...]
    ambiguous: dict = field(default_factory=dict)     # file name -> [source names]

    @property
    def missing_sources(self) -> list:
        return [n for n in SOURCE_CONTRACTS if n not in self.classified]


def candidates(filename: str) -> list:
    """Every source whose pattern fully matches at least one word of the file name."""
    words = re.findall(r"[a-z0-9]+", Path(filename).stem.lower())
    return [name for name, c in SOURCE_CONTRACTS.items()
            if any(re.fullmatch(c.filename_pattern, w, re.IGNORECASE) for w in words)]


def classify_file(filename: str) -> str | None:
    found = candidates(filename)
    return found[0] if len(found) == 1 else None


def discover(folder=None) -> DiscoveryResult:
    """Classify every *.csv in the folder (default: the configured source folder). Raises FileNotFoundError with the
    folder named when it does not exist."""
    folder = Path(folder) if folder is not None else source_data_dir()
    if not folder.is_dir():
        raise FileNotFoundError(f"source data folder not found: {folder}")
    result = DiscoveryResult(folder=folder)
    for path in sorted(p for p in folder.glob("*.csv") if p.is_file()):
        found = candidates(path.name)
        if len(found) == 1:
            result.classified.setdefault(found[0], []).append(path)
        elif found:
            result.ambiguous[path.name] = found
        else:
            result.unclassified.append(path)
    return result


def header_problems(path, source_name: str) -> list:
    """Compare a file's header with the contract: missing and unexpected column names (empty list = matches)."""
    with open(path, "r", encoding="utf-8-sig") as f:
        header = [h.strip() for h in f.readline().rstrip("\r\n").split(",")]
    expected = list(SOURCE_CONTRACTS[source_name].column_names)
    optional = SOURCE_CONTRACTS[source_name].optional_columns
    problems = [f"missing column: {c}" for c in expected if c not in header and c not in optional]
    problems += [f"unexpected column: {c}" for c in header if c not in expected]
    return problems

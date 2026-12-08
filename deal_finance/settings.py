"""Locations and settings. Never raises at import; a missing folder is reported by the code that needs it.

Relative paths resolve against the project root, not the working directory. `FINANCE_SOURCE_DATA_DIR` in `.env`
is read through `config.get` at call time.
"""
from __future__ import annotations

import copy
from functools import lru_cache
from pathlib import Path

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CONFIG_DIR = Path(__file__).resolve().parent / "config"


def load_yaml(name: str) -> dict:
    """Read a YAML file from deal_finance/config (a fresh copy each time, so callers may edit it)."""
    return copy.deepcopy(_load_yaml_cached(name))


@lru_cache(maxsize=None)
def _load_yaml_cached(name: str) -> dict:
    with open(CONFIG_DIR / name, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def finance_config() -> dict:
    return load_yaml("finance.yaml")


def resolve_path(value) -> Path:
    """An absolute path stays as is; a relative one is taken from the project root."""
    p = Path(str(value)).expanduser()
    return p if p.is_absolute() else PROJECT_ROOT / p


def _env(name: str, default):
    import config  # lazy: config loads .env and creates the data folder

    value = config.get(name, "")
    return value.strip() if value and value.strip() else default


def source_data_dir() -> Path:
    return resolve_path(_env("FINANCE_SOURCE_DATA_DIR", finance_config()["paths"]["source_data_dir"]))


def synth_dir() -> Path:
    return resolve_path(finance_config()["paths"]["synth_dir"])


def output_dir() -> Path:
    return resolve_path(finance_config()["paths"]["output_dir"])


def registry_dir() -> Path:
    return output_dir() / "registry"


def mlflow_dir() -> Path:
    return resolve_path(finance_config()["paths"]["mlflow_dir"])


def seed() -> int:
    return int(_env("FINANCE_SEED", finance_config()["seed"]))

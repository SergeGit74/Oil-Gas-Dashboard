"""The metric registry: every metric is defined once, in config/metrics.yaml. Code and the dashboard look metrics up
here; none may recompute one (tests/finance/test_metrics.py enforces that no function elsewhere takes a metric's name)."""
from __future__ import annotations

from deal_finance.settings import load_yaml

REQUIRED_FIELDS = ("formula", "unit", "currency_basis", "quantity_basis", "owner", "version", "known_disagreement",
                   "resolution")


def metrics() -> dict:
    return load_yaml("metrics.yaml")["metrics"]


def metric_names() -> list:
    return list(metrics())


def get_metric(name: str) -> dict:
    table = metrics()
    if name not in table:
        raise KeyError(f"unknown metric {name!r}")
    return {"name": name, **table[name]}


def validate_registry() -> list:
    """Problems found in the registry (empty list = valid)."""
    problems = []
    for name, spec in metrics().items():
        for f in REQUIRED_FIELDS:
            if spec.get(f) in (None, ""):
                problems.append(f"{name}: missing {f}")
        if not isinstance(spec.get("version"), int):
            problems.append(f"{name}: version must be an integer")
    return problems

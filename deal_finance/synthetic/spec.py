"""The synthetic-data specification: config/synth_spec.yaml plus environment overrides plus test overrides."""
from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json

from deal_finance.settings import load_yaml

# environment name -> (path in the spec, type)
ENV_OVERRIDES = {
    "SYNTH_BASELINE_DAYS": (("baseline", "days"), int),
    "FINANCE_BASELINE_END": (("baseline", "end_date"), str),
    "FINANCE_BASELINE_ANCHOR": (("baseline", "anchor"), str),
    "SYNTH_DAILY_ROWS": (("daily_rows",), int),
    "SYNTH_MAX_TOTAL_MULTIPLIER": (("max_total_multiplier",), float),
    "SCAN_SHARE_INVOICES": (("scan_share", "invoices"), float),
    "SCAN_SHARE_BANK": (("scan_share", "bank"), float),
    "SYNTH_PROFILE": (("profile",), str),
}
TABLES = ("ctrm_etrm_trades", "erp_accounting", "invoice_settlement", "bank_statements", "terminal_events", "price_feeds")


def _set(d: dict, path: tuple, value) -> None:
    for key in path[:-1]:
        d = d.setdefault(key, {})
    d[path[-1]] = value


def _merge(base: dict, over: dict) -> dict:
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge(base[k], v)
        else:
            base[k] = copy.deepcopy(v)
    return base


class Spec:
    def __init__(self, raw: dict):
        self.raw = raw
        self.profile = raw["profile"]
        if self.profile not in raw["profiles"]:
            raise ValueError(f"unknown profile {self.profile!r}")

    # ---- generic access
    def __getitem__(self, key):
        return self.raw[key]

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(json.dumps(self.raw, sort_keys=True, default=str).encode()).hexdigest()[:16]

    # ---- baseline
    @property
    def baseline_days(self) -> int:
        return int(self.raw["baseline"]["days"])

    @property
    def warmup_days(self) -> int:
        return int(self.raw["baseline"].get("warmup_days", 0))

    @property
    def anchor_mode(self) -> str:
        mode = self.raw["baseline"]["anchor"]
        if mode not in ("fixed", "first_run"):
            raise ValueError("baseline.anchor must be fixed or first_run")
        return mode

    def configured_end(self) -> dt.date:
        return dt.date.fromisoformat(str(self.raw["baseline"]["end_date"]))

    @property
    def daily_rows(self) -> int:
        return int(self.raw["daily_rows"])

    @property
    def max_total_multiplier(self) -> float:
        return float(self.raw["max_total_multiplier"])

    # ---- rates (the active profile overrides the realistic one)
    def _rates(self, kind: str) -> dict:
        rates = copy.deepcopy(self.raw["profiles"]["realistic_rates"][kind])
        if self.profile != "realistic_rates":
            rates.update(self.raw["profiles"][self.profile].get(kind, {}))
        return rates

    def mess_rate(self, name: str) -> float:
        return float(self._rates("mess")[name])

    def anomaly_rate(self, name: str) -> float:
        return float(self._rates("anomaly")[name])

    def without_defects(self) -> "Spec":
        """The same specification with every mess and anomaly rate at zero, no scans and no anomaly scenarios: the clean world."""
        raw = copy.deepcopy(self.raw)
        for prof in raw["profiles"].values():
            for kind in ("mess", "anomaly"):
                for key in prof.get(kind, {}):
                    prof[kind][key] = 0
        raw["deals"]["related_off_market_share"] = 0
        raw["lifecycle"]["reallocation_legit_share"] = 0
        raw["scan_share"] = {"invoices": 0, "bank": 0}
        for name in ("DUP-0001", "REALLOC-0001", "SCAN-0001"):      # the planted anomaly scenarios; TERM-0001 is legitimate
            raw["scenarios"].pop(name, None)
        return Spec(raw)

    def weekday(self, table: str) -> list:
        return list(self.raw["weekday_multipliers"][table])


def load_spec(overrides: dict | None = None, use_env: bool = True) -> Spec:
    """Spec from the YAML file, then environment variables (use_env), then explicit nested overrides."""
    raw = load_yaml("synth_spec.yaml")
    if use_env:
        import config

        for name, (path, typ) in ENV_OVERRIDES.items():
            value = (config.get(name, "") or "").strip()
            if value:
                _set(raw, path, typ(value))
    if overrides:
        _merge(raw, overrides)
    return Spec(raw)

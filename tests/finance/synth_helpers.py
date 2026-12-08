"""Spec builders shared by the synthetic-engine tests (a uniquely named module: tests/conftest.py also exists)."""
import datetime as dt

from deal_finance.synthetic.spec import load_spec

SEED = 11
END = dt.date(2026, 9, 22)
SMALL = {"daily_rows": 70, "baseline": {"days": 6, "warmup_days": 20, "end_date": "2026-09-22"},
         "scan_share": {"invoices": 0.30, "bank": 0.25}}


def small_spec(**extra):
    over = {k: (dict(v) if isinstance(v, dict) else v) for k, v in SMALL.items()}
    for k, v in extra.items():
        if isinstance(v, dict) and isinstance(over.get(k), dict):
            over[k].update(v)
        else:
            over[k] = v
    return load_spec(overrides=over, use_env=False)

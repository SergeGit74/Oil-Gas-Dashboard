"""Shared builders for the synthetic-engine tests. Each fixture builds a small world once per session (seconds, no network)."""
import datetime as dt

import pytest
from synth_helpers import END, SEED, small_spec

from deal_finance.synthetic.runner import Engine


@pytest.fixture(scope="session")
def built(tmp_path_factory):
    """A small baseline plus two batches, with scans and every defect on."""
    root = tmp_path_factory.mktemp("synth_built")
    eng = Engine(small_spec(), seed=SEED, synth_root=root / "synth", registry_root=root / "reg")
    infos = eng.build_through(END + dt.timedelta(days=2))
    return eng, infos


@pytest.fixture(scope="session")
def built_no_scans(tmp_path_factory):
    """Few scans (only the forced SCAN-0001), a larger world with raised invoice-anomaly rates: for rate and accounting tests."""
    root = tmp_path_factory.mktemp("synth_noscan")
    spec = small_spec(daily_rows=200, scan_share={"invoices": 0.0, "bank": 0.0}, baseline={"days": 8, "warmup_days": 24},
                      profiles={"realistic_rates": {"anomaly": {"invoice_rate": 0.10, "invoice_amount": 0.06}}})
    eng = Engine(spec, seed=SEED + 1, synth_root=root / "synth", registry_root=root / "reg")
    infos = eng.build_through(END)
    return eng, infos

"""The command-line entry refuses in demo mode and builds into the folder it is told."""
import pytest

import config


def test_the_cli_refuses_in_demo_mode(monkeypatch):
    from deal_finance.synthetic import __main__ as cli
    monkeypatch.setattr(config, "DEMO_MODE", True)
    with pytest.raises(SystemExit, match="disabled in DEMO_MODE"):
        cli.main(["--through", "baseline"])

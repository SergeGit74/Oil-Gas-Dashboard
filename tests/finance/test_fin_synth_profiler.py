"""The profiler reproduces the counts in the brief and docs/DATA_PROFILE.md from the sample files (skipped without them)."""
import pytest

from deal_finance.settings import source_data_dir
from deal_finance.synthetic.profiler import profile_samples, write_profile


@pytest.fixture(scope="module")
def prof():
    if not source_data_dir().is_dir():
        pytest.skip("sample folder not present (it is not in git)")
    return profile_samples()


def test_row_counts_and_trade_defects(prof):
    assert prof["rows"] == {"ctrm_etrm_trades": 142, "erp_accounting": 150, "invoice_settlement": 139, "bank_statements": 125,
                            "terminal_events": 145, "price_feeds": 155}
    t = prof["trades"]
    assert (t["blank_ids"], t["exact_duplicate_rows"], t["pricing_end_before_start"], t["quantity_over_1e7"]) == (4, 2, 64, 3)
    assert t["weekday_counts_mon_to_sun"] == [20, 21, 28, 27, 19, 13, 14]


def test_invoice_erp_bank_terminal_and_price_defects(prof):
    assert prof["invoices"]["amount_off_qty_x_rate_over_1pct"] == 136 and prof["invoices"]["rate_off_contract_over_20pct"] == 84
    assert prof["invoices"]["duplicate_invoice_no"] == 4 and prof["erp"]["period_differs_from_posting_month"] == 98
    assert prof["bank"]["account_currency_mismatch"] == 70 and prof["bank"]["blank_deal_id"] == 18
    assert prof["terminal"]["over_laytime"] == 72
    p = prof["prices"]
    assert p["internal_snapshot_marked_official"] == 25 and p["unknown_benchmark"] == 3 and p["value_over_1e4"] == 5
    assert abs(p["median_usd_bbl"] - p["median_usd_mt"]) < 20            # the unit label changes but the values do not


def test_write_profile_stores_only_aggregates(prof, tmp_path):
    out = tmp_path / "p.json"
    data = write_profile(None, out)
    text = out.read_text(encoding="utf-8")
    assert data["rows"]["price_feeds"] == 155 and "Meridian" not in text and "DL-1" not in text

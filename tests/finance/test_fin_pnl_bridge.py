"""Phase 3 core: the as-of canonical views, the one-deal-per-line rule, the deal view and the bridge (hand-built frames, then the TERM-0001 walk on a real world)."""
import datetime as dt

import pandas as pd
import pytest

from deal_finance.assumptions import market_assumptions as ma
from deal_finance.pnl import bridge as br
from deal_finance.pnl.canonical import Canonical, modal_line_deal
from deal_finance.pnl.deal_view import deal_summary
from deal_finance.settings import load_yaml

D = dt.date


def trade(key, deal, kind, rec, status, price, qty=1000.0, cp="Acme", tdate=D(2026, 9, 1), rank=0, src=None):
    return {"trade_line_key": key, "deal_id": deal, "trade_type": kind, "recorded_at": rec, "status": status, "status_rank": rank, "price_usd_mt": price,
            "quantity_mt": qty, "counterparty": cp, "trade_date": tdate, "commodity": "Diesel 10ppm", "dq_use": True, "source_id": src or f"{rec}/{key}/{status}"}


def invoice(deal, service, rec, amount, line=1, vendor="V", idate=D(2026, 9, 5)):
    return {"deal_id": deal, "service": service, "invoice_line": line, "vendor": vendor, "invoice_date": idate, "recorded_at": rec, "amount_usd": amount,
            "invoice_no": "INV-1", "dq_use": True, "source_id": f"{rec}/{service}/{line}/{amount}"}


def erp(doc, deal, desc, acct, rec, amount, dr_cr="D", ccy="USD"):
    return {"document_no": doc, "deal_id": deal, "description": desc, "gl_account": acct, "recorded_at": rec, "posting_date": rec, "amount": amount, "dr_cr": dr_cr,
            "currency": ccy, "dq_use": True, "source_id": f"{rec}/{doc}", "vendor_customer": ""}


def canon(trades, invoices=(), erps=()):
    cols_e = ["document_no", "deal_id", "description", "gl_account", "recorded_at", "posting_date", "amount", "dr_cr", "currency", "dq_use", "source_id", "vendor_customer"]
    cols_i = ["deal_id", "service", "invoice_line", "vendor", "invoice_date", "recorded_at", "amount_usd", "invoice_no", "dq_use", "source_id"]
    frames = {"trades": pd.DataFrame(list(trades)), "invoices": pd.DataFrame(list(invoices), columns=cols_i), "erp": pd.DataFrame(list(erps), columns=cols_e),
              "bank": pd.DataFrame({"x": []}), "terminal": pd.DataFrame({"x": []})}
    return Canonical(frames)


FX = ma.fx_table(D(2026, 6, 1), D(2027, 12, 31), D(2026, 6, 1), 7)


def test_a_trade_line_has_one_deal_id_the_most_common_one_and_a_tie_goes_to_the_siblings():
    rows = [trade("L1", "DL-1", "Freight", D(2026, 9, 1), "Provisional", 14.0), trade("L1", "DL-1", "Freight", D(2026, 9, 3), "Amended", 15.0),
            trade("L1", "DL-9", "Freight", D(2026, 9, 5), "Settled", 15.0),                                   # a damaged id on one version: the majority wins
            trade("S1", "DL-2", "Freight", D(2026, 9, 1), "Provisional", 14.0), trade("S2", "DL-2", "Freight", D(2026, 9, 1), "Provisional", 14.0),
            trade("T", "DL-7", "Freight", D(2026, 9, 1), "Provisional", 14.0),                                # tie: DL-7 first, DL-2 later; the siblings are DL-2's
            trade("T", "DL-2", "Freight", D(2026, 9, 3), "Amended", 15.0)]
    out, changed = modal_line_deal(pd.DataFrame(rows))
    by = out.groupby("trade_line_key")["deal_id"].agg(lambda s: set(s))
    assert by["L1"] == {"DL-1"} and by["T"] == {"DL-2"} and changed == 2                                         # one L1 row and the DL-7 row changed
    assert set(out["deal_id_raw"]) >= {"DL-9", "DL-7"}                                                          # the raw id stays visible


def test_a_tie_with_no_siblings_goes_to_the_earliest_version():
    rows = [trade("T", "DL-7", "Freight", D(2026, 9, 1), "Provisional", 14.0, cp="X"), trade("T", "DL-2", "Freight", D(2026, 9, 3), "Amended", 15.0, cp="X")]
    out, _ = modal_line_deal(pd.DataFrame(rows))
    assert set(out["deal_id"]) == {"DL-7"}


def test_the_as_of_views_never_see_rows_recorded_after_the_date():
    c = canon([trade("A", "DL-1", "Physical Purchase", D(2026, 9, 1), "Provisional", 500.0), trade("A", "DL-1", "Physical Purchase", D(2026, 9, 10), "Settled", 503.0, rank=3)])
    early, late = c.as_of(D(2026, 9, 5))["trades"], c.as_of(D(2026, 9, 10))["trades"]
    assert list(early["price_usd_mt"]) == [500.0] and list(late["price_usd_mt"]) == [503.0]
    assert list(c.first(D(2026, 9, 10))["trades"]["price_usd_mt"]) == [500.0]                                    # the first recorded version stays the first
    assert c.as_of(D(2026, 8, 1))["trades"].empty                                                                # nothing before the first drop


def hand_deal():
    t = [trade("S", "DL-1", "Physical Sale", D(2026, 9, 1), "Confirmed", 600.0), trade("P", "DL-1", "Physical Purchase", D(2026, 9, 1), "Provisional", 540.0),
         trade("P", "DL-1", "Physical Purchase", D(2026, 9, 8), "Amended", 543.0, rank=2), trade("F", "DL-1", "Freight", D(2026, 9, 1), "Provisional", 14.0),
         trade("F", "DL-1", "Freight", D(2026, 9, 8), "Amended", 15.5, rank=2)]
    i = [invoice("DL-1", "Freight", D(2026, 9, 9), 15500.0), invoice("DL-1", "Storage", D(2026, 9, 9), 2000.0), invoice("DL-1", "Demurrage", D(2026, 9, 10), 3000.0)]
    e = [erp("JE-1", "DL-1", "FX revaluation", "530100 FX", D(2026, 9, 11), 800.0), erp("JE-2", "DL-1", "Cost reallocation", "520400 Storage", D(2026, 9, 11), 500.0)]
    return canon(t, i, e)


def test_the_bridge_recovers_each_component_and_the_walk_closes_with_an_explicit_residual():
    r = br.bridge_for_deal(hand_deal(), "DL-1", D(2026, 9, 30), FX)
    q = 1000.0
    assert r["quantity_mt"] == q and r["entry_netback"] == pytest.approx((600 - 540 - 14.0) - 2.0)               # storage is a known line: at its first recorded amount
    c = r["components"]
    assert c["price"] == pytest.approx(-3.0) and c["freight"] == pytest.approx(-1.5) and c["demurrage"] == pytest.approx(-3.0)
    assert c["fx"] == pytest.approx(-0.8) and c["reallocation"] == pytest.approx(-0.5) and c["other"] == pytest.approx(0.0)
    assert r["final_netback"] == pytest.approx(r["entry_netback"] + sum(c.values()) + r["residual"]) and abs(r["residual"]) < 1e-9
    assert list(c) == load_yaml("pnl.yaml")["bridge"]["attribution_order"]                                       # the order is the configured one


def test_the_bridge_as_of_an_earlier_date_uses_only_what_was_recorded_then():
    early = br.bridge_for_deal(hand_deal(), "DL-1", D(2026, 9, 8), FX)
    late = br.bridge_for_deal(hand_deal(), "DL-1", D(2026, 9, 30), FX)
    assert early["components"]["fx"] == 0.0 and early["components"]["demurrage"] == 0.0 and late["components"]["fx"] < 0   # the FX and demurrage rows came later
    assert early["components"]["price"] == pytest.approx(-3.0)                                                   # the amendment was recorded on 8 Sep
    assert br.bridge_for_deal(hand_deal(), "DL-1", D(2026, 9, 8), FX) == early                                  # reproduces


def test_deal_summary_names_its_allocation_basis_and_the_margin_is_revenue_less_cost():
    s = deal_summary(hand_deal(), D(2026, 9, 30), FX, "v2")
    row = s.iloc[0]
    assert row["allocation_basis"] == "v2" and row["revenue"] == 600000.0
    assert row["gross_margin"] == pytest.approx(row["revenue"] - row["total_cost"]) and row["margin_per_tonne"] == pytest.approx(row["gross_margin"] / 1000.0)


@pytest.fixture(scope="module")
def clean_world(tmp_path_factory):
    from deal_finance.quality.run import run_quality
    from deal_finance.synthetic.runner import Engine
    from deal_finance.synthetic.spec import load_spec
    root = tmp_path_factory.mktemp("p3_world")
    spec = load_spec(overrides={"profile": "realistic_rates", "daily_rows": 120, "scan_share": {"invoices": 0, "bank": 0}}, use_env=False)
    eng = Engine(spec, seed=11, synth_root=root / "synth", registry_root=root / "reg")
    b = eng.ensure_baseline()
    last = b["end"] + dt.timedelta(days=7)
    eng.build_through(last)
    run_quality(eng.root, root / "clean", run_id="t", stages=("names", "ids", "deals"))
    return root / "clean", last


def test_the_term_0001_walk_from_cleaned_data_is_the_phase_3_gate(clean_world):
    """THE GATE. Components within the frozen tolerance of the scenario's configured impacts, the residual within its tolerance. Reported plainly: if this
    fails, the walk does not close on cleaned data and the test says so; nothing is tuned to pass (log rows 33 to 35)."""
    from deal_finance.pnl.canonical import load_clean
    clean_dir, last = clean_world
    f = load_clean(clean_dir)
    deals = br.scenario_deal(f["trades"])
    assert len(deals) == 1, deals
    r = br.bridge_for_deal(Canonical(f), deals[0], last, FX)
    cfg = load_yaml("pnl.yaml")["bridge"]
    planted = load_yaml("synth_spec.yaml")["scenarios"]["TERM-0001"]["planted_margin_impact_usd_mt"]
    want = {"price": planted["price_pricing_period"], "fx": planted["fx"], "freight": planted["freight_provisional_to_actual"],
            "demurrage": planted["late_demurrage"], "reallocation": planted["cost_reallocation"], "other": 0.0}
    for k, v in want.items():
        assert abs(r["components"][k] - v) <= cfg["tolerance_per_component_usd_mt"], (k, r["components"][k], v)
    assert abs(r["residual"]) <= cfg["residual_tolerance_usd_mt"]


def test_values_beyond_the_physical_limits_are_quarantined_listed_and_not_used():
    from deal_finance.pnl.canonical import quarantine
    tr = pd.DataFrame([trade("A", "DL-1", "Physical Sale", D(2026, 9, 1), "Confirmed", 600.0, qty=30000.0), trade("B", "DL-1", "Physical Sale", D(2026, 9, 1), "Confirmed", 600.0, qty=80000000.0),
                       trade("C", "DL-1", "Physical Sale", D(2026, 9, 1), "Confirmed", 592820.0)])
    frames = {"trades": tr, "erp": pd.DataFrame({"amount": [1.0, 5e9], "dq_use": [True, True], "source_id": ["e1", "e2"]}),
              "invoices": pd.DataFrame({"amount_usd": [2.0], "dq_use": [True], "source_id": ["i1"]})}
    q = quarantine(frames)
    assert sorted(zip(q["table"], q["source_id"], q["field"])) == [("erp", "e2", "amount"), ("trades", tr.iloc[1]["source_id"], "quantity_mt"),
                                                                    ("trades", tr.iloc[2]["source_id"], "price_usd_mt")]
    assert list(frames["trades"]["dq_use"]) == [True, False, False] and list(frames["erp"]["dq_use"]) == [True, False]

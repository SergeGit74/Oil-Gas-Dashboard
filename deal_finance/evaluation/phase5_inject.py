"""Phase 5 R9 injection harness (EVALUATION side). The generator plants no payment or timing anomaly, so R9 cannot be scored against the truth. Here a known number of DESIGNED cases per rule is injected into
a COPY of the cleaned state of a built world and the R9 detector is run on the copy. The recall printed is the "recall of cases the author designed", NOT a performance claim: the cases are built to be
what the rules look for. Natural flags of the uninjected state (the review load) are reported next to it."""

# ruff: noqa: E501
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

from deal_finance.anomaly.run import detect
from deal_finance.forecasting.cash_timing import days_to_pay
from deal_finance.forecasting.series import ENTITY_KEYS, first_rows
from deal_finance.pnl.canonical import load_clean
from deal_finance.settings import load_yaml


def _run(frames: dict, prices, T, fx) -> pd.DataFrame:
    return detect(frames, prices, T, fx, run_id="inject", only=("r9",))


def inject_world(world: Path, n: int = 10, seed: int = 0) -> dict:
    cfg = load_yaml("anomaly.yaml")["rules"]["r9_payment_timing"]
    info = json.loads((world / "world_info.json").read_text(encoding="utf-8"))
    T = pd.Timestamp(info["last_built_day"])
    from deal_finance.evaluation.phase5_eval import _fx

    fx = _fx()
    f = load_clean(world / "state")
    prices = pd.read_parquet(world / "state" / "std_price_feeds.parquet")
    rng = np.random.default_rng(seed)
    base = _run(f, prices, T, fx)
    out = {"world": info, "natural_flags": base["anomaly_type"].value_counts().to_dict() if len(base) else {}, "cases": {}}
    inv = f["invoices"]
    paid = days_to_pay(inv[inv["recorded_at"] <= T.date()])
    vend_lo = {}
    for v, g in paid.groupby("vendor"):
        if len(g) >= int(cfg["min_vendor_payments"]):
            vend_lo[v] = float(np.quantile(g["days"], float(cfg["early_percentile"])))
    # P1 early payment
    cand = paid[paid["vendor"].map(lambda v: vend_lo.get(v, 0.0) >= 2.0)]
    pick = cand.sample(frac=1.0, random_state=int(rng.integers(1_000_000))).drop_duplicates("vendor").head(n) if len(cand) else cand     # one per vendor: the injected zeros must not move the vendor's own percentile
    g = dict(f)
    iv = inv.copy()
    for r in pick.itertuples(index=False):
        m = (iv["invoice_no"] == r.invoice_no) & (iv["invoice_line"] == r.invoice_line) & (iv["payment_status"] == "Paid")
        iv.loc[m, "recorded_at"] = r.first_at
    g["invoices"] = iv
    fl = _run(g, prices, T, fx)
    keys = {(r.invoice_no, r.invoice_line) for r in pick.itertuples(index=False)}
    got = {tuple(x.rsplit("-", 1)) for x in fl[fl["anomaly_type"] == "early_payment"]["transaction_id"]}
    got = {(a, float(b)) for a, b in got}
    out["cases"]["early_payment"] = {"injected": len(keys), "flagged": len({k for k in keys if (k[0], float(k[1])) in got}), "available_cases": int(len(cand))}
    # P3 aged dispute
    latest = inv[inv["recorded_at"] <= T.date()].sort_values("recorded_at", kind="stable").drop_duplicates(ENTITY_KEYS["invoices"], keep="last")
    op = latest[latest["payment_status"].isin(["Open", "Approved"])]
    pick = op.sample(min(n, len(op)), random_state=int(rng.integers(1_000_000))) if len(op) else op
    iv = inv.copy()
    for r in pick.itertuples(index=False):
        m = (iv["invoice_no"] == r.invoice_no) & (iv["invoice_line"] == r.invoice_line)
        iv.loc[m, "recorded_at"] = (T - pd.Timedelta(days=200)).date()
        iv.loc[m & (iv["source_id"] == r.source_id), "payment_status"] = "Disputed"
    g = dict(f)
    g["invoices"] = iv
    fl = _run(g, prices, T, fx)
    keys = {(r.invoice_no, r.invoice_line) for r in pick.itertuples(index=False)}
    got = {tuple(x.rsplit("-", 1)) for x in fl[fl["anomaly_type"] == "aged_dispute"]["transaction_id"]}
    got = {(a, float(b)) for a, b in got}
    out["cases"]["aged_dispute"] = {"injected": len(keys), "flagged": len({k for k in keys if (k[0], float(k[1])) in got}), "available_cases": int(len(op))}
    # P2 second payment
    bank = f["bank"]
    deb = bank[bank["dq_use"] & (bank["debit_credit"] == "D") & (bank["deal_id"] != "") & (bank["currency"] == "USD")]
    pick = deb.sample(min(n, len(deb)), random_state=int(rng.integers(1_000_000))) if len(deb) else deb
    add = pick.copy()
    add["bank_txn_id"] = [f"BNK-INJ{i}" for i in range(len(add))]
    add["source_id"] = [f"inj/bank:{i}" for i in range(len(add))]
    add["value_date"] = (pd.to_datetime(add["value_date"]) + pd.Timedelta(days=3)).dt.date
    add["recorded_at"] = np.minimum(pd.to_datetime(add["recorded_at"]) + pd.Timedelta(days=3), T).date if False else [min(pd.Timestamp(x) + pd.Timedelta(days=3), T).date() for x in add["recorded_at"]]
    g = dict(f)
    g["bank"] = pd.concat([bank, add], ignore_index=True)
    fl = _run(g, prices, T, fx)
    got = set(fl[fl["anomaly_type"] == "second_payment"]["transaction_id"])
    out["cases"]["second_payment"] = {"injected": len(add), "flagged": int(sum(1 for x in add["bank_txn_id"] if x in got)), "available_cases": int(len(deb))}
    # P4 payment without posting
    first = first_rows(inv[inv["recorded_at"] <= T.date()], ENTITY_KEYS["invoices"])
    tr_ = f["trades"][f["trades"]["dq_use"] & f["trades"]["trade_type"].isin(["Physical Purchase", "Physical Sale", "Freight"])]
    tv = (tr_["quantity_mt"] * tr_["price_usd_mt"]).groupby(tr_["deal_id"]).sum()
    deals = first.groupby("deal_id")["amount_usd"].sum().add(tv, fill_value=0.0)
    deals = deals[(deals > 0) & (deals.index != "")]
    pick = deals.sample(min(n, len(deals)), random_state=int(rng.integers(1_000_000)))
    add = pd.DataFrame({"value_date": [T.date()] * len(pick), "bank_txn_id": [f"BNK-INJP{i}" for i in range(len(pick))], "account": "USD-OPER", "currency": "USD", "debit_credit": "D",
                        "amount": [float(v) * 3 + 12345.67 for v in pick.values], "counterparty": "Injected Vendor", "reference": "inj", "deal_id": list(pick.index), "source_id": [f"inj/p4:{i}" for i in range(len(pick))],
                        "row_key": "x", "recorded_at": [T.date()] * len(pick), "dq_use": True})
    g = dict(f)
    g["bank"] = pd.concat([bank, add], ignore_index=True)
    fl = _run(g, prices, T, fx)
    got = set(fl[fl["anomaly_type"] == "payment_without_posting"]["transaction_id"])
    out["cases"]["payment_without_posting"] = {"injected": len(add), "flagged": int(sum(1 for x in add["bank_txn_id"] if x in got)), "available_cases": int(len(deals))}
    out["label"] = "recall of cases the author designed, not a performance claim"
    return out

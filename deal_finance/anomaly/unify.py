"""Phase 5: merge the detectors' rows into the unified output (the brief's columns plus methods_agreeing and run_id), the priority function (config) and the templated explanation. Deterministic; no model-written text."""

# ruff: noqa: E501
from __future__ import annotations

import pandas as pd

from deal_finance.anomaly.rules import RAW

UNIFIED = ["transaction_id", "deal_id", "source_system", "anomaly_type", "anomaly_score", "detection_method", "expected_value", "actual_value", "difference", "financial_impact", "explanation",
           "investigation_priority", "methods_agreeing", "run_id", "table", "source_id", "ref_source_id"]
REASON = {
    "scale_slip_x1000": "A value looks 1000 times too large or too small",
    "invoice_amount_vs_qty_rate": "The invoice amount does not equal quantity x rate",
    "invoice_rate_vs_contract": "The invoiced rate differs from the contract rate",
    "wrong_deal": "The invoice may belong to another deal",
    "wrong_period": "The posting date is far from the invoice it books",
    "duplicate_invoice": "The invoice repeats another invoice",
    "duplicate_trade": "The trade repeats another trade",
    "net_zero_reallocation": "A cost is moved between deals and nets to zero",
    "related_party_off_market": "A related-party trade is priced away from the market",
    "early_payment": "The invoice was paid much sooner than this vendor is usually paid",
    "aged_dispute": "The invoice has been disputed for longer than invoices of this vendor are normally open",
    "second_payment": "A payment repeats an earlier payment to the same counterparty on the same deal",
    "payment_without_posting": "A payment matches no invoice of the deal",
}


def _money(x) -> str:
    return "n/a" if x is None or x != x else f"{x:,.2f}"


def priority(score: float, impact: float, agree: int, cfg: dict) -> str:
    p = cfg["priority"]
    pts = (2 if abs(impact) >= float(p["impact_high_usd"]) else 1 if abs(impact) >= float(p["impact_medium_usd"]) else 0) + (1 if score >= float(p["score_high"]) else 0) + min(agree - 1, int(p["max_agreement_points"]))
    return "High" if pts >= int(p["high_points"]) else "Medium" if pts >= int(p["medium_points"]) else "Low"


def explain(row: pd.Series, methods: list) -> str:
    reason = REASON.get(row["anomaly_type"], row["anomaly_type"])
    txt = f"{reason} ({row['transaction_id']}, deal {row['deal_id'] or 'unknown'}): expected {_money(row['expected_value'])}, actual {_money(row['actual_value'])}, difference {_money(row['difference'])}; financial impact USD {_money(row['financial_impact'])}; "
    txt += f"method {', '.join(methods)}"
    if len(methods) > 1:
        txt += f" ({len(methods)} methods agree)"
    if row.get("note"):
        txt += f". Detail: {row['note']}"
    return txt + ". An investigation candidate, not a finding."


def unify(frames: list, cfg: dict, run_id: str) -> pd.DataFrame:
    f = pd.concat([x for x in frames if len(x)], ignore_index=True) if any(len(x) for x in frames) else pd.DataFrame(columns=RAW)
    if f.empty:
        return pd.DataFrame(columns=UNIFIED)
    out = []
    for (tbl, sid, typ), g in f.groupby(["table", "source_id", "anomaly_type"], sort=False):
        methods = sorted(set(g["detection_method"]))
        first = g.sort_values("anomaly_score", ascending=False).iloc[0]
        row = first.copy()
        row["anomaly_score"] = float(g["anomaly_score"].max())
        row["financial_impact"] = float(g["financial_impact"].abs().max())
        notes = [str(n) for n in g["note"] if n]
        row["note"] = " | ".join(dict.fromkeys(notes))
        row["detection_method"] = "+".join(methods)
        row["methods_agreeing"] = len(methods)
        row["explanation"] = explain(row, methods)
        row["investigation_priority"] = priority(row["anomaly_score"], row["financial_impact"], len(methods), cfg)
        row["run_id"] = run_id
        out.append(row)
    return pd.DataFrame(out)[UNIFIED].reset_index(drop=True)

# ruff: noqa: E501
"""Phase 7 additions to a refresh run (all read-only on the cleaned state, none gated): the DISPLAY P&L with the R1-flagged ERP postings withheld (deal_pnl_view; the default table
and everything that reproduces earlier phases keep the view OFF), the walk evidence per component, the open invoices, and the data-quality profile. SYNTHETIC.
No truth store is read: the evidence is counted from the rows of the run only."""
from __future__ import annotations

from pathlib import Path

import pandas as pd

from deal_finance.anomaly.view import withhold_erp
from deal_finance.forecasting.series import build_first_release
from deal_finance.pnl import asof
from deal_finance.pnl.canonical import Canonical
from deal_finance.pnl.deal_view import cost_lines
from deal_finance.quality.names import master_names
from deal_finance.settings import load_yaml

COMPONENT_LINES = {
    "fx": ["fx"],
    "freight": ["freight"],
    "demurrage": ["demurrage"],
    "reallocation": ["reallocation"],
    "other": ["storage", "inspection", "agency", "claim", "other"],
}
DOCUMENT_SOURCES = ("invoice", "erp_posting", "erp_accrual")
SUPPORTED, NONE_FOUND, NOT_CHECKABLE = "supported by a document of the right kind", "no supporting document found", "not checkable on this data"


def component_status(component: str, value: float, rows_by_source: dict, price_versions: int | None = None) -> tuple:
    """(status, plain-language detail) from the observable rows only. The dashboard never says a component was "recovered": it cannot know the truth."""
    if component == "price":
        if abs(value) < 0.005:
            return NOT_CHECKABLE, "the price component is zero: no price change between the first and the latest trade version"
        if price_versions and price_versions >= 2:
            return SUPPORTED, f"{price_versions} recorded versions of the deal's trade lots with different prices (trade records, not invoices)"
        return NONE_FOUND, "the price moved but no second recorded version of a trade lot with a different price was found"
    docs = sum(n for s, n in rows_by_source.items() if s in DOCUMENT_SOURCES)
    est = rows_by_source.get("trade_estimate", 0)
    if abs(value) < 0.005 and not rows_by_source:
        return NOT_CHECKABLE, "the component is zero and the run holds no row of this kind for the deal"
    if docs:
        kinds = ", ".join(f"{n} {s.replace('_', ' ')}" for s, n in sorted(rows_by_source.items()) if s in DOCUMENT_SOURCES)
        return SUPPORTED, f"rows of the right kind exist on this deal: {kinds}"
    if est:
        return NONE_FOUND, "only the trade estimate exists for this line; no invoice or ERP posting was found"
    return NONE_FOUND, "the component is not zero but no invoice or ERP row of this kind exists on the deal"


def walk_evidence(can: Canonical, frames: dict, deal_id: str, T, fx, components: dict) -> dict:
    cur = can.as_of(T)
    lines = cost_lines(cur["invoices"], cur["erp"], cur["trades"], fx, T)
    lines = lines[lines["deal_id"] == deal_id]
    tr = frames["trades"]
    tr = tr[(tr["deal_id"] == deal_id) & tr["dq_use"] & tr["trade_type"].isin(["Physical Sale", "Physical Purchase"])]
    changed = int(tr.groupby("trade_line_key")["price_usd_mt"].nunique().gt(1).sum()) if len(tr) else 0
    out = {}
    for comp, value in components.items():
        if comp == "price":
            out[comp] = dict(zip(("status", "detail"), component_status(comp, value, {}, 2 if changed else 0)), rows={"trade lots with a changed price": changed})
            continue
        sub = lines[lines["line"].isin(COMPONENT_LINES.get(comp, []))]
        rows = {k: int(v) for k, v in sub["source"].value_counts().items()}
        out[comp] = dict(zip(("status", "detail"), component_status(comp, value, rows)), rows=rows)
    return out


def build(frames: dict, flags: pd.DataFrame, can: Canonical, T, fx, basis: str, run_dir: Path, store: Path, walk: dict, ledger_path: Path) -> dict:
    """Writes deal_pnl_view, open_invoices and dq_profile into the run folder; enriches the walk block with the evidence. Returns the manifest's `withheld` block."""
    info = {"n_withheld": 0, "anomaly_type": "scale_slip_x1000", "table": "erp_accounting"}
    sids = set(flags[(flags["anomaly_type"] == info["anomaly_type"]) & (flags["table"] == "erp_accounting")]["source_id"]) if len(flags) else set()
    info["n_withheld"] = len(sids)
    can_w = Canonical(withhold_erp(frames, flags))
    asof.pnl_as_of(can_w, T, fx, basis).to_parquet(run_dir / "deal_pnl_view.parquet", index=False)
    inv = can.as_of(T)["invoices"]
    op = inv[inv["payment_status"] != "Paid"]
    pd.DataFrame(
        {
            "vendor": op["vendor"],
            "vendor_resolved": op["vendor"].isin(set(master_names())),
            "deal_id": op["deal_id"],
            "service": op["service"],
            "invoice_no": op["invoice_no"],
            "invoice_date": op["invoice_date"].astype(str),
            "amount_usd": op["amount_usd"].astype(float),
            "age_days": (pd.Timestamp(T) - pd.to_datetime(op["invoice_date"])).dt.days,
        }
    ).to_parquet(run_dir / "open_invoices.parquet", index=False)
    fcfg = load_yaml("forecasting.yaml")
    series = build_first_release(frames, tuple(fcfg["skip_drop_kinds"]))
    names = [c for c in list(fcfg["series"]) + ["inv_paid_amount", "inv_paid_count"] if c in series.columns]
    tail = series[names].tail(28)
    pd.DataFrame([(n, d.date().isoformat(), float(v)) for n in names for d, v in tail[n].items()], columns=["series", "day", "actual"]).to_parquet(run_dir / "forecast_history.parquet", index=False)
    led = pd.read_parquet(ledger_path)
    led.groupby(["rule", "action"]).size().rename("count").reset_index().to_parquet(run_dir / "dq_profile.parquet", index=False)
    for d in walk.get("deals", []):
        d["evidence"] = walk_evidence(can, frames, d["deal_id"], T, fx, d["components"])
    return info

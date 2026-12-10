"""The bridge from entry netback to final netback with an EXPLICIT residual and a fixed attribution order (config pnl.yaml, row
33 of the log).

Components are measured independently from the cleaned data: price = change in (sale - purchase) between the first and the
latest recorded versions of
the trade lines; fx and reallocation = the ERP postings; freight = latest minus first-recorded freight; demurrage = latest minus
the accrual known at
entry; other = the change of the remaining cost lines. entry and final netback are computed directly, so residual = final -
entry - sum(components)
is a real check (a line the components do not cover shows up in it). Nothing here reads the truth store."""

from __future__ import annotations

import pandas as pd

from deal_finance.pnl.canonical import Canonical
from deal_finance.pnl.deal_view import LINES, all_lines, cost_lines
from deal_finance.settings import load_yaml


def entry_lines(can: Canonical, T, fx, deal_id: str) -> pd.Series:
    """The deal's cost lines AS KNOWN AT ENTRY (config pnl.yaml entry_view). Known lines (freight, storage, inspection, agency):
    the earliest source that has
        the line, at its first recorded amount. Contingent lines (demurrage, claim, fx, reallocation):
        zero unless a posting existed
        when the deal was first recorded."""
    cfg = load_yaml("pnl.yaml")["entry_view"]
    first, cur = can.first(T), can.as_of(T)
    lines = all_lines(first["invoices"], cur["erp"], first["trades"], fx, T)
    lines = lines[lines["deal_id"] == deal_id]
    tr = first["trades"]
    entry_day = tr[tr["deal_id"] == deal_id]["recorded_at"].min()
    out = pd.Series(0.0, index=list(LINES))
    for line in LINES:
        rows = lines[lines["line"] == line]
        if line in cfg["contingent_lines"]:
            rows = rows[rows["recorded_at"] <= entry_day]
        if rows.empty:
            continue
        by_src = rows.groupby("source").agg(day=("recorded_at", "min"), prio=("prio", "min"))
        src = by_src.sort_values(["day", "prio"]).index[0]
        out[line] = rows[rows["source"] == src]["amount"].sum()
    return out


def bridge_for_deal(can: Canonical, deal_id: str, T, fx) -> dict:
    cfg = load_yaml("pnl.yaml")["bridge"]
    cur, first = can.as_of(T), can.first(T)

    def side(tr, kind):
        s = tr[(tr["deal_id"] == deal_id) & (tr["trade_type"] == kind)]
        return float((s["quantity_mt"] * s["price_usd_mt"]).sum()), float(s["quantity_mt"].sum())

    sale_f, q = side(cur["trades"], "Physical Sale")
    pur_f, q_pur = side(cur["trades"], "Physical Purchase")
    sale_e, _ = side(first["trades"], "Physical Sale")
    pur_e, _ = side(first["trades"], "Physical Purchase")
    fin = cost_lines(cur["invoices"], cur["erp"], cur["trades"], fx, T)
    ent = entry_lines(can, T, fx, deal_id)
    fin = fin[fin["deal_id"] == deal_id].groupby("line")["amount"].sum().reindex(LINES).fillna(0.0)
    entry = (sale_e - pur_e - ent.sum()) / q
    final = (sale_f - pur_f - fin.sum()) / q
    comp = {
        "price": ((sale_f - sale_e) - (pur_f - pur_e)) / q,
        "fx": -(fin["fx"] - ent["fx"]) / q,
        "freight": -(fin["freight"] - ent["freight"]) / q,
        "demurrage": -(fin["demurrage"] - ent["demurrage"]) / q,
        "reallocation": -(fin["reallocation"] - ent["reallocation"]) / q,
        "other": -sum(fin[x] - ent[x] for x in ("storage", "inspection", "agency", "claim", "other")) / q,
    }
    ordered = {k: comp[k] for k in cfg["attribution_order"]}
    residual = final - entry - sum(ordered.values())
    return {
        "deal_id": deal_id,
        "as_of": str(T),
        "quantity_mt": q,
        "purchase_quantity_mt": q_pur,
        "quantity_conflict": bool(abs(q - q_pur) > 1.0),
        "entry_netback": entry,
        "final_netback": final,
        "components": ordered,
        "residual": residual,
        "attribution_order": cfg["attribution_order"],
    }


def scenario_deal(frames_trades: pd.DataFrame, name: str = "TERM-0001") -> list:
    """Deals that match a scenario's published spec (commodity, number of lots, lot quantity): found from config and the cleaned
    trades, never the truth."""
    spec = load_yaml("synth_spec.yaml")["scenarios"][name]
    s = frames_trades[
        (frames_trades["dq_use"])
        & (frames_trades["trade_type"] == "Physical Sale")
        & (frames_trades["commodity"] == spec["commodity"])
    ]
    s = s[(s["quantity_mt"] - spec["lot_quantity_mt"]).abs() < 1]
    lots = s.groupby("deal_id")["trade_line_key"].nunique()
    diff = (lots - spec["lots"]).abs()
    # one stray lot (a damaged deal id on a single-version line) is tolerated; the closest match wins
    diff = diff[diff <= 1]
    return sorted(diff[diff == diff.min()].index) if len(diff) else []

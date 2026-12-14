# ruff: noqa: E501
"""The Deal Finance tabs as pure functions (DataFrames and dicts in and out). SYNTHETIC DATA ONLY. Nothing here reads the truth or writes anything."""
from __future__ import annotations

import json

import pandas as pd

ORDER = ["price", "fx", "freight", "demurrage", "reallocation", "other"]


def deal_table(view: pd.DataFrame, default: pd.DataFrame | None = None) -> pd.DataFrame:
    """The portfolio (display view). `changed_by_withholding` marks deals whose margin differs from the default (view off) table."""
    if view.empty:
        return view
    out = view[["deal_id", "state", "quantity_mt", "revenue", "purchase_cost", "total_cost", "gross_margin", "margin_per_tonne"]].copy()
    if default is not None and len(default):
        d = default.set_index("deal_id")["gross_margin"]
        out["changed_by_withholding"] = [bool(abs(g - d.get(i, g)) > 0.5) for i, g in zip(out["deal_id"], out["gross_margin"])]
    return out.sort_values("revenue", ascending=False).reset_index(drop=True)


def distribution(df: pd.DataFrame) -> dict:
    """Where the portfolio stands, before any single deal: median margin per tonne, share of deals with a negative margin, deals not yet final."""
    if df.empty:
        return {}
    return {"median_margin_per_tonne": float(df["margin_per_tonne"].median()), "share_negative": float((df["gross_margin"] < 0).mean()), "negative": int((df["gross_margin"] < 0).sum()),
            "not_final": int((df["state"] != "final").sum()), "deals": int(len(df))}


def totals(df: pd.DataFrame) -> dict:
    if df.empty:
        return {}
    return {"deals": int(len(df)), "quantity_mt": float(df["quantity_mt"].sum()), "revenue": float(df["revenue"].sum()), "gross_margin": float(df["gross_margin"].sum()),
            "changed_by_withholding": int(df["changed_by_withholding"].sum()) if "changed_by_withholding" in df else 0}


def waterfall(deal: dict) -> pd.DataFrame:
    """Entry netback, each component in the attribution order, the unexplained residual, the final netback (USD per tonne). The steps add up to the final figure by construction."""
    entry, final = float(deal["entry_netback"]), float(deal["final_netback"])
    def lab(v):
        return "0.00" if abs(v) < 0.005 else f"{v:+.2f}"

    rows, run = [("Entry netback (booked)", 0.0, entry, 0.0, "total", f"{entry:.2f}")], entry
    for k in [c for c in ORDER if c in deal["components"]]:
        v = float(deal["components"][k])
        rows.append((k.capitalize(), run, run + v, v, "step", lab(v)))
        run += v
    r = float(deal["residual"])
    rows.append(("Unexplained", run, run + r, r, "step", lab(r)))
    rows.append(("Final netback", 0.0, final, 0.0, "total", f"{final:.2f}"))
    df = pd.DataFrame(rows, columns=["step", "start", "end", "delta", "kind", "label"])
    df["colour"] = ["booked/final" if k == "total" else ("no change" if abs(d) < 0.005 else ("decrease" if d < 0 else "increase")) for k, d in zip(df["kind"], df["delta"])]
    return df


ADDS_UP_TOLERANCE = 0.25


def adds_up(deal: dict) -> bool:
    """Run-level arithmetic only: the residual of the bridge is within 0.25 USD/t. It does NOT say the components are right (that needs the truth, which exists on synthetic evaluation worlds only)."""
    return abs(float(deal["residual"])) <= ADDS_UP_TOLERANCE


def walk_sentence(deal: dict) -> str:
    parts = [f"{k} {deal['components'][k]:+.2f}" for k in ORDER if k in deal["components"] and abs(deal["components"][k]) >= 0.005]
    r = float(deal["residual"])
    closes = (f"The bridge adds up (residual {r:+.2f} USD/t): the steps account for the whole change between the booked and the final netback. The steps themselves are NOT checked against the truth."
              if adds_up(deal) else f"The bridge does not add up: {r:+.2f} USD/t of the change is unexplained. The steps themselves are NOT checked against the truth.")
    return (f"Deal {deal['deal_id']} was booked at {deal['entry_netback']:.2f} USD/t and ends at {deal['final_netback']:.2f} USD/t. Steps in USD/t: "
            + (", ".join(parts) if parts else "none") + f". {closes}")


def status_table(deal: dict) -> pd.DataFrame:
    ev = deal.get("evidence") or {}
    rows = [(k.capitalize(), float(deal["components"][k]), ev[k]["status"], ev[k]["detail"]) for k in ORDER if k in ev]
    return pd.DataFrame(rows, columns=["component", "usd_per_tonne", "status", "why"])


def failure_example(results: dict) -> pd.DataFrame:
    ex = results.get("walk_failure_example", {})
    return pd.DataFrame(ex.get("rows", []))


def across_worlds(results: dict) -> pd.DataFrame:
    rows = results.get("walks_closing", {}).get("rows", [])
    return pd.DataFrame([{"state": r["state"], "walks closing": f"{r['closing']} of {r['of']}"} for r in rows])


def review_by_name(queue: pd.DataFrame, top: int = 500) -> pd.DataFrame:
    """Name items grouped by DISTINCT raw name string: one row per string with its proposed canonical name, the lowest confidence and the number of rows it touches."""
    if queue.empty:
        return queue
    q = queue[queue["kind"] == "name"]
    if q.empty:
        return q
    g = q.groupby(["current", "proposed"], dropna=False).agg(rows=("item_id", "count"), confidence=("confidence", "min"), reason=("reason", "first")).reset_index()
    g["band"] = pd.cut(g["confidence"], [-1, 0.85, 0.95, 2], labels=["review (low)", "review (medium)", "review (high)"]).astype(str)
    return g.sort_values("rows", ascending=False).head(top).reset_index(drop=True)


def queue_kinds(queue: pd.DataFrame) -> pd.DataFrame:
    return queue["kind"].value_counts().rename_axis("kind").reset_index(name="items") if len(queue) else queue


ZERO_COLUMNS = ["scan_only_unrecovered", "fan_out_one_to_one", "repeated_pairs_dropped"]


def recon_layers_display(layers: pd.DataFrame) -> pd.DataFrame:
    """The layer table without the columns that are zero in every row (scan-only, fan-out, repeated pairs), unless any of them is non-zero."""
    if layers.empty:
        return layers
    drop = [c for c in ZERO_COLUMNS if c in layers and (layers[c].fillna(0) == 0).all()]
    return layers.drop(columns=drop)


def recon_items_display(items: pd.DataFrame) -> pd.DataFrame:
    """Amounts in USD million with thousands separators; the unit is in the column name; counts with thousands separators."""
    if items.empty:
        return items
    out = pd.DataFrame({"item": items["item"], "amount (USD million)": [f"{v / 1e6:,.1f}" for v in items["amount_usd"]], "rows": [f"{int(n):,}" for n in items["count"]]})
    return out


def describe_rule(rule: str) -> str:
    from finance_views.wording import RULE_TEXT, UNKNOWN_RULE

    return RULE_TEXT.get(rule, UNKNOWN_RULE)


def profile_display(prof: pd.DataFrame) -> pd.DataFrame:
    if prof.empty:
        return prof
    p = prof.sort_values("count", ascending=False)
    return pd.DataFrame({"what the cleaning did": [describe_rule(r) for r in p["rule"]], "rule": p["rule"].to_numpy(), "action": p["action"].to_numpy(), "count": [f"{int(n):,}" for n in p["count"]]})


NO_FLOOR = ("bank_net_usd",)


def forecast_chart_frames(fc: pd.DataFrame, hist: pd.DataFrame | None, series: str) -> tuple:
    """(history, forecast) for one series: the last 28 days of actuals and the forecast with its band; the lower band is clipped at 0 for count and amount series (not for net bank cash)."""
    f = forecast_frame(fc, series).copy()
    f["date"] = pd.to_datetime(f["target_date"])
    if series not in NO_FLOOR:
        f["lo"] = f["lo"].clip(lower=0)
        f["pred"] = f["pred"].clip(lower=0)
    h = pd.DataFrame(columns=["date", "actual"])
    if hist is not None and len(hist):
        h = hist[hist["series"] == series].sort_values("day").tail(28)
        h = pd.DataFrame({"date": pd.to_datetime(h["day"]), "actual": h["actual"].astype(float)})
    return h.reset_index(drop=True), f.reset_index(drop=True)


def recon_view(layers: pd.DataFrame, m: dict) -> dict:
    gl = m.get("recon_to_gl", {})
    allowed = bool(gl.get("dashboard_allowed"))
    text = gl.get("dashboard_text", "")
    return {"layers": layers, "gl_allowed": allowed, "gl_text": text if allowed else (text or "reconciliation to the GL is not shown for this run")}


def forecast_series(fc: pd.DataFrame) -> list:
    if fc.empty:
        return []
    return sorted(s for s in fc["series"].unique())


def forecast_frame(fc: pd.DataFrame, series: str) -> pd.DataFrame:
    f = fc[(fc["series"] == series) & fc["selected"]].sort_values("step")
    return f[["target_date", "pred", "lo", "hi", "model", "interval_basis"]].reset_index(drop=True)


def forecast_explain(fc: pd.DataFrame, series: str) -> str:
    f = fc[(fc["series"] == series) & fc["selected"]]
    if f.empty:
        return ""
    try:
        e = json.loads(f.iloc[0]["explain"])
        return f"{e.get('method')}: {e.get('summary')}"
    except (ValueError, TypeError):
        return str(f.iloc[0]["explain"])


def anomaly_candidates(a: pd.DataFrame, types=None, priorities=None) -> pd.DataFrame:
    if a.empty:
        return a
    f = a
    if types:
        f = f[f["anomaly_type"].isin(types)]
    if priorities:
        f = f[f["investigation_priority"].isin(priorities)]
    rank = {"High": 0, "Medium": 1, "Low": 2}
    f = f.assign(_r=f["investigation_priority"].map(rank).fillna(3)).sort_values(["_r", "financial_impact"], ascending=[True, False]).drop(columns="_r")
    return f[["investigation_priority", "anomaly_type", "deal_id", "transaction_id", "expected_value", "actual_value", "financial_impact", "methods_agreeing", "explanation"]].reset_index(drop=True)


def open_by_vendor(op: pd.DataFrame) -> pd.DataFrame:
    """Open invoices by vendor and age for vendors the names stage resolved to a canonical name (all of them when the table has no `vendor_resolved` column)."""
    if op.empty:
        return op
    if "vendor_resolved" in op:
        op = op[op["vendor_resolved"]]
        if op.empty:
            return op
    bins = pd.cut(op["age_days"], [-10000, 30, 60, 90, 100000], labels=["0-30 days", "31-60", "61-90", "over 90"])
    return op.assign(age=bins.astype(str)).pivot_table(index="vendor", columns="age", values="amount_usd", aggfunc="sum", fill_value=0.0).reset_index()


def unresolved_vendors(op: pd.DataFrame) -> pd.DataFrame:
    """Vendor strings the names stage did not resolve to a canonical name, listed separately: one row per string."""
    if op.empty or "vendor_resolved" not in op:
        return op.iloc[0:0]
    u = op[~op["vendor_resolved"]]
    return u.groupby("vendor").agg(open_invoices=("invoice_no", "count"), amount_usd=("amount_usd", "sum"), oldest_days=("age_days", "max")).reset_index().sort_values("amount_usd", ascending=False).reset_index(drop=True)


def cash_out(fc: pd.DataFrame) -> pd.DataFrame:
    f = fc[(fc["series"] == "inv_paid_amount") & (fc["model"] == "cash_timing")].sort_values("step")
    return f[["target_date", "pred"]].reset_index(drop=True) if len(f) else f

"""Line-level repair of trade rows (Phase 3B step 1): the deal id of a trade line, including single-version lines, and scale
slips in quantity and price that
the checkpoint 1 rule did not correct. Runs AFTER linkage (it uses the L1 links). SYNTHETIC. No truth store is read here.

DEAL ID. For every usable trade row the stage collects proposals from independent views: the voyage the trade lot is linked to
(the modal deal id of that voyage's terminal
events), the other versions of the same trade line, the other lines of the same trade date, counterparty and commodity (the deal
profile), a freight invoice line of the
same quantity (freight rows), and an ERP revenue posting of the same amount (sale rows). A proposal counts only if the proposed
deal is ESTABLISHED. The row is repaired
when at least `deal_sources_needed` views propose the same deal and that deal differs from the row's own; with fewer views the
row is flagged with the proposal.
SCALE. A trade quantity or price about 1000 times (or 1/1000 of) its product's usual level is a suspect. The proposed value is
v/1000 or v*1000; each independent source
that holds a value within tolerance of the proposal agrees (siblings of the deal, terminal quantity, ERP revenue, freight
invoice, benchmark level, contract rate). Two
agreeing sources repair; one source flags with the proposal. Settings: config quality.yaml `lines` (frozen before scoring, log
row 42)."""

from __future__ import annotations

from collections import Counter

import numpy as np
import pandas as pd

TABLE = "ctrm_etrm_trades"


def _modal(values) -> str | None:
    vals = [v for v in values if isinstance(v, str) and v]
    return Counter(vals).most_common(1)[0][0] if vals else None


def _set(std: dict, ledger, queue, table, idx, field, new, action, rule, conf, ev):
    df = std[table]
    before = df.at[idx, field]
    df.at[idx, field] = new
    ledger.add(table, df.at[idx, "source_id"], df.at[idx, "row_key"], field, before, new, action, rule, conf, ev)


def _flag(std: dict, ledger, queue, table, idx, field, proposed, rule, conf, ev, reason):
    df = std[table]
    cur = df.at[idx, field]
    ledger.add(table, df.at[idx, "source_id"], df.at[idx, "row_key"], field, cur, cur, "flag", rule, conf, ev)
    queue.add("line", table, df.at[idx, "source_id"], field, cur, proposed, reason, conf, 0.0, ev)


def _voyage_of(links: pd.DataFrame) -> dict:
    """trade record 'TRD|<key>' -> voyage ids (AUTO and REVIEW L1 links)."""
    out: dict = {}
    if links is not None and len(links):
        l1 = links[(links["link_type"] == "L1") & ~links["inherited"].astype(bool)]
        for a, b in zip(l1["left_record"], l1["right_record"]):
            out.setdefault(str(a).replace("TRD|", ""), []).append(str(b).replace("VOY|", ""))
    return out


def _foreign_rows(use: pd.DataFrame, by_line: dict, tol_rel: float) -> set:
    """Ablation v2 (config lines.deal_id.line_consistency): rows whose trade date, counterparty, commodity or quantity differs
    from their line's reference (the modal value over the line's versions, ties to the earliest recorded) are foreign to it."""
    out = set()
    order = "recorded_at" if "recorded_at" in use.columns else None
    for ix in by_line.values():
        if len(ix) < 2:
            continue
        g = use.loc[ix]
        if order:
            g = g.sort_values(order, kind="stable")
        ref = {}
        for col in ("trade_date", "counterparty", "commodity", "quantity_mt"):
            vals = list(g[col])
            best = max(Counter(vals).values())
            ref[col] = next(v for v in vals if Counter(vals)[v] == best)          # first (earliest) among the most common
        for j in g.index:
            r = g.loc[j]
            qref = float(ref["quantity_mt"])
            q_off = qref > 0 and abs(float(r["quantity_mt"]) - qref) > tol_rel * qref
            other = any(r[c] != ref[c] for c in ("trade_date", "counterparty", "commodity"))
            if other or q_off:
                out.add(j)
    return out


def repair_deal_ids(std: dict, links: pd.DataFrame, cfg: dict, ledger, queue, established: set) -> dict:
    lc = cfg["lines"]["deal_id"]
    need = int(lc["sources_needed"])
    t = std[TABLE]
    te = std["terminal_events"]
    inv, erp = std["invoice_settlement"], std["erp_accounting"]
    voy_of = _voyage_of(links)
    teu = te[te["dq_use"] & (te["voyage_id"].astype(str) != "")]
    voy_deal = {v: _modal(g["deal_id"]) for v, g in teu.groupby("voyage_id")}
    use = t[t["dq_use"]]
    by_line = {k: list(g.index) for k, g in use.groupby("trade_line_key")}
    lcv = lc.get("line_consistency", {}) or {}
    foreign = _foreign_rows(use, by_line, float(lcv["quantity_tolerance_rel"])) if lcv.get("enabled") else set()
    if foreign:
        by_line = {k: [j for j in ix if j not in foreign] or ix for k, ix in by_line.items()}
    line_deal = {k: _modal(use.loc[ix, "deal_id"]) for k, ix in by_line.items()}
    prof: dict = {}
    prof_of: dict = {}
    for k, ix in by_line.items():
        r = use.loc[ix[0]]
        # the line's profile is its first version's (later versions can be damaged)
        prof_of[k] = (r["trade_date"], r["counterparty"], r["commodity"])
        prof.setdefault(prof_of[k], []).append(k)
    fr_inv = inv[inv["dq_use"] & (inv["service"] == "Freight") & (inv["deal_id"].astype(str) != "")]
    rev = erp[erp["dq_use"] & erp["description"].astype(str).eq("Revenue") & (erp["deal_id"].astype(str) != "")]
    counts: Counter = Counter()
    for idx in use.index:
        r = t.loc[idx]
        cur, key = str(r["deal_id"]), r["trade_line_key"]
        views = {}
        if idx not in foreign:                                    # a foreign row does not feed (or use) the key-based views
            v = [voy_deal.get(x) for x in voy_of.get(key, [])]
            d = _modal([x for x in v if x])
            if d:
                views["voyage"] = d
            d = _modal([t.at[j, "deal_id"] for j in by_line[key] if j != idx])
            if d:
                views["versions"] = d
            sib = [k for k in prof[prof_of[key]] if k != key]
            d = _modal([line_deal.get(k) for k in sib])
            if d and len(sib) >= int(lc["profile_min_other_lines"]):
                views["profile"] = d
        if r["trade_type"] == "Freight":
            m = fr_inv[(fr_inv["quantity"] - r["quantity_mt"]).abs() <= float(lc["quantity_tolerance_mt"])]
            ds = set(m["deal_id"])
            if len(ds) == 1:
                views["invoice"] = next(iter(ds))
        elif r["trade_type"] == "Physical Sale":
            m = rev[(rev["amount"] - r["quantity_mt"] * r["price_usd_mt"]).abs() <= float(lc["revenue_tolerance_usd"])]
            ds = set(m["deal_id"])
            if len(ds) == 1:
                views["erp"] = next(iter(ds))
        views = {k: v for k, v in views.items() if v in established}
        if not views:
            continue
        best, n = Counter(views.values()).most_common(1)[0]
        ev = {"views": views, "current": cur, "agree": n}
        if best == cur:
            continue
        if n >= need and not any(v == cur for v in views.values()):
            conf = float(lc["confidence_two"] if n == 2 else lc["confidence_three_or_more"])
            _set(std, ledger, queue, TABLE, idx, "deal_id", best, "repair" if cur else "derive", "lines.deal", conf, ev)
            counts["repaired" if cur else "derived"] += 1
        elif n >= 1:
            _flag(
                std,
                ledger,
                queue,
                TABLE,
                idx,
                "deal_id",
                best,
                "lines.deal",
                float(lc["confidence_one"]),
                ev,
                "a trade line's deal id differs from what its linked views say; not enough independent agreement to repair",
            )
            counts["flagged"] += 1
    return dict(counts)


def _typical(t: pd.DataFrame, field: str) -> dict:
    """Median of a field per (trade type, commodity) over usable rows, robust to the slips themselves."""
    u = t[t["dq_use"] & (t[field] > 0)]
    return {k: float(np.median(g[field])) for k, g in u.groupby(["trade_type", "commodity"])}


def repair_scale(std: dict, links: pd.DataFrame, cfg: dict, ledger, queue) -> dict:
    lc = cfg["lines"]["scale"]
    t = std[TABLE]
    te, inv, erp, feeds = std["terminal_events"], std["invoice_settlement"], std["erp_accounting"], std["price_feeds"]
    voy_of = _voyage_of(links)
    teu = te[te["dq_use"] & (te["event"] == "Loading complete")]
    voy_qty = {v: float(np.median(g["quantity_mt"])) for v, g in teu.groupby("voyage_id") if (g["quantity_mt"] > 0).any()}
    fr_inv = inv[inv["dq_use"] & (inv["service"] == "Freight")]
    rev = erp[erp["dq_use"] & erp["description"].astype(str).eq("Revenue")]
    bench = {}
    f = feeds[feeds["dq_use"] & (feeds["curve_month"] == "M+0") & (feeds["unit"] == "USD/MT")]
    for prod, g in f.groupby("product"):
        bench[prod] = float(np.median(g["price_usd_bbl_or_mt"]))
    counts: Counter = Counter()
    for field in ("quantity_mt", "price_usd_mt"):
        typ = _typical(t, field)
        for idx in t.index[t["dq_use"]]:
            r = t.loc[idx]
            v = float(r[field])
            ref = typ.get((r["trade_type"], r["commodity"]))
            if not (v > 0) or not ref:
                continue
            ratio = v / ref
            lo, hi = float(lc["ratio_band"][0]), float(lc["ratio_band"][1])
            if lo < ratio < hi:
                continue
            proposed = v / 1000.0 if ratio >= hi else v * 1000.0
            if not (lo < proposed / ref < hi):
                continue
            agree = {}
            tol = float(lc["tolerance_rel"])
            sib = t[
                t["dq_use"]
                & (t["deal_id"] == r["deal_id"])
                & (t["trade_type"] == r["trade_type"])
                & (t.index != idx)
                & (t[field] > 0)
            ]
            sv = [x for x in sib[field] if lo < x / ref < hi]
            if (
                sv
                and abs(np.median(sv) - proposed)
                <= (tol if field == "quantity_mt" else float(lc["price_sibling_tolerance_rel"])) * proposed
            ):
                agree["siblings"] = float(np.median(sv))
            if field == "quantity_mt":
                q = [voy_qty[x] for x in voy_of.get(r["trade_line_key"], []) if x in voy_qty]
                if q and abs(q[0] - proposed) <= tol * proposed:
                    agree["terminal"] = q[0]
                if r["trade_type"] == "Freight":
                    m = fr_inv[(fr_inv["deal_id"] == r["deal_id"]) & ((fr_inv["quantity"] - proposed).abs() <= tol * proposed)]
                    if len(m):
                        agree["invoice"] = float(m["quantity"].iloc[0])
                if r["trade_type"] == "Physical Sale" and r["price_usd_mt"] > 0:
                    m = rev[
                        (rev["deal_id"] == r["deal_id"])
                        & ((rev["amount"] - proposed * r["price_usd_mt"]).abs() <= tol * proposed * r["price_usd_mt"])
                    ]
                    if len(m):
                        agree["erp"] = float(m["amount"].iloc[0] / r["price_usd_mt"])
            else:
                if (
                    r["trade_type"] in ("Physical Sale", "Physical Purchase")
                    and r["commodity"] in bench
                    and abs(proposed / bench[r["commodity"]] - 1) <= float(lc["benchmark_band_rel"])
                ):
                    agree["benchmark"] = bench[r["commodity"]]
                if r["trade_type"] == "Freight":
                    cr = fr_inv[fr_inv["deal_id"] == r["deal_id"]]["contract_rate"]
                    if len(cr) and abs(float(cr.median()) - proposed) <= float(lc["price_sibling_tolerance_rel"]) * proposed:
                        agree["contract_rate"] = float(cr.median())
                if r["trade_type"] == "Physical Sale" and r["quantity_mt"] > 0:
                    m = rev[
                        (rev["deal_id"] == r["deal_id"])
                        & ((rev["amount"] - r["quantity_mt"] * proposed).abs() <= tol * r["quantity_mt"] * proposed)
                    ]
                    if len(m):
                        agree["erp"] = float(m["amount"].iloc[0] / r["quantity_mt"])
            ev = {"direction": "high" if ratio >= hi else "low", "typical": ref, "agree": agree, "proposed": proposed}
            q2 = lc.get("linked_quantity_second_source", {}) or {}
            if (
                q2.get("enabled")
                and field == "quantity_mt"
                and len(agree) == 1
                and next(iter(agree)) in q2["linked_sources"]
                and abs(next(iter(agree.values())) - proposed) <= float(q2["tolerance_rel"]) * proposed
            ):
                ev["ablation"] = "linked_quantity_second_source"
                _set(std, ledger, queue, TABLE, idx, field, proposed, "repair", "lines.scale", float(q2["confidence"]), ev)
                counts["repaired_linked_quantity"] += 1
            elif len(agree) >= int(lc["sources_needed"]):
                _set(std, ledger, queue, TABLE, idx, field, proposed, "repair", "lines.scale", float(lc["confidence_two"]), ev)
                counts["repaired"] += 1
            elif agree:
                _flag(
                    std,
                    ledger,
                    queue,
                    TABLE,
                    idx,
                    field,
                    proposed,
                    "lines.scale",
                    float(lc["confidence_one"]),
                    ev,
                    "a scale slip with one agreeing source only",
                )
                counts["flagged_one_source"] += 1
            else:
                _flag(
                    std,
                    ledger,
                    queue,
                    TABLE,
                    idx,
                    field,
                    proposed,
                    "lines.scale",
                    float(lc["confidence_none"]),
                    ev,
                    "about 1000 times the usual level; no agreeing source",
                )
                counts["flagged_no_source"] += 1
    return dict(counts)

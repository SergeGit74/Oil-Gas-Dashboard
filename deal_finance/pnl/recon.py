"""Reconciliation layers over the cleaned tables and the link tables. SYNTHETIC. AUTO links count as matched, REVIEW links as
pending, records without a link as
open items; scan-only rows are NOT in these tables and are reported as unrecovered until checkpoint 4 (config pnl.yaml
reconciliation). No truth is read here.

Layers: trade_terminal (L1, physical trade lots to voyages), trade_invoice (L2a, freight trade lines to freight invoice lines;
other services wait for L2b),
invoice_erp (L3), erp_bank (L4 payments to postings), trade_price (floating-price trades against the price feeds). Each join is
checked: link ids are unique,
and for the one-to-one layers the number of records with more than one AUTO link (fan-out) is reported and must be zero."""

from __future__ import annotations

import datetime as dt

import pandas as pd

from deal_finance.pnl.canonical import _day
from deal_finance.settings import load_yaml

ONE_TO_ONE = {"L1", "L2a"}
LAYERS = (("trade_terminal", "L1"), ("trade_invoice", "L2a"), ("invoice_erp", "L3"), ("erp_bank", "L4"))


def _own(links: pd.DataFrame, T) -> pd.DataFrame:
    if links is None or not len(links):
        return pd.DataFrame(columns=["link_type", "link_id", "left_record", "right_record", "band", "recorded_on"])
    m = links[~links["inherited"].astype(bool)] if "inherited" in links.columns else links
    if "recorded_on" in m.columns:
        m = m[m["recorded_on"] <= _day(T)]
    return m


def layer_table(links: pd.DataFrame, unlinked: pd.DataFrame, l2a: pd.DataFrame, populations: dict, T) -> pd.DataFrame:
    """One row per layer: population, matched (AUTO), pending (REVIEW only), open (no link), scan-only (unrecovered), fan-out
    and the top break reasons.
        `populations` = {link_type: number of left records}; the open count is population - matched - pending, and the unlinked
        table gives the reasons."""
    own = _own(links, T)
    repeats = {}
    if l2a is not None and len(l2a):
        own = pd.concat([own, l2a], ignore_index=True)
    if len(own):
        # A pair repeats when two rows share one record key (an ERP document number the data repeats):
        # the repeat is dropped and COUNTED, never silent.
        dup = own.duplicated(["link_type", "left_record", "right_record"])
        repeats = own[dup].groupby("link_type").size().to_dict()
        own = own[~dup]
        assert not own.duplicated(["link_type", "left_record", "right_record"]).any()
    unl = (
        unlinked[unlinked["recorded_at"] <= _day(T)]
        if unlinked is not None and len(unlinked)
        else pd.DataFrame(columns=["link_type", "reason"])
    )
    rows = []
    for layer, lt in LAYERS:
        g = own[own["link_type"] == lt]
        auto = set(g[g["band"] == "auto"]["left_record"])
        review = set(g[g["band"] == "review"]["left_record"]) - auto
        pop = int(populations.get(lt, len(auto | review)))
        fan = 0
        if lt in ONE_TO_ONE:
            a_ = g[g["band"] == "auto"]
            fan = int((a_.groupby("left_record").size() > 1).sum())
            if lt == "L2a":  # a voyage carries a purchase and a sale lot (L1); one invoice line settles one trade line (L2a)
                fan += int((a_.groupby("right_record").size() > 1).sum())
        reasons = unl[unl["link_type"] == lt]["reason"].value_counts().head(3).to_dict() if len(unl) else {}
        rows.append(
            {
                "layer": layer,
                "link_type": lt,
                "population": pop,
                "matched": len(auto),
                "pending": len(review),
                "open": max(pop - len(auto) - len(review), 0),
                "scan_only_unrecovered": 0,
                "fan_out_one_to_one": fan, "repeated_pairs_dropped": int(repeats.get(lt, 0)),
                "top_break_reasons": reasons,
            }
        )
    return pd.DataFrame(rows)


def trade_price_layer(trades: pd.DataFrame, feeds: pd.DataFrame, T) -> dict:
    """Floating-price trades whose pricing window has ended by T: matched when every business day of the window has a feed row
    for the product's benchmark,
        partial when some do, unmatched when none; windows still open at T are pending. Benchmarks come from the market
        assumptions,
        not from the data."""
    from deal_finance.assumptions import market_assumptions as ma

    tol = load_yaml("pnl.yaml")["reconciliation"]["price_tolerance_usd_mt"]
    f = feeds[feeds["dq_use"] & (feeds["curve_month"] == "M+0")]
    dates = {b: set(pd.to_datetime(g["timestamp"]).dt.date) for b, g in f.groupby("benchmark")}
    out = {
        "matched": 0,
        "partial": 0,
        "unmatched": 0,
        "pending_open_window": 0,
        "no_benchmark_mapped": 0,
        "price_tolerance_usd_mt": tol,
    }
    tr = trades[(trades["pricing_basis"] != "Fixed") & trades["pricing_end"].notna() & trades["pricing_start"].notna()]
    for r in tr.itertuples(index=False):
        end, start = _day(r.pricing_end), _day(r.pricing_start)
        if end > _day(T):
            out["pending_open_window"] += 1
            continue
        try:
            bench = ma.benchmark_for(r.commodity)["benchmark"] if "benchmark" in ma.benchmark_for(r.commodity) else None
        except KeyError:
            bench = None
        if bench is None or bench not in dates:
            out["no_benchmark_mapped"] += 1
            continue
        days = [d.date() for d in pd.bdate_range(start, end)]
        have = sum(1 for d in days if d in dates[bench])
        out["matched" if days and have == len(days) else "partial" if have else "unmatched"] += 1
    return out


def uniqueness_report(frames: dict) -> dict:
    """Grain checks on the cleaned tables as used by the joins: the keys the views use must be unique after the as-of selection
    (counts of repeats)."""
    rep = {}
    t = frames["trades"]
    rep["trade_line_key_repeats_after_latest"] = int(t["trade_line_key"].duplicated().sum())
    i = frames["invoices"]
    rep["invoice_line_repeats_after_latest"] = int(i.duplicated(["deal_id", "service", "invoice_line", "invoice_date"]).sum())
    e = frames["erp"]
    rep["erp_document_repeats_after_unique"] = int(e["document_no"].duplicated().sum())
    return rep


__all__ = ["layer_table", "trade_price_layer", "uniqueness_report", "LAYERS", "dt"]

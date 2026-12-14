"""Phase 5: one detection sweep over the cleaned state as of a day. Input = the frames of a quality run (pnl.canonical.load_clean), the price feeds and, optionally, the ledger of the run. No truth is read."""

# ruff: noqa: E501
from __future__ import annotations

import pandas as pd

from deal_finance.anomaly import rules, rules2, rules3, statistical
from deal_finance.anomaly.unify import unify
from deal_finance.pnl.canonical import Canonical
from deal_finance.settings import load_yaml


def detect(frames: dict, prices: pd.DataFrame, T, fx, run_id: str = "p5", cfg: dict | None = None, ledger_dups: pd.DataFrame | None = None, only: tuple | None = None) -> pd.DataFrame:
    cfg = cfg or load_yaml("anomaly.yaml")
    can = Canonical(frames)
    cur = can.as_of(T)
    inv, erp, tr = cur["invoices"], cur["erp"], cur["trades"]

    def on(k):
        return only is None or k in only

    parts = []
    if on("r1"):
        parts.append(rules.r1_x1000_slip(inv, erp, tr, cfg, fx, T))
    if on("r2"):
        parts.append(rules.r2_amount_vs_quantity_rate(inv, cfg))
    if on("r3"):
        parts.append(rules.r3_rate_vs_contract(inv, cfg))
    if on("r4"):
        parts.append(rules2.r4_wrong_deal(inv, tr, cfg))
    if on("r5"):
        parts.append(rules2.r5_wrong_period(inv, erp, cfg, fx, T))
    if on("r6"):
        parts.append(rules2.r6_duplicates(inv, cfg))
        if ledger_dups is not None:
            parts.append(rules2.r6_ids_view(ledger_dups, set(), set()))
    if on("r7"):
        parts.append(rules2.r7_reallocation(erp, cfg))
    if on("r8"):
        parts.append(rules2.r8_related_party(tr, prices, cfg))
    if on("r9"):
        iv = frames["invoices"]
        iv = iv[iv["recorded_at"] <= pd.Timestamp(T).date()]
        bk = frames["bank"]
        bk = bk[bk["recorded_at"] <= pd.Timestamp(T).date()]
        parts.append(rules3.r9_payment_timing(iv, bk, cfg, T, tr))
    if on("stat"):
        parts.append(statistical.stat_rate_vs_vendor(inv, cfg))
        parts.append(statistical.stat_class_level(inv, erp, cfg, fx, T))
    return unify(parts, cfg, run_id)

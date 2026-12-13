"""Phase 4 item 4a: ERP accrual/reversal pairing and posting identity that do not rely on the document-number string. SYNTHETIC. No truth is read.
Behind the switch pnl.yaml erp_pairing.enabled (OFF until accepted; `OVERRIDE` lets an evaluation run both ways in one process).

Why: deal_view paired an accrual with its reversal by the "-REV" suffix of the document number, and the as-of view kept ONE row per document number. In the clean
world every ERP document number is unique, but a damaged number is blank (133 of 6,910 rows on one dev world) or collides with another posting's (60 numbers over
252 rows), and each such collision silently dropped a different posting; a reversal that lost its suffix was counted as an ordinary posting.
Rule (config): pairs by the number are kept when the two rows agree on the content (same deal, currency, description, G/L account, opposite debit/credit, equal amount within
tolerance). Rows left unpaired are paired by CONTENT: the later row of the opposite sign with an equal amount, posted within max_lag_days after the earlier one, one to one,
nearest date first. The as-of view keeps one row per (document number AND content): a repeated number with different content is two postings."""

# ruff: noqa: E501

from __future__ import annotations

import pandas as pd

from deal_finance.settings import load_yaml

OVERRIDE: bool | None = None


def settings() -> dict:
    return load_yaml("pnl.yaml").get("erp_pairing", {}) or {}


def enabled() -> bool:
    return bool(settings().get("enabled")) if OVERRIDE is None else bool(OVERRIDE)


def _consistent(a, r, tol_rel: float, tol_abs: float) -> bool:
    return (
        a.deal_id == r.deal_id
        and a.currency == r.currency
        and a.description == r.description
        and a.dr_cr != r.dr_cr
        and abs(abs(float(a.amount)) - abs(float(r.amount))) <= max(tol_abs, tol_rel * abs(float(a.amount)))
    )


def pairs(erp: pd.DataFrame) -> tuple[dict, dict]:
    """Returns (by_number, by_content): each maps a reversal's source_id to its accrual's source_id."""
    cfg = settings()
    tol_rel, tol_abs, lag = float(cfg["amount_tolerance_rel"]), float(cfg["amount_tolerance_usd"]), int(cfg["max_lag_days"])
    d = erp[erp["deal_id"].astype(str) != ""]
    d = d[d["description"].isin(cfg["paired_descriptions"])]
    by_num_doc = {}
    for r in d.itertuples(index=False):
        by_num_doc.setdefault(str(r.document_no), []).append(r)
    by_number, used = {}, set()
    for r in d.itertuples(index=False):
        n = str(r.document_no)
        if n.endswith("-REV"):
            for a in by_num_doc.get(n[:-4], []):
                if a.source_id not in used and _consistent(a, r, tol_rel, tol_abs):
                    by_number[r.source_id] = a.source_id
                    used.update((a.source_id, r.source_id))
                    break
    rest = d[~d["source_id"].isin(used)].copy()
    rest["_pd"] = pd.to_datetime(rest["posting_date"])
    rest = rest.sort_values(["_pd", "source_id"], kind="stable")
    by_content: dict = {}
    taken: set = set()
    for _, g in rest.groupby(["deal_id", "currency", "description", "gl_account"], sort=False):
        rows = list(g.itertuples(index=False))
        for j, r in enumerate(rows):                                  # a candidate reversal: look back for the nearest unpaired earlier posting of the opposite sign
            if r.source_id in taken:
                continue
            for a in reversed(rows[:j]):
                gap = (pd.Timestamp(r.posting_date) - pd.Timestamp(a.posting_date)).days
                if gap > lag:
                    break
                if a.source_id not in taken and _consistent(a, r, tol_rel, tol_abs):
                    by_content[r.source_id] = a.source_id
                    taken.update((a.source_id, r.source_id))
                    break
    return by_number, by_content

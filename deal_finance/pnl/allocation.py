"""Versioned allocation bases (config/allocation_bases/v1.yaml, v2.yaml). A SHARED cost is a cost line that has a vendor but no
deal id; it is split across the
deals that the same vendor also serves: v1 by loaded volume, v2 by days in use (invoice quantity in DAY units for the vendor,
volume as the fallback). The rest
of a cost (already booked to a deal) is never split. A P&L figure always names its basis. SYNTHETIC; to validate with a
practitioner (docs/DOMAIN_ASSUMPTIONS.md)."""

from __future__ import annotations

import pandas as pd

from deal_finance.settings import load_yaml


def basis(version: str) -> dict:
    return load_yaml(f"allocation_bases/{version}.yaml")


def allocate_shared(shared: pd.DataFrame, served: pd.DataFrame, version: str) -> tuple:
    """`shared`: rows (vendor, line, amount). `served`: rows (deal_id, vendor, quantity_mt, days) for the deals each vendor also
    serves.
        Returns (allocated rows [deal_id, vendor, line, amount, basis, share], unallocated rows). The allocated amounts add up to
        the shared amount per row."""
    b = basis(version)
    rule = b["rule"]
    out, left = [], []
    for r in shared.itertuples(index=False):
        s = served[served["vendor"] == r.vendor]
        if s.empty or r.line not in b["applies_to"]:
            left.append(
                {
                    "vendor": r.vendor,
                    "line": r.line,
                    "amount": r.amount,
                    "reason": "no deal served by this vendor" if s.empty else "line not in the basis",
                }
            )
            continue
        w = s["quantity_mt"].astype(float)
        if rule == "by_days" and (s["days"].fillna(0) > 0).all():
            w = s["days"].astype(float)
        share = w / w.sum()
        for d, sh in zip(s["deal_id"], share):
            out.append(
                {
                    "deal_id": d,
                    "vendor": r.vendor,
                    "line": r.line,
                    "amount": float(r.amount) * float(sh),
                    "basis": version,
                    "share": float(sh),
                }
            )
    return pd.DataFrame(out, columns=["deal_id", "vendor", "line", "amount", "basis", "share"]), pd.DataFrame(
        left, columns=["vendor", "line", "amount", "reason"]
    )

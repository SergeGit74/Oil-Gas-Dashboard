"""Phase 5: the WITHHELD-FLAG VIEW (off by default; a DIAGNOSTIC for the 4a decision, never a repair). `withhold_erp` returns copies of the frames in which the ERP postings flagged as a x1000 slip are not used
(dq_use False), so a deal view built from them leaves those postings out. The cleaned state itself is not changed."""

# ruff: noqa: E501

from __future__ import annotations

import pandas as pd


def withhold_erp(frames: dict, flags: pd.DataFrame, anomaly_type: str = "scale_slip_x1000") -> dict:
    out = dict(frames)
    sids = set(flags[(flags["anomaly_type"] == anomaly_type) & (flags["table"] == "erp_accounting")]["source_id"]) if len(flags) else set()
    erp = frames["erp"].copy()
    erp.loc[erp["source_id"].isin(sids), "dq_use"] = False
    out["erp"] = erp
    return out

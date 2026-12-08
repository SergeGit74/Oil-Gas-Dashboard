"""Aggregate profile of the six sample files: vocabulary sizes, per-file defect counts and the weekday pattern. It reads the
files and reports numbers only; no row values are copied. The counts calibrate the mess rates (file 06 is used for nothing
else) and let tests confirm that the profile in docs/DATA_PROFILE.md and the brief is reproduced."""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pandas as pd

from deal_finance.ingestion.discovery import discover


def _read(path) -> pd.DataFrame:
    return pd.read_csv(path, dtype=str, keep_default_na=False)


def _num(s: pd.Series) -> pd.Series:
    return pd.to_numeric(s.replace("", None), errors="coerce")


def profile_samples(folder=None) -> dict:
    found = discover(folder)
    if found.missing_sources:
        raise FileNotFoundError(f"sample files missing for: {found.missing_sources}")
    f = {name: _read(paths[0]) for name, paths in found.classified.items()}
    t, e, i, b, v, p = (f[k] for k in ("ctrm_etrm_trades", "erp_accounting", "invoice_settlement", "bank_statements",
                                       "terminal_events", "price_feeds"))
    out = {"rows": {k: int(len(x)) for k, x in f.items()}}
    ps = pd.to_datetime(t["pricing_start"], errors="coerce")
    pe = pd.to_datetime(t["pricing_end"].replace("", None), errors="coerce")
    out["trades"] = {"blank_ids": int((t["trade_id"] == "").sum()), "exact_duplicate_rows": int(t.duplicated().sum()),
                     "pricing_end_before_start": int((pe < ps).sum()), "pricing_end_blank": int((t["pricing_end"] == "").sum()),
                     "quantity_over_1e7": int((_num(t["quantity_mt"]) > 1e7).sum()),
                     "weekday_counts_mon_to_sun": [int(x) for x in pd.to_datetime(t["trade_date"]).dt.dayofweek.value_counts()
                                                   .reindex(range(7), fill_value=0)]}
    pm = pd.to_datetime(e["posting_date"]).dt.strftime("%Y-%m")
    amt = _num(e["amount"])
    out["erp"] = {"period_differs_from_posting_month": int((pm != e["period"]).sum()), "negative_amounts": int((amt < 0).sum()),
                  "reversal_documents": int(e["document_no"].str.contains("REV").sum()),
                  "amount_under_1000": int((amt.abs() < 1000).sum())}
    q, r, a, c = (_num(i[x]) for x in ("quantity", "rate", "amount_usd", "contract_rate"))
    out["invoices"] = {"blank_invoice_no": int((i["invoice_no"] == "").sum()),
                       "duplicate_invoice_no": int(i["invoice_no"][i["invoice_no"] != ""].duplicated().sum()),
                       "negative_amounts": int((a < 0).sum()), "amount_off_qty_x_rate_over_1pct":
                           int(((a - q * r).abs() > 0.01 * (q * r).abs()).sum()),
                       "rate_off_contract_over_20pct": int(((r - c).abs() / c > 0.2).sum())}
    out["bank"] = {"blank_deal_id": int((b["deal_id"] == "").sum()), "blank_reference": int((b["reference"] == "").sum()),
                   "account_currency_mismatch": int((b["account"].str[:3] != b["currency"]).sum()),
                   "amount_over_1e8": int((_num(b["amount"]) > 1e8).sum())}
    hrs, lay = _num(v["actual_operation_hr"]), _num(v["laytime_allowed_hr"])
    out["terminal"] = {"blank_event_time": int((v["event_time"] == "").sum()), "negative_hours": int((hrs < 0).sum()),
                       "quantity_over_1e7": int((_num(v["quantity_mt"]) > 1e7).sum()), "over_laytime": int((hrs > lay).sum())}
    pv = _num(p["price_usd_bbl_or_mt"])
    out["prices"] = {"duplicate_keys": int(p.duplicated(["timestamp", "benchmark", "product"]).sum()),
                     "unknown_benchmark": int((p["benchmark"] == "UNKNOWN").sum()),
                     "missing_quality_flag": int((p["quality_flag"] == "MISSING").sum()), "value_over_1e4": int((pv > 1e4).sum()),
                     "internal_snapshot_marked_official": int(((p["source"] == "Internal snapshot") &
                                                               (p["assessment_type"] == "Official")).sum()),
                     "median_usd_bbl": float(pv[p["unit"] == "USD/BBL"].median()),
                     "median_usd_mt": float(pv[p["unit"] == "USD/MT"].median())}
    return out


def write_profile(folder, out_path) -> dict:
    prof = profile_samples(folder)
    prof["profiled_on"] = dt.date.today().isoformat()
    path = Path(out_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(prof, indent=2, sort_keys=True), encoding="utf-8")
    return prof

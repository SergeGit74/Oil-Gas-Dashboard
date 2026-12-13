"""Phase 4 look-ahead sensitivity (evaluation code): the day-d rows cleaned by the DAILY run (42-day window, no state table; the system as it stood on day d) against the same rows in the ONE full
run the scored series come from, at weekly origins of one built world. Reported: rows on the day, rows whose key fields differ, and the first-release value of the day in the daily and the full run.
Usage: python -m deal_finance.evaluation.phase4_lookahead --world DIR --out FILE --first-origin N"""

# ruff: noqa: E501
from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path

import pandas as pd

from deal_finance.evaluation.link_report import build_world
from deal_finance.evaluation.phase4_world import STAGES
from deal_finance.forecasting.series import ENTITY_KEYS, first_rows
from deal_finance.pnl.canonical import load_clean, quarantine
from deal_finance.quality.run import run_quality

FIELDS = {"invoices": ["amount_usd", "deal_id", "invoice_no", "invoice_line", "payment_status", "vendor", "dq_use"], "bank": ["amount", "currency", "debit_credit", "deal_id", "dq_use"],
          "erp": ["amount", "currency", "deal_id", "document_no", "dq_use"]}
TABLE = {"invoices": "invoice_settlement", "bank": "bank_statements", "erp": "erp_accounting"}


def _values(inv, bank, erp) -> dict:
    ub, ue = bank[bank["currency"] == "USD"], erp[erp["currency"] == "USD"]
    return {"inv_count": float(len(inv)), "inv_amount": float(inv["amount_usd"].sum()), "bank_count": float(len(bank)), "bank_in_usd": float(ub[ub["debit_credit"] == "C"]["amount"].sum()),
            "bank_out_usd": float(ub[ub["debit_credit"] == "D"]["amount"].sum()), "erp_count": float(len(erp)), "erp_amount_usd": float(ue["amount"].abs().sum())}


def run(world: Path, out: Path, first_origin: int = 21, step: int = 7) -> dict:
    info = json.loads((world / "world_info.json").read_text(encoding="utf-8"))
    eng, d_base, d_last, gen, indep = build_world(info["profile"], info["seed"], world, baseline_days=info["baseline_days"])
    full = load_clean(world / "state")
    firsts = {k: first_rows(full[k], ENTITY_KEYS[k]) for k in ("invoices", "bank", "erp")}
    s0 = min(firsts["invoices"]["recorded_at"])
    days = sorted(d for d in {r for r in firsts["invoices"]["recorded_at"] if r >= s0})
    origins = days[first_origin::step]
    rows = []
    for d in origins:
        res = run_quality(eng.root, None, run_id=f"daily{d}", stages=STAGES, fx_table=indep, mode="daily", day=d if isinstance(d, dt.date) else d.date())
        daily = {k: res["std"][TABLE[k]] for k in TABLE}
        frames = {"invoices": daily["invoices"].copy(), "bank": daily["bank"].copy(), "erp": daily["erp"].copy(), "trades": pd.DataFrame({"dq_use": [], "quantity_mt": [], "price_usd_mt": [], "source_id": []})}
        quarantine(frames)
        rec = {"day": str(d), "tables": {}}
        sets = {}
        for k in ("invoices", "bank", "erp"):
            ids = set(firsts[k][firsts[k]["recorded_at"] == d]["source_id"])
            fd = frames[k][frames[k]["source_id"].isin(ids)]
            ff = full[k][full[k]["source_id"].isin(ids)]
            sets[k] = (fd[fd["dq_use"]], ff[ff["dq_use"]])
            m = fd.merge(full[k][["source_id"] + FIELDS[k]], on="source_id", suffixes=("", "_full"))
            diff = pd.Series(False, index=m.index)
            for c in FIELDS[k]:
                a, b = m[c], m[c + "_full"]
                diff |= ~((a == b) | (a.isna() & b.isna()))
            rec["tables"][k] = {"first_release_rows_full": int(len(ids)), "rows_in_daily_output": int(len(fd)), "rows_with_a_differing_key_field": int(diff.sum())}
        vd, vf = _values(*[sets[k][0] for k in ("invoices", "bank", "erp")]), _values(*[sets[k][1] for k in ("invoices", "bank", "erp")])
        rec["values"] = {k: {"daily": vd[k], "full": vf[k]} for k in vd}
        rows.append(rec)
    res = {"world": info, "origins": rows}
    out.write_text(json.dumps(res, indent=1, default=str), encoding="utf-8")
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--world", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--first-origin", type=int, default=21)
    a = ap.parse_args(argv)
    r = run(Path(a.world), Path(a.out), a.first_origin)
    print("done", len(r["origins"]), "origins")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

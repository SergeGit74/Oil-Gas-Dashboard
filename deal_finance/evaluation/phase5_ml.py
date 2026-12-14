"""Phase 5 ML ablation (evaluation code, dev worlds only: the fresh worlds' truth directories were deleted): an Isolation Forest on engineered ratio features of the latest invoice lines. It is kept only if it finds PLANTED
invoice anomalies (amount vs quantity x rate, rate vs contract, wrong deal, wrong period, duplicate) that the rule layer missed, with at most 5% of its flags falling on lines that are neither planted nor flagged by a rule.
Usage: python -m deal_finance.evaluation.phase5_ml --world DIR"""

# ruff: noqa: E501
from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest
from sklearn.preprocessing import StandardScaler

from deal_finance.evaluation.phase5_eval import _entity_maps, planted_entities, run_state
from deal_finance.pnl.canonical import Canonical, load_clean


def features(inv: pd.DataFrame) -> pd.DataFrame:
    d = inv[(inv["quantity"] > 0) & (inv["rate"] > 0) & (inv["amount_usd"] > 0)].copy()
    d["f_amount_ratio"] = np.log10(d["amount_usd"] / (d["quantity"] * d["rate"]))
    d["f_rate_ratio"] = np.log10(d["rate"] / d["contract_rate"].where(d["contract_rate"] > 0, d["rate"]))
    d["f_log_amount"] = np.log10(d["amount_usd"])
    med = d.groupby(["vendor", "service"])["rate"].transform("median")
    d["f_vendor_rate"] = np.log10(d["rate"] / med)
    d["f_log_qty"] = np.log10(d["quantity"])
    return d


def run(world: Path, contamination: float = 0.05, seed: int = 0) -> dict:
    info = json.loads((world / "world_info.json").read_text(encoding="utf-8"))
    T = pd.Timestamp(info["last_built_day"]).date()
    from deal_finance.evaluation.phase5_eval import _fx

    flags, f = run_state(world, "state", T, _fx())
    cf = load_clean(world / "state_clean")
    emap = _entity_maps(cf)
    planted = [p for p in planted_entities(world / "synth", emap) if p["table"] == "invoice_settlement"]
    inv = Canonical(f).as_of(T)["invoices"]
    d = features(inv)
    cols = [c for c in d.columns if c.startswith("f_")]
    X = StandardScaler().fit_transform(d[cols].to_numpy())
    sc = -IsolationForest(n_estimators=200, contamination=contamination, random_state=seed).fit(X).score_samples(X)
    thr = np.quantile(sc, 1 - contamination)
    ml = d[sc >= thr]
    rule_sids = set(flags[flags["table"] == "invoice_settlement"]["source_id"])
    planted_ents = {e for p in planted for e in p["entities"]}
    ent = lambda s: emap["invoice_settlement"].get(s)  # noqa: E731
    ml_ents = {ent(s) for s in ml["source_id"]}
    rule_ents = {ent(s) for s in rule_sids}
    found_by_ml = planted_ents & ml_ents
    missed_by_rules = planted_ents - rule_ents
    new = found_by_ml & missed_by_rules
    neither = [e for e in ml_ents if e not in planted_ents and e not in rule_ents]
    return {"world": info, "invoice_lines": int(len(d)), "ml_flags": int(len(ml)), "planted_invoice_entities": len(planted_ents), "found_by_ml": len(found_by_ml), "missed_by_rules": len(missed_by_rules),
            "planted_found_by_ml_and_missed_by_rules": len(new), "ml_flags_on_lines_neither_planted_nor_rule_flagged": len(neither), "false_share": len(neither) / max(len(ml_ents), 1),
            "rule_flagged_invoice_entities": len(rule_ents), "date": dt.date.today().isoformat()}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--world", required=True)
    a = ap.parse_args(argv)
    print(json.dumps(run(Path(a.world))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Phase 3C: one world, five data states, the bridge and the data-quality scores on each (evaluation code; the only truth reads are the
mess scoring in lines_eval and the planted walk decomposition from the published scenario spec). One world per process.

States (all from the same world; the line-level stage is applied to copies of one pre-lines state):
  raw    standardised tables and the checkpoint 1 rules only (no names, ids, deals, links or lines stages)
  v1     the Phase 3B cleaned data (the lines stage with its frozen rules)
  v2     v1 + ablation v2 (line consistency for deal ids)
  q      v1 + ablation q (a linked quantity counts as the second source for a quantity slip)
  v2q    both ablations
Per state and as-of day: the walk (components, gate), the mean absolute error of each component against the planted decomposition, the
silent-failure figures (broad and narrow definitions), and per ablation the lines scores.
Usage: python -m deal_finance.evaluation.phase3c_report --profile realistic_rates --seed 31 --out DIR"""

# ruff: noqa: E501  (report text lines)
from __future__ import annotations

import argparse
import copy
import json
import shutil
import time
from pathlib import Path

import numpy as np
import pandas as pd

from deal_finance.assumptions import market_assumptions as ma
from deal_finance.evaluation.lines_eval import score_lines
from deal_finance.evaluation.link_report import HEADLINE_STAGES, build_world
from deal_finance.evaluation.phase3_report import _bridge
from deal_finance.pnl.canonical import Canonical, load_clean
from deal_finance.quality.deals import Profiles
from deal_finance.quality.lines import repair_deal_ids, repair_scale
from deal_finance.quality.run import quality_config, run_quality
from deal_finance.settings import load_yaml

COMPONENTS = ("price", "fx", "freight", "demurrage", "reallocation", "other")
VARIANTS = {
    "v1": (False, False),
    "v2": (True, False),
    "q": (False, True),
    "v2q": (True, True),
}


def _write_state(std: dict, ledger, queue, links_out: dict, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    for t, df in std.items():
        df.assign(**{c: df[c].map(lambda x: None if x is pd.NaT else x) for c in df.columns if df[c].dtype == object}).to_parquet(
            out / f"std_{t}.parquet", engine="pyarrow"
        )
    ledger.write(out / "dq_ledger.parquet")
    queue.write(out / "review_queue.parquet")
    if links_out is not None:
        links_out["links"].to_parquet(out / "dq_links.parquet", engine="pyarrow", index=False)
        links_out["unlinked"].to_parquet(out / "dq_unlinked.parquet", engine="pyarrow", index=False)


def _derive_line_key(t: pd.DataFrame) -> None:
    """The raw state skips the ids stage, which derives trade_line_key; derive it the same way (the trade id, or a hash of the key columns)."""
    import hashlib
    import re

    from deal_finance.quality.ids import SPECS

    pat = re.compile(r"^TR-\d+$")
    cols = SPECS["ctrm_etrm_trades"]["key"]
    t["trade_line_key"] = [
        tid if pat.match(tid) else "LK-" + hashlib.sha1("|".join(str(t.at[i, c]) for c in cols).encode()).hexdigest()[:10]
        for i, tid in zip(t.index, t["trade_id"])
    ]


def narrow_flags(f: dict, ledger_rows: list, deal_id: str, day, b: dict, fields: list) -> list:
    """The narrow definition (config pnl.yaml silent_failure): the bridge's own flags, or a ledger flag on a walk-relevant field of one of
    the walk's OWN input rows (the deal's trade, invoice and ERP rows recorded on or before the as-of day)."""
    if not deal_id:
        return ["scenario deal not found"]
    out = []
    if b.get("quantity_conflict"):
        out.append("quantity conflict")
    q = f["quarantined"]
    own = {}
    for k, df in (("ctrm_etrm_trades", f["trades"]), ("invoice_settlement", f["invoices"]), ("erp_accounting", f["erp"])):
        d = df[(df["deal_id"] == deal_id) & (df["recorded_at"] <= day)]
        own[k] = set(d["source_id"])
    if len(q) and any(sid in own.get(t, set()) for t, sid in zip(q["table"], q["source_id"])):
        out.append("quarantined value on the walk's rows")
    hit = {
        (r["table"], r["field"])
        for r in ledger_rows
        if r["action"] == "flag" and r["field"] in fields and r["source_id"] in own.get(r["table"], set())
    }
    if hit:
        out.append("ledger flag on the walk's own input rows: " + ", ".join(sorted(f"{t}.{c}" for t, c in hit)))
    return out


def _walks(f, can, queue_df, ledger_rows, days, fx, want, cfg, fields) -> dict:
    out = {}
    for label, day in days:
        b = _bridge(can, f, queue_df, day, fx, want, cfg)
        comps = b.get("components")
        if comps:
            err = {k: abs(comps[k] - want[k]) for k in COMPONENTS}
            b["abs_error"] = err
            b["mae"] = float(np.mean(list(err.values())))
        b["narrow_flags"] = [] if b.get("gate_pass") else narrow_flags(f, ledger_rows, b.get("deal_id"), day, b, fields)
        b["silent_failure_broad"] = bool((not b.get("gate_pass")) and not b.get("flags"))
        b["silent_failure_narrow"] = bool((not b.get("gate_pass")) and not b["narrow_flags"])
        out[label] = b
    return out


def phase3c_world(profile: str, seed: int, out: Path, keep: bool = False) -> dict:
    t0 = time.time()
    work = out / f"p3c_{profile}_{seed}"
    eng, d_base, d_last, gen, indep = build_world(profile, seed, work)
    fx = ma.fx_table(gen["valid_date"].min(), gen["valid_date"].max(), gen["valid_date"].min(), 7)
    bcfg = load_yaml("pnl.yaml")["bridge"]
    fields = load_yaml("pnl.yaml")["silent_failure"]["narrow_flag_fields"]
    planted = load_yaml("synth_spec.yaml")["scenarios"]["TERM-0001"]["planted_margin_impact_usd_mt"]
    want = {
        "price": planted["price_pricing_period"],
        "fx": planted["fx"],
        "freight": planted["freight_provisional_to_actual"],
        "demurrage": planted["late_demurrage"],
        "reallocation": planted["cost_reallocation"],
        "other": 0.0,
    }
    days = (("baseline_end", d_base), ("last_built_day", d_last))
    res = {"profile": profile, "seed": seed, "as_of": {k: str(v) for k, v in days}, "states": {}, "lines_scores": {}}

    def analyse(name, std_dir, ledger_rows):
        f = load_clean(std_dir)
        can = Canonical(f)
        queue_df = pd.read_parquet(std_dir / "review_queue.parquet")
        res["states"][name] = _walks(f, can, queue_df, ledger_rows, days, fx, want, bcfg, fields)

    # raw: standardised + checkpoint 1 rules only
    raw_dir = work / "state_raw"
    r = run_quality(eng.root, None, run_id="raw", stages=(), fx_table=indep)
    _derive_line_key(r["std"]["ctrm_etrm_trades"])
    _write_state(r["std"], r["ledger"], r["queue"], None, raw_dir)
    analyse("raw", raw_dir, r["ledger"].rows)
    del r
    # one pre-lines state, then the four variants of the lines stage on copies of it
    base = run_quality(eng.root, None, run_id="base", stages=HEADLINE_STAGES, fx_table=indep)
    base_cfg = quality_config()
    est = Profiles(base["std"], base_cfg, None, None).established
    res["seconds_base"] = round(time.time() - t0, 1)
    for name, (v2, q) in VARIANTS.items():
        cfg = copy.deepcopy(base_cfg)
        cfg["lines"]["deal_id"]["line_consistency"]["enabled"] = v2
        cfg["lines"]["scale"]["linked_quantity_second_source"]["enabled"] = q
        std = {t: df.copy() for t, df in base["std"].items()}
        ledger, queue = copy.deepcopy(base["ledger"]), copy.deepcopy(base["queue"])
        counts = {
            "deal_id": repair_deal_ids(std, base["links"]["links"], cfg, ledger, queue, est),
            "scale": repair_scale(std, base["links"]["links"], cfg, ledger, queue),
        }
        d = work / f"state_{name}"
        _write_state(std, ledger, queue, base["links"], d)
        run = {"std": std, "ledger": ledger, "queue": queue}
        res["lines_scores"][name] = {"counts": counts, "score": score_lines(run, eng.root)}
        analyse(name, d, ledger.rows)
    res["seconds"] = round(time.time() - t0, 1)
    out.mkdir(parents=True, exist_ok=True)
    (out / f"phase3c_{profile}_{seed}.json").write_text(json.dumps(res, indent=1, default=str), encoding="utf-8")
    if not keep:
        shutil.rmtree(work, ignore_errors=True)
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Phase 3C: score one world on five data states")
    ap.add_argument("--profile", required=True)
    ap.add_argument("--seed", required=True, type=int)
    ap.add_argument("--out", required=True)
    ap.add_argument("--keep", action="store_true")
    a = ap.parse_args(argv)
    r = phase3c_world(a.profile, a.seed, Path(a.out), a.keep)
    print(
        "done",
        a.profile,
        a.seed,
        r["seconds"],
        "s",
        json.dumps({k: {d: v.get("gate_pass") for d, v in w.items()} for k, w in r["states"].items()}),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

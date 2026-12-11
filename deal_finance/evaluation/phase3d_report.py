"""Phase 3D: why do the cleaned data pass the TERM-0001 gate less often than raw? One world, six data states, the walk on the identified AND the
true scenario deal, and the deal-level error of every deal against the clean world. Evaluation code: it reads the truth stores (damaged cells,
the planted scenario deal) and nothing that cleans may import it.

States (all from the same world):
  clean  the standardised raw state with every damaged cell restored to its original value (the generator's clean rows, in the pipeline's
         own table format); duplicates stay excluded (dq_use False). This is the CONTROL: the same bridge on rows nobody damaged.
  raw    standardised tables and the checkpoint 1 rules only (no names, ids, deals, links or lines stages)
  v1     the Phase 3B cleaned data;  v2, q, v2q: the Phase 3C ablations (see phase3c_report)
Usage: python -m deal_finance.evaluation.phase3d_report --profile realistic_rates --seed 11 --out DIR"""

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
from deal_finance.evaluation import truth_reader as tr
from deal_finance.evaluation.link_report import HEADLINE_STAGES, build_world
from deal_finance.evaluation.phase3c_report import VARIANTS, _derive_line_key, _walks, _write_state
from deal_finance.evaluation.quality_eval import _same
from deal_finance.evaluation.quality_eval_ids import _damaged_cells
from deal_finance.pnl import deal_view
from deal_finance.pnl.canonical import Canonical, load_clean
from deal_finance.quality.deals import Profiles
from deal_finance.quality.lines import repair_deal_ids, repair_scale
from deal_finance.quality.run import quality_config, run_quality
from deal_finance.settings import load_yaml

COMPONENTS = ("price", "fx", "freight", "demurrage", "reallocation", "other")
KEY_TABLES = ("ctrm_etrm_trades", "erp_accounting", "invoice_settlement", "terminal_events", "bank_statements")
DATE_COLUMNS = {"trade_date", "pricing_start", "pricing_end", "posting_date", "invoice_date", "value_date"}


def _parse(original: str, dtype, column: str):
    """The original text of a damaged cell in the type of the standardised column."""
    if str(dtype).startswith("float"):
        return float(original) if original not in ("", None) else float("nan")
    if str(dtype).startswith("datetime"):
        return pd.Timestamp(original) if original else pd.NaT
    if column in DATE_COLUMNS:
        return pd.Timestamp(original).date() if original else None
    return original


def restore_clean(std: dict, synth_root) -> dict:
    """The clean state: restore every damaged cell (mess truth) in the standardised tables to its original value. Returns the count per table."""
    cells = _damaged_cells(synth_root)
    counts = {}
    for table in KEY_TABLES:
        df = std[table]
        c = cells[cells["table"] == table]
        pos = {sid: i for i, sid in enumerate(df["source_id"])}
        n = 0
        for col, grp in c.groupby("column"):
            if col not in df.columns:
                continue
            vals = {}
            for sid, orig in zip(grp["source_id"], grp["original"]):
                if sid in pos:
                    vals[pos[sid]] = _parse(orig, df[col].dtype, col)
            if vals:
                col_vals = df[col].tolist()
                for i, v in vals.items():
                    col_vals[i] = v
                df[col] = pd.Series(col_vals, index=df.index, dtype=df[col].dtype)
                n += len(vals)
        counts[table] = n
    return counts


def fidelity(std: dict, synth_root) -> dict:
    """How well the clean state reproduces the generator's clean rows: cells compared and cells that differ, per table (the control's own check)."""
    truth = Path(synth_root) / "_truth"
    locs = tr.read_locations(truth)
    out = {}
    for table in KEY_TABLES:
        clean = tr.read_clean(truth, table)
        df = std[table]
        by_sid = {sid: i for i, sid in enumerate(df["source_id"])}
        cols = [c for c in clean.columns if c in df.columns]
        sid_of = {}
        for uid in clean["_uid"]:
            loc = locs.get(uid)
            if loc and "row" in loc:
                sid_of[uid] = loc
        # source ids need the drop date: it is the third part of the uid
        n = bad = missing = 0
        per_col = {}
        for r in clean.to_dict("records"):
            loc = sid_of.get(r["_uid"])
            if not loc:
                continue
            sid = f"{r['_uid'].split('|')[-1]}/{loc['file']}:{loc['row']}"
            i = by_sid.get(sid)
            if i is None:
                missing += 1
                continue
            for c in cols:
                n += 1
                if not _same(df[c].iat[i], r[c]):
                    bad += 1
                    per_col[c] = per_col.get(c, 0) + 1
        out[table] = {"cells": n, "differ": bad, "rows_not_found": missing, "differ_by_column": per_col}
    return out


def _true_deal(synth_root) -> str | None:
    for f in tr.read_facts(Path(synth_root) / "_truth"):
        if f.get("kind") == "planted_components" and f.get("scenario") == "TERM-0001":
            return f["deal_id"]
    return None


def deal_table(can: Canonical, day, fx) -> pd.DataFrame:
    s = deal_view.deal_summary(can, day, fx)
    return s[["deal_id", "quantity_mt", "revenue", "gross_margin", "margin_per_tonne"]].set_index("deal_id")


def deal_level(state: pd.DataFrame, clean: pd.DataFrame, tol: float) -> dict:
    """Deal-level error against the clean world (frozen in pnl.yaml phase3d). Universe = the clean world's deals; a lost deal's error is its whole
    clean value; spurious deals (state only) are counted, not scored."""
    lost = [d for d in clean.index if d not in state.index]
    spurious = [d for d in state.index if d not in clean.index]
    both = [d for d in clean.index if d in state.index]
    e_m = pd.concat(
        [
            (state.loc[both, "margin_per_tonne"] - clean.loc[both, "margin_per_tonne"]).abs(),
            clean.loc[lost, "margin_per_tonne"].abs(),
        ]
    )
    e_p = pd.concat(
        [(state.loc[both, "gross_margin"] - clean.loc[both, "gross_margin"]).abs(), clean.loc[lost, "gross_margin"].abs()]
    )
    # a state value that is not a number is an error too (never silently dropped)
    nan = int(e_m.isna().sum())
    e_m, e_p = e_m.fillna(np.inf), e_p.fillna(np.inf)
    fin = lambda x: float(x) if np.isfinite(x) else None  # noqa: E731
    return {
        "clean_deals": int(len(clean)),
        "matched": len(both),
        "lost": len(lost),
        "spurious": len(spurious),
        "nan_values": nan,
        "margin_abs_error_median": fin(e_m.median()),
        "margin_abs_error_mean": fin(e_m.mean()),
        "pnl_abs_error_median_usd": fin(e_p.median()),
        "pnl_abs_error_mean_usd": fin(e_p.mean()),
        "within_tolerance": int((e_m <= tol).sum()),
        "share_within_tolerance": float((e_m <= tol).mean()) if len(e_m) else None,
        "matched_share_within_tolerance": float((e_m.loc[both] <= tol).mean()) if both else None,
        "total_pnl_state_usd": float(state["gross_margin"].sum()),
        "total_pnl_clean_usd": float(clean["gross_margin"].sum()),
    }


def orphan_stats(state_trades: pd.DataFrame, clean_trades: pd.DataFrame, true_deal: str | None) -> dict:
    """Line identity against the clean world, by source row: an ORPHAN is a usable row whose trade line key differs from its clean key (its trade id
    was blank or corrupted and never re-linked to its line). An orphan JOINED to a deal is one whose deal id is the true one: it counts there as an
    extra line (a fifth sale lot, a second freight estimate). Orphans with a blank or wrong deal id sit outside every deal and do no harm."""
    c = clean_trades.set_index("source_id")[["trade_line_key", "deal_id"]]
    t = state_trades[state_trades["dq_use"]].set_index("source_id")[["trade_line_key", "deal_id", "trade_type"]]
    j = t.join(c, rsuffix="_clean", how="inner")
    orphan = j["trade_line_key"] != j["trade_line_key_clean"]
    joined = orphan & (j["deal_id"] == j["deal_id_clean"]) & (j["deal_id"].astype(str) != "")
    # a joined orphan is only an EXTRA line when the line it belongs to also exists under its own key (an earlier version)
    own = set(zip(j["deal_id"], j["trade_line_key"]))
    extra = joined & pd.Series([(d, k) in own for d, k in zip(j["deal_id"], j["trade_line_key_clean"])], index=j.index)
    out = {
        "rows": int(len(j)),
        "orphans": int(orphan.sum()),
        "orphans_joined_to_true_deal_of_row": int(joined.sum()),
        "deals_with_a_joined_orphan": int(j[joined]["deal_id"].nunique()),
        "clean_deals": int(clean_trades["deal_id"].nunique()),
        "joined_orphans_extra_to_a_line_that_exists": int(extra.sum()),
    }
    if true_deal:
        tj = j[joined & (j["deal_id"] == true_deal)]
        out["true_deal_joined_orphans_by_type"] = {k: int(v) for k, v in tj["trade_type"].value_counts().items()}
    return out


CF_STATES = ("raw", "v1", "v2q")
CF_VARIANTS = ("line_key", "deal_id", "trade_values", "trades_all", "invoices_erp", "everything")


def _restore(df: pd.DataFrame, clean: pd.DataFrame, cols: list) -> pd.DataFrame:
    """The state's rows with the listed columns taken from the clean world's row of the same source id (rows the clean world does not have are kept)."""
    out = df.copy()
    c = clean.drop_duplicates("source_id").set_index("source_id")
    for col in cols:
        if col in out.columns and col in c.columns:
            m = out["source_id"].map(c[col])
            out[col] = m.where(m.notna(), out[col])
    return out


def counterfactuals(f: dict, clean_f: dict, true_deal, days, fx, want, cfg, queue_df) -> dict:
    """What the walk on the TRUE deal gives when ONE kind of damage is undone (restored from the clean world, evaluation side): the trade line key,
    the trade deal id, trade quantity and price, all three, the invoice and ERP deal ids and amounts, everything. A variant that makes the walk pass
    names a cause that is sufficient on its own."""
    from deal_finance.evaluation.phase3_report import _bridge

    t_cols = {
        "line_key": ["trade_line_key"],
        "deal_id": ["deal_id"],
        "trade_values": ["quantity_mt", "price_usd_mt"],
        "trades_all": ["trade_line_key", "deal_id", "quantity_mt", "price_usd_mt"],
    }
    ie = {"invoices": ["deal_id", "amount_usd", "quantity", "rate", "contract_rate"], "erp": ["deal_id", "amount"]}
    out = {}
    for v in CF_VARIANTS:
        g = dict(f)
        if v in t_cols or v == "everything":
            g["trades"] = _restore(f["trades"], clean_f["trades"], t_cols.get(v, t_cols["trades_all"]))
        if v in ("invoices_erp", "everything"):
            for k, cols in ie.items():
                g[k] = _restore(f[k], clean_f[k], cols)
        can = Canonical(g)
        out[v] = {}
        for label, day in days:
            b = _bridge(can, g, queue_df, day, fx, want, cfg, deal_id=true_deal)
            comps = b.get("components")
            out[v][label] = {
                "gate_pass": bool(b.get("gate_pass")),
                "mae": float(np.mean([abs(comps[k] - want[k]) for k in COMPONENTS])) if comps else None,
            }
    return out


def classify_walk(b: dict, true_b: dict | None, true_deal: str | None) -> str:
    """deal not found / wrong deal identified / walk wrong (identified deal is the true deal and the gate fails) / pass."""
    if not b.get("deal_id"):
        return "deal_not_found"
    if true_deal and b["deal_id"] != true_deal:
        return "wrong_deal_identified"
    return "pass" if b.get("gate_pass") else "walk_wrong"


def phase3d_world(profile: str, seed: int, out: Path, keep: bool = False) -> dict:
    t0 = time.time()
    work = out / f"p3d_{profile}_{seed}"
    eng, d_base, d_last, gen, indep = build_world(profile, seed, work)
    fx = ma.fx_table(gen["valid_date"].min(), gen["valid_date"].max(), gen["valid_date"].min(), 7)
    bcfg = load_yaml("pnl.yaml")["bridge"]
    tol = float(bcfg["residual_tolerance_usd_mt"])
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
    true_deal = _true_deal(eng.root)
    days = (("baseline_end", d_base), ("last_built_day", d_last))
    res = {
        "profile": profile,
        "seed": seed,
        "true_deal": true_deal,
        "as_of": {k: str(v) for k, v in days},
        "states": {},
        "true_walks": {},
        "deal_level": {},
        "classification": {},
    }
    clean_tabs = {}
    clean_f = {}
    deal_rows = []

    def analyse(name, std_dir, ledger_rows):
        f = load_clean(std_dir)
        if name == "clean":
            clean_f.update({k: f[k] for k in ("trades", "invoices", "erp")})
        can = Canonical(f)
        queue_df = pd.read_parquet(std_dir / "review_queue.parquet")
        res["states"][name] = _walks(f, can, queue_df, ledger_rows, days, fx, want, bcfg, fields)
        from deal_finance.evaluation.phase3_report import _bridge

        tw = {}
        for label, day in days:
            b = _bridge(can, f, queue_df, day, fx, want, bcfg, deal_id=true_deal) if true_deal else {}
            if "components" in b:
                err = {k: abs(b["components"][k] - want[k]) for k in COMPONENTS}
                b["abs_error"], b["mae"] = err, float(np.mean(list(err.values())))
            tw[label] = b
            res["classification"].setdefault(name, {})[label] = classify_walk(res["states"][name][label], b, true_deal)
        res["true_walks"][name] = tw
        if name in CF_STATES and true_deal:
            res.setdefault("counterfactual", {})[name] = counterfactuals(f, clean_f, true_deal, days, fx, want, bcfg, queue_df)
        res.setdefault("orphans", {})[name] = orphan_stats(f["trades"], clean_f["trades"], true_deal) if name != "clean" else {}
        res["deal_level"][name] = {}
        for label, day in days:
            tab = deal_table(can, day, fx)
            if name == "clean":
                clean_tabs[label] = tab
            res["deal_level"][name][label] = deal_level(tab, clean_tabs[label], tol)
            deal_rows.append(tab.reset_index().assign(state=name, day=label))

    # raw state, then the clean control built from it
    raw_dir = work / "state_raw"
    r = run_quality(eng.root, None, run_id="raw", stages=(), fx_table=indep)
    clean_std = {t: df.copy() for t, df in r["std"].items()}
    res["restored_cells"] = restore_clean(clean_std, eng.root)
    _derive_line_key(clean_std["ctrm_etrm_trades"])
    res["clean_fidelity"] = fidelity(clean_std, eng.root)
    _write_state(clean_std, r["ledger"], r["queue"], None, work / "state_clean")
    analyse("clean", work / "state_clean", [])
    _derive_line_key(r["std"]["ctrm_etrm_trades"])
    _write_state(r["std"], r["ledger"], r["queue"], None, raw_dir)
    analyse("raw", raw_dir, r["ledger"].rows)
    del r, clean_std
    base = run_quality(eng.root, None, run_id="base", stages=HEADLINE_STAGES, fx_table=indep)
    base_cfg = quality_config()
    est = Profiles(base["std"], base_cfg, None, None).established
    for name, (v2, q) in VARIANTS.items():
        cfg = copy.deepcopy(base_cfg)
        cfg["lines"]["deal_id"]["line_consistency"]["enabled"] = v2
        cfg["lines"]["scale"]["linked_quantity_second_source"]["enabled"] = q
        std = {t: df.copy() for t, df in base["std"].items()}
        ledger, queue = copy.deepcopy(base["ledger"]), copy.deepcopy(base["queue"])
        repair_deal_ids(std, base["links"]["links"], cfg, ledger, queue, est)
        repair_scale(std, base["links"]["links"], cfg, ledger, queue)
        d = work / f"state_{name}"
        _write_state(std, ledger, queue, base["links"], d)
        analyse(name, d, ledger.rows)
    res["seconds"] = round(time.time() - t0, 1)
    out.mkdir(parents=True, exist_ok=True)
    (out / f"phase3d_{profile}_{seed}.json").write_text(json.dumps(res, indent=1, default=str), encoding="utf-8")
    pd.concat(deal_rows, ignore_index=True).to_parquet(out / f"phase3d_deals_{profile}_{seed}.parquet", index=False)
    if not keep:
        shutil.rmtree(work, ignore_errors=True)
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Phase 3D: score one world on six data states")
    ap.add_argument("--profile", required=True)
    ap.add_argument("--seed", required=True, type=int)
    ap.add_argument("--out", required=True)
    ap.add_argument("--keep", action="store_true")
    a = ap.parse_args(argv)
    r = phase3d_world(a.profile, a.seed, Path(a.out), a.keep)
    print("done", a.profile, a.seed, r["seconds"], "s", json.dumps(r["classification"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

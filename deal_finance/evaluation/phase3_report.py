"""Run and score one world for Phase 3: quality stages with links, then the Phase 3 analysis on the CLEANED tables (L2a,
reconciliation layers, bridge, recon_to_gl, as-of snapshot), then the scoring against the truth (evaluation code only).
One world per process, results written to disk.
Usage: python -m deal_finance.evaluation.phase3_report --profile realistic_rates --seed 11 --out DIR"""

from __future__ import annotations

import argparse
import json
import shutil
import time
from pathlib import Path

import pandas as pd

from deal_finance.assumptions import market_assumptions as ma
from deal_finance.evaluation import l2_eval
from deal_finance.evaluation import link_eval as le
from deal_finance.evaluation.link_report import HEADLINE_STAGES, build_world
from deal_finance.linkage import l2
from deal_finance.pnl import allocation, asof, recon, recon_gl
from deal_finance.pnl import bridge as br
from deal_finance.pnl.canonical import Canonical, load_clean
from deal_finance.quality.manifest import Manifest
from deal_finance.quality.run import run_quality
from deal_finance.settings import load_yaml


LINES_STAGES = (*HEADLINE_STAGES, "lines")


def walk_flags(f: dict, queue: pd.DataFrame, deal_id: str, b: dict) -> list:
    """The flags the CLEANED data itself carries about a walk (no truth): a quantity conflict in the bridge, no scenario deal, a
    quarantined row on the deal, a pipeline flag or review-queue item on any of the deal's trade, invoice or ERP rows.
    A failing walk with none of these is a SILENT failure."""
    out = []
    if not deal_id:
        return ["scenario deal not found"]
    if b.get("quantity_conflict"):
        out.append("quantity conflict between sale and purchase lots")
    q = f["quarantined"]
    rows = {}
    for k, df in (("trades", f["trades"]), ("invoices", f["invoices"]), ("erp", f["erp"])):
        rows[k] = set(df[df["deal_id"] == deal_id]["source_id"])
    if len(q) and any(sid in rows.get(t, set()) for t, sid in zip(q["table"], q["source_id"])):
        out.append("a quarantined (implausible) value on the deal")
    sids = set().union(*rows.values())
    if len(queue) and queue["source_id"].isin(sids).any():
        out.append(
            "a review-queue item on the deal's rows: " + ", ".join(sorted(set(queue[queue["source_id"].isin(sids)]["kind"])))
        )
    t = f["trades"]
    if "dq_flags" in t.columns and (t[t["deal_id"] == deal_id]["dq_flags"].astype(str) != "").any():
        out.append("a pipeline flag on a trade row of the deal")
    return out


def gate_causes(b: dict) -> list:
    """Why a gate failed, from the cleaned data alone (no truth): the reasons are checks, not guesses."""
    if not b.get("deal_id"):
        return ["scenario deal not found in the cleaned trades"]
    out = []
    if b.get("quantity_conflict"):
        out.append(
            "quantity conflict: sale lots and purchase lots of the deal differ (a stray or missing lot from a damaged deal id)"
        )
    if max(b.get("quantity_mt", 0), b.get("purchase_quantity_mt", 0)) > 1e6:
        out.append("a quantity scale slip (x1000) left in the cleaned data")
    if any(abs(v) > 100 for v in b.get("components", {}).values()):
        out.append("a price or amount scale slip left in the cleaned data (a component above 100 USD/t)")
    if not out and not b.get("gate_pass"):
        out.append("components differ from the configured impacts without a flagged data defect")
    return out


def _bridge(can, f, queue, day, fx, want, cfg, deal_id=None):
    deals = [deal_id] if deal_id else br.scenario_deal(f["trades"])
    if not deals:
        return {
            "deal_id": None,
            "gate_pass": False,
            "causes": ["scenario deal not found in the cleaned trades"],
            "flags": ["scenario deal not found"],
            "silent_failure": False,
        }
    r = br.bridge_for_deal(can, deals[0], day, fx)
    ok = {k: bool(abs(r["components"][k] - v) <= cfg["tolerance_per_component_usd_mt"]) for k, v in want.items()}
    b = {
        "deal_id": deals[0],
        "entry_netback": r["entry_netback"],
        "final_netback": r["final_netback"],
        "components": r["components"],
        "planted": want,
        "component_within_tolerance": ok,
        "quantity_mt": r["quantity_mt"],
        "purchase_quantity_mt": r["purchase_quantity_mt"],
        "quantity_conflict": r["quantity_conflict"],
        "residual": r["residual"],
        "gate_pass": bool(all(ok.values()) and abs(r["residual"]) <= cfg["residual_tolerance_usd_mt"]),
    }
    b["causes"] = [] if b["gate_pass"] else gate_causes(b)
    b["flags"] = [] if b["gate_pass"] else walk_flags(f, queue, deals[0], b)
    b["silent_failure"] = bool((not b["gate_pass"]) and not b["flags"])
    return b


def allocation_shift(f: dict, cur: dict, day) -> dict:
    """The net-zero reallocation pairs in the ERP as of `day` and what the as-of walk shows for them per lot under basis v1
    (volume) and v2 (days in use, from the voyage's first to last terminal event via the L1 link; volume where a lot has no
    days)."""
    pairs = allocation.reallocation_pairs(cur["erp"])
    tr = cur["trades"]
    te = f["terminal"]
    span = te[te["dq_use"] & (te["voyage_id"].astype(str) != "")].groupby("voyage_id")["event_time"].agg(["min", "max"])
    voy = {}
    l1 = f["links"][(f["links"]["link_type"] == "L1") & ~f["links"]["inherited"].astype(bool)] if len(f["links"]) else f["links"]
    for a, b in zip(l1["left_record"], l1["right_record"]):
        voy.setdefault(str(a).replace("TRD|", ""), str(b).replace("VOY|", ""))
    lots_by_deal = {}
    for deal in {x for p in pairs for x in (p["to_deal"], p["from_deal"])}:
        sale = tr[(tr["trade_type"] == "Physical Sale") & (tr["deal_id"] == deal)]
        rows = []
        for key, q in zip(sale["trade_line_key"], sale["quantity_mt"]):
            v = voy.get(str(key))
            d = (
                (span.at[v, "max"] - span.at[v, "min"]).total_seconds() / 86400
                if v in span.index and pd.notna(span.at[v, "max"]) and pd.notna(span.at[v, "min"])
                else None
            )
            rows.append({"lot": str(key), "quantity_mt": float(q), "days": d})
        lots_by_deal[deal] = pd.DataFrame(rows, columns=["lot", "quantity_mt", "days"])
    out = {"pairs": [{**p, "date": str(p["date"])} for p in pairs], "walk": {}}
    for v in ("v1", "v2"):
        w = allocation.reallocation_walk(pairs, lots_by_deal, v, day)
        out["walk"][v] = json.loads(w.to_json(orient="records"))
        out.setdefault("net", {})[v] = float(w["amount"].sum()) if len(w) else 0.0
    return out


def phase3_world(profile: str, seed: int, out: Path, keep: bool = False) -> dict:
    t0 = time.time()
    work = out / f"p3_{profile}_{seed}"
    eng, d_base, d_last, gen, indep = build_world(profile, seed, work)
    clean = work / "clean"
    q = run_quality(eng.root, clean, run_id="p3", stages=LINES_STAGES, fx_table=indep)
    mf = Manifest("p3_analysis", "full")
    with mf.stage("p3_load") as st:
        f = load_clean(clean)
        can = Canonical(f)
        st.rows_out = int(sum(len(f[k]) for k in ("trades", "erp", "invoices", "bank", "terminal")))
    fx = ma.fx_table(gen["valid_date"].min(), gen["valid_date"].max(), gen["valid_date"].min(), 7)
    truth = le.Truth(eng.root)
    feeds = pd.read_parquet(clean / "std_price_feeds.parquet")
    queue = pd.read_parquet(clean / "review_queue.parquet")
    fxu = pd.read_parquet(clean / "dq_fx_unresolved.parquet") if (clean / "dq_fx_unresolved.parquet").exists() else None
    res = {
        "profile": profile,
        "seed": seed,
        "as_of": {"baseline_end": str(d_base), "last_built_day": str(d_last)},
        "trade_rows_deal_changed": f["trade_rows_deal_changed"],
        "quarantined_rows": json.loads(f["quarantined"].to_json(orient="records")),
        "erp_repeated_document_numbers": can.erp_repeats(d_last),
        "quality_manifest_seconds": {s["stage"]: s["seconds"] for s in q["manifest"]["stages"]},
    }
    cfg = load_yaml("pnl.yaml")["bridge"]
    planted = load_yaml("synth_spec.yaml")["scenarios"]["TERM-0001"]["planted_margin_impact_usd_mt"]
    want = {
        "price": planted["price_pricing_period"],
        "fx": planted["fx"],
        "freight": planted["freight_provisional_to_actual"],
        "demurrage": planted["late_demurrage"],
        "reallocation": planted["cost_reallocation"],
        "other": 0.0,
    }
    res["l2a"], res["bridge"], res["recon"], res["recon_to_gl"], res["leakage"], res["allocation_shift"] = {}, {}, {}, {}, {}, {}
    for label, day in (("baseline_end", d_base), ("last_built_day", d_last)):
        cur = can.as_of(day)
        with mf.stage(f"p3_l2a_{label}", len(cur["trades"]) + len(cur["invoices"])) as st:
            lk, ev = l2.l2a_freight(f, f["links"], cur["trades"], cur["invoices"])
            res["l2a"][label] = {"evidence": ev, "scores": l2_eval.score_l2a(truth, f, lk, cur["trades"], cur["invoices"], day)}
            st.rows_out = int(len(lk))
        with mf.stage(f"p3_bridge_{label}", len(cur["trades"])) as st:
            res["bridge"][label] = _bridge(can, f, queue, day, fx, want, cfg)
            st.rows_out = 1
        with mf.stage(f"p3_recon_layers_{label}", len(f["links"])) as st:
            own = (
                f["links"][~f["links"]["inherited"].astype(bool) & (f["links"]["recorded_on"] <= day)]
                if len(f["links"])
                else f["links"]
            )
            unl = f["unlinked"]
            pops = {}
            for lt in ("L1", "L3", "L4"):
                a = set(own[own["link_type"] == lt]["left_record"]) if len(own) else set()
                b = set(unl[(unl["link_type"] == lt) & (unl["recorded_at"] <= day)]["record"]) if len(unl) else set()
                pops[lt] = len(a | b)
            pops["L2a"] = int((cur["trades"]["trade_type"] == "Freight").sum())
            layers = recon.layer_table(f["links"], f["unlinked"], lk, pops, day)
            res["recon"][label] = {
                "layers": json.loads(layers.to_json(orient="records")),
                "trade_price": recon.trade_price_layer(cur["trades"], feeds, day),
                "uniqueness": recon.uniqueness_report(cur),
            }
            st.rows_out = int(len(layers))
        with mf.stage(f"p3_recon_to_gl_{label}", len(cur["erp"])) as st:
            g = recon_gl.recon_to_gl(can, day, fx, fxu, quarantined=f["quarantined"])
            res["recon_to_gl"][label] = {
                "operational_pnl": g["operational_pnl"],
                "gl_pnl": g["gl_pnl"],
                "difference": g["difference"],
                "items_sum": g["items_sum"],
                "items": json.loads(g["items"].to_json(orient="records")),
                "fx_rows_listed": g["fx_rows_listed"],
                "gross_difference": g["gross_difference"],
                "unexplained_share": g["unexplained_share"],
                "dashboard_allowed": g["dashboard_allowed"],
            }
            st.rows_out = int(len(g["items"]))
        res["leakage"][label] = asof.leakage_check(can, day)
        with mf.stage(f"p3_allocation_shift_{label}", len(cur["erp"])) as st:
            res["allocation_shift"][label] = allocation_shift(f, cur, day)
            st.rows_out = len(res["allocation_shift"][label]["pairs"])
    with mf.stage("p3_asof_snapshot", len(f["trades"])) as st:
        cut = Canonical(asof.frames_through(f, d_base))
        snap = asof.write_snapshot(cut, d_base, fx, "v1", work / "snapshots")
        res["asof_regression"] = {
            "as_of": str(d_base),
            "snapshot_rows": snap["rows"],
            "reproduced_on_later_data": bool(asof.verify_snapshot(can, d_base, fx, "v1", snap)),
        }
        st.rows_out = snap["rows"]
    res["accrual_evidence"] = l2.accrual_evidence(f["erp"])
    res["phase3_manifest"] = mf.to_dict()
    res["seconds"] = round(time.time() - t0, 1)
    out.mkdir(parents=True, exist_ok=True)
    (out / f"phase3_{profile}_{seed}.json").write_text(json.dumps(res, indent=1, default=str), encoding="utf-8")
    if not keep:
        shutil.rmtree(work, ignore_errors=True)
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Phase 3: score one world")
    ap.add_argument("--profile", required=True)
    ap.add_argument("--seed", required=True, type=int)
    ap.add_argument("--out", required=True)
    ap.add_argument("--keep", action="store_true")
    a = ap.parse_args(argv)
    r = phase3_world(a.profile, a.seed, Path(a.out), a.keep)
    print("done", a.profile, a.seed, r["seconds"], "s", json.dumps({k: v.get("gate_pass") for k, v in r["bridge"].items()}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

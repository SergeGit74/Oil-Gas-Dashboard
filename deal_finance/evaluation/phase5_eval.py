"""Phase 5 evaluation (evaluation code: reads the truth stores). One built world (phase4_world: state, state_clean, synth/_truth) -> the detectors on the cleaned state and on the clean state,
scored per planted type (found of planted, precision, recall, top-k, impact captured) and R1 against the mess truth (scale_1000 cells still wrong in the cleaned state).
Detectors never read the truth; this module is the only reader."""

# ruff: noqa: E501
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pandas as pd

from deal_finance.anomaly.run import detect
from deal_finance.assumptions import market_assumptions as ma
from deal_finance.evaluation import truth_reader as tr
from deal_finance.evaluation.quality_eval import _same
from deal_finance.evaluation.quality_eval_ids import _damaged_cells
from deal_finance.pnl.canonical import Canonical, load_clean
from deal_finance.quality.ids import possible_duplicates

KEY = {"invoice_settlement": ["invoice_no", "invoice_line"], "erp_accounting": ["document_no"], "ctrm_etrm_trades": ["trade_line_key"]}
FRAME = {"invoice_settlement": "invoices", "erp_accounting": "erp", "ctrm_etrm_trades": "trades"}
TYPE_TABLE = {"invoice_amount_vs_qty_rate": "invoice_settlement", "invoice_rate_vs_contract": "invoice_settlement", "wrong_deal": "invoice_settlement", "duplicate_invoice": "invoice_settlement",
              "wrong_period": "invoice_settlement", "net_zero_reallocation": "erp_accounting", "related_party_off_market": "ctrm_etrm_trades"}


def _fx():
    return ma.fx_table(dt.date(2026, 5, 1), dt.date(2027, 12, 31), dt.date(2026, 5, 1), 7)


def _entity_maps(clean_frames: dict) -> dict:
    out = {}
    for t, k in FRAME.items():
        df = clean_frames[k]
        out[t] = {sid: tuple(vals) for sid, vals in zip(df["source_id"], zip(*[df[c] for c in KEY[t]]))}
    return out


def _sid(uid, loc):
    where = loc.get(uid)
    return None if not where or 'file' not in where else f"{uid.split('|')[-1]}/{where['file']}:{where['row']}"


def planted_entities(root: Path, emap: dict) -> list:
    anomalies = tr.read_anomalies(root / "_truth")
    loc = tr.read_locations(root / "_truth")
    out = []
    for r in anomalies.itertuples(index=False):
        t = TYPE_TABLE.get(r.type)
        if t is None:
            continue
        ents = set()
        for u in json.loads(r.uids):
            s = _sid(u, loc)
            if s and s in emap[t]:
                ents.add(emap[t][s])
        if r.type == "net_zero_reallocation" or ents:
            out.append({"type": r.type, "deal_id": r.deal_id, "size": abs(float(r.size_usd)), "entities": ents, "table": t})
    return out


def score_types(flags: pd.DataFrame, planted: list, emap: dict, damaged_deal_sids: set | None = None) -> dict:
    res = {}
    for typ, t in TYPE_TABLE.items():
        pl = [p for p in planted if p["type"] == typ]
        fl = flags[flags["anomaly_type"] == typ] if len(flags) else flags
        tbl = {x for x in (fl["table"].unique() if len(fl) else [])}
        hit_flags, matched = [], set()
        ents_of_flag = []
        for r in fl.itertuples(index=False):
            e = {emap[r.table].get(r.source_id)} if r.table in emap else set()
            if r.ref_source_id:
                e.add(emap.get(r.table, {}).get(r.ref_source_id) if r.table in emap else None)
                for tt in emap:                                         # a reference row may live in another table (R5: the invoice an ERP posting books)
                    if r.ref_source_id in emap[tt]:
                        e.add(emap[tt][r.ref_source_id])
            e.discard(None)
            ents_of_flag.append(e)
            hit = [i for i, p in enumerate(pl) if p["entities"] & e]
            if hit:
                hit_flags.append(True)
                matched.update(hit)
            else:
                hit_flags.append(False)
        n_f = len(fl)
        tp = int(sum(hit_flags))
        by_method = {}
        for m_, h_ in zip(fl["detection_method"] if n_f else [], hit_flags):
            d_ = by_method.setdefault(m_, [0, 0])
            d_[0] += 1
            d_[1] += int(h_)
        order = fl.assign(_hit=hit_flags).sort_values(["investigation_priority", "anomaly_score"], key=lambda s: s.map({"High": 3, "Medium": 2, "Low": 1}) if s.name == "investigation_priority" else s, ascending=False) if n_f else fl
        k = len(pl)
        topk = float(order["_hit"].head(k).mean()) if (n_f and k) else None
        cap = sum(pl[i]["size"] for i in matched)
        tot = sum(p["size"] for p in pl)
        on_damaged = int(sum(1 for r_, h_ in zip(fl.itertuples(index=False), hit_flags) if not h_ and damaged_deal_sids and r_.source_id in damaged_deal_sids)) if n_f else 0
        res[typ] = {"unplanted_flags_on_a_damaged_deal_id_cell": on_damaged, "planted": len(pl), "found": len(matched), "flags": n_f, "true_flags": tp, "precision": (tp / n_f) if n_f else None, "recall": (len(matched) / len(pl)) if pl else None,
                    "by_method_flags_true": by_method, "precision_at_k": topk, "planted_usd": tot, "captured_usd": cap, "tables": sorted(tbl)}
    return res


def score_r1(root: Path, state: Path, flags: pd.DataFrame, latest: dict, emap: dict) -> dict:
    cells = _damaged_cells(root)
    s = cells[(cells["operator"] == "scale_1000") & cells["table"].isin(["invoice_settlement", "erp_accounting"])]
    cols = {"invoice_settlement": {"amount_usd", "quantity", "rate", "contract_rate"}, "erp_accounting": {"amount"}}
    std = {t: pd.read_parquet(state / f"std_{t}.parquet").set_index("source_id") for t in cols}
    remaining, all_slip_entities = {}, {"invoice_settlement": set(), "erp_accounting": set()}
    for r in s.itertuples(index=False):
        if r.column not in cols[r.table]:
            continue
        all_slip_entities[r.table].add(emap[r.table].get(r.source_id))
        df = std[r.table]
        if r.source_id not in df.index or r.source_id not in latest[r.table]:
            continue
        if not bool(_same(df.at[r.source_id, r.column], r.original)):
            remaining.setdefault(r.table, set()).add(emap[r.table].get(r.source_id))
    f1 = flags[flags["anomaly_type"] == "scale_slip_x1000"] if len(flags) else flags
    out = {"all_slip_cells": int(len(s)), "tables": {}}
    tf = ft = 0
    for t in ("invoice_settlement", "erp_accounting"):
        rem = {e for e in remaining.get(t, set()) if e is not None}
        ft_ = f1[f1["table"] == t] if len(f1) else f1
        fe = {emap[t].get(x) for x in ft_["source_id"]} if len(ft_) else set()
        found = rem & fe
        false = [e for e in fe if e not in all_slip_entities[t]]
        out["tables"][t] = {"still_wrong_in_cleaned_state": len(rem), "found": len(found), "flags": len(fe), "false_flags": len(false), "recall": (len(found) / len(rem)) if rem else None,
                            "slip_entities_incl_repaired": len({e for e in all_slip_entities[t] if e is not None})}
        tf += len(found)
        ft += len(rem)
    nflags = sum(v["flags"] for v in out["tables"].values())
    nfalse = sum(v["false_flags"] for v in out["tables"].values())
    out.update({"still_wrong": ft, "found": tf, "recall": (tf / ft) if ft else None, "flags": nflags, "false_flags": nfalse, "false_flag_share": (nfalse / nflags) if nflags else 0.0})
    return out


def run_state(world: Path, state_dir: str, T, fx, only=None) -> tuple:
    f = load_clean(world / state_dir)
    prices = pd.read_parquet(world / state_dir / "std_price_feeds.parquet")
    led = world / state_dir / "dq_ledger.parquet"
    dups = None
    if led.exists():
        from deal_finance.quality.ledger import Ledger

        L = Ledger("x")
        L.rows = pd.read_parquet(led).to_dict("records")
        dups = possible_duplicates(L)
    flags = detect(f, prices, T, fx, run_id=f"p5-{state_dir}", ledger_dups=dups, only=only)
    return flags, f


def score_world(world: Path, only=None) -> dict:
    info = json.loads((world / "world_info.json").read_text(encoding="utf-8"))
    T = pd.Timestamp(info["last_built_day"]).date()
    fx = _fx()
    flags, f = run_state(world, "state", T, fx, only)
    cflags, cf = run_state(world, "state_clean", T, fx, only)
    emap = _entity_maps(cf)
    planted = planted_entities(world / "synth", emap)
    dc = _damaged_cells(world / "synth")
    dsids = set(dc[(dc["table"] == "invoice_settlement") & (dc["column"] == "deal_id")]["source_id"])
    latest = {t: set(Canonical(f).as_of(T)[FRAME[t]]["source_id"]) for t in FRAME}
    res = {"world": info, "flags_total": int(len(flags)), "clean_flags_total": int(len(cflags)), "by_priority": flags["investigation_priority"].value_counts().to_dict() if len(flags) else {},
           "types": score_types(flags, planted, emap, dsids), "types_clean_world": score_types(cflags, planted, emap), "r1": score_r1(world / "synth", world / "state", flags, latest, emap),
           "r1_clean_world": score_r1(world / "synth", world / "state_clean", cflags, {t: set(Canonical(cf).as_of(T)[FRAME[t]]["source_id"]) for t in FRAME}, emap),
           "flags_by_type": flags["anomaly_type"].value_counts().to_dict() if len(flags) else {}, "multi_method": int((flags["methods_agreeing"] > 1).sum()) if len(flags) else 0}
    return res, flags

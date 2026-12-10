"""Run and score one WORLD (a profile and a seed) for checkpoint 3e: linkage, the id veto and the deal ids, against the truth,
as-of.

One world per process, one job at a time; results are written to disk before the next world starts. HEADLINE = the INDEPENDENT
FX reference; the run
with the generator's own FX table (same seed) is the labelled UPPER BOUND; veto strict and off, and a cap of 40 (a what-if: the
frozen cap stays 20), are
labelled ablations. No frozen number is touched: the cap what-if is a copy of the config in memory.
Usage:  python -m deal_finance.evaluation.link_report --profile realistic_rates --seed 11 --out <dir>
"""

from __future__ import annotations

import argparse
import copy
import datetime as dt
import gc
import json
import time
from collections import Counter, defaultdict
from pathlib import Path

import pandas as pd

from deal_finance.assumptions import market_assumptions as ma
from deal_finance.evaluation import link_eval as le
from deal_finance.linkage.deal_ids import RULES
from deal_finance.linkage.records import build_records
from deal_finance.quality.ids import SPECS
from deal_finance.quality.run import quality_config, run_quality
from deal_finance.synthetic.runner import Engine
from deal_finance.synthetic.spec import load_spec

HEADLINE_STAGES = ("names", "ids", "deals", "links", "link_deals")
EXTRA_DAYS = 7  # batch days after the baseline end, so that "the baseline end" and "the last built day" differ
INDEPENDENT_FX_SEED = 7
TYPES = ("L3", "L4", "L6", "L1")


def build_world(
    profile: str, seed: int, work: Path, scans: bool = False, daily_rows: int | None = None, baseline_days: int | None = None
):
    over = {"profile": profile, "scan_share": {"invoices": 0.3, "bank": 0.25} if scans else {"invoices": 0, "bank": 0}}
    if daily_rows is not None:
        over["daily_rows"] = daily_rows
    if baseline_days is not None:
        over["baseline"] = {"days": baseline_days, "warmup_days": 24}
    eng = Engine(load_spec(overrides=over, use_env=False), seed=seed, synth_root=work / "synth", registry_root=work / "reg")
    b = eng.ensure_baseline()
    last = b["end"] + dt.timedelta(days=EXTRA_DAYS)
    eng.build_through(last)
    gen = eng.world().market.fx.reset_index()
    indep = ma.fx_table(gen["valid_date"].min(), gen["valid_date"].max(), gen["valid_date"].min(), INDEPENDENT_FX_SEED)
    return eng, b["end"], last, gen, indep


def _own(links: pd.DataFrame, ltype: str, day: dt.date) -> pd.DataFrame:
    if links is None or not len(links):
        return pd.DataFrame(columns=["left_record", "right_record", "band", "p_used", "estimator", "share"])
    m = links[(links["link_type"] == ltype) & ~links["inherited"].astype(bool) & (links["recorded_on"] <= day)]
    return m[["left_record", "right_record", "band", "p_used", "estimator", "share"]]


def score_links(res: dict, truth: le.Truth, days: dict) -> dict:
    """Linkage scores at each as-of day: precision and recall with counts, the L4 composition coverage, splits, unexplained
    causes, inheritance."""
    std = res["std"]
    rec = build_records(std)
    r2r = rec["row_to_record"]
    frames = {k: set(rec[k]["rec_key"]) for k in ("lines", "postings", "payments", "settlements", "trades", "voyages")}
    links = res["links"]["links"] if res.get("links") else None
    unlinked = res["links"]["unlinked"] if res.get("links") else None
    bands = {t: tuple(res["summary"]["linkage"][t]["lag_band"]) for t in TYPES if t in res["summary"].get("linkage", {})}
    out = {}
    for label, day in days.items():
        true = le.true_record_pairs(truth, r2r, day.isoformat())
        findable = le.findable_pairs(true, frames)
        per = {"l4_coverage": true["l4_coverage"]}
        for t in TYPES:
            sc = le.score_pairs(_own(links, t, day), true[t], findable[t])
            per[t] = sc
        l4 = _own(links, "L4", day)
        per["L4"]["splits"] = le.score_splits(list(zip(l4["left_record"], l4["share"])), true["l4_share"])
        # what the unexplained is, for L4 payments and L6 settlements
        info = {}
        pay, ep, st, tr_ = rec["payments"], rec["postings"], rec["settlements"], rec["trades"]
        info["L4"] = (
            {r: (round(a * 100), d) for r, a, d in zip(pay["rec_key"], pay["amt"], pay["date"])},
            {r: (round(a * 100), d) for r, a, d in zip(ep["rec_key"], ep["amt"], ep["date"])},
        )
        info["L6"] = (
            {r: (round(a * 100), d) for r, a, d in zip(st["rec_key"], st["amt"], st["date"])},
            {r: (int(v), d) for r, v, d in zip(tr_["rec_key"], tr_["value_cents"], tr_["date"])},
        )
        for t in ("L4", "L6"):
            rights_of = defaultdict(set)
            for a, b in true[t]:
                rights_of[a].add(b)
            taken = (
                set(_own(links, t, day).query("band == 'auto'")["right_record"])
                if links is not None and len(_own(links, t, day))
                else set()
            )
            un = (
                []
                if unlinked is None or not len(unlinked)
                else list(unlinked[(unlinked["link_type"] == t) & (unlinked["recorded_at"] <= day)]["record"])
            )
            per[t]["unexplained"] = le.diagnose_unlinked(
                un, rights_of, info[t][0], info[t][1], taken, bands.get(t, (0, 60)), true["l4_share"] if t == "L4" else {}
            )
        out[label] = per
    return out


def decisions_from_ledger(ledger_rows: list, std: dict, truth: le.Truth) -> list:
    """One decision per id repair or derive the id stage proposed (applied, vetoed, or sent to strict review), with the clean id
    from the truth."""
    uid_of = {truth.sid(u): u for u in truth.loc if truth.sid(u)}
    real = {}
    for t, spec in SPECS.items():
        c = truth.clean(t)
        real[t] = set(c[spec["id"]]) if len(c) else set()
    pos = {t: df.set_index("source_id") for t, df in std.items()}
    out = []
    for r in ledger_rows:
        if r["rule"] not in ("ids.group", "ids.veto", "ids.strict_review") or (
            r["rule"] == "ids.group" and r["action"] not in ("repair", "derive")
        ):
            continue
        t, sid = r["table"], r["source_id"]
        uid = uid_of.get(sid)
        if uid is None:
            continue
        clean = truth.clean(t)
        base = uid.split("#")[0]
        if base not in clean.index:
            continue
        ev = json.loads(r["evidence"])
        outcome = {"ids.group": "applied", "ids.veto": "vetoed", "ids.strict_review": "strict_review"}[r["rule"]]
        written = r["after"] if outcome == "applied" else ev.get("proposed", "")
        tt = pos[t].at[sid, "trade_type"] if t == "ctrm_etrm_trades" else None
        out.append(
            {
                "table": t,
                "trade_type": tt,
                "state": ev.get("veto_state"),
                "outcome": outcome,
                "written": written,
                "before": r["before"],
                "clean": clean.at[base, SPECS[t]["id"]],
                "real_ids": real[t],
            }
        )
    return out


def score_deals(res: dict, truth: le.Truth) -> dict:
    uid_of = {truth.sid(u): u for u in truth.loc if truth.sid(u)}
    wrong = truth.anomaly_uids("wrong_deal")
    wrong_base = {x.split("#")[0] for x in wrong}

    def true_deal(table, sid):
        u = uid_of.get(sid)
        c = truth.clean(table)
        return c.at[u.split("#")[0], "_deal"] if u and u.split("#")[0] in c.index else None

    def why_unknown(table, sid):
        """Why a source row's true deal could not be looked up (for the conflicts that could not be classified)."""
        u = uid_of.get(sid)
        if u is None:
            return "source_row_not_in_truth_location_map"
        if u.split("#")[0] not in truth.clean(table).index:
            return "source_uid_not_in_clean_table"
        return "other"

    derived, conflicts, proposals = [], [], []
    unknown_reasons: Counter = Counter()
    links = res["links"]["links"]
    own = links[~links["inherited"].astype(bool)]  # as the derivation reads them (a REVIEW link too)
    for r in res["ledger"].rows:
        if r["rule"] == "deals.link":
            t = true_deal(r["table"], r["source_id"])
            if t is not None:
                derived.append((r["after"], t))
        elif r["rule"] == "deals.link_conflict":
            t = true_deal(r["table"], r["source_id"])
            ev = json.loads(r["evidence"])
            if t is not None and ev.get("linked_deal_ids"):
                u = uid_of.get(r["source_id"], "")
                lt = ev.get("link_type")
                _, source_t, side = RULES[lt]
                target_col, source_col = (
                    ("right_source_id", "left_source_id") if side == "right" else ("left_source_id", "right_source_id")
                )
                mine = own[(own["link_type"] == lt) & (own[target_col] == r["source_id"])]
                srcs = [x for x in (true_deal(source_t, s) for s in mine[source_col]) if x is not None]
                if not srcs:
                    unknown_reasons[
                        "no_auto_link_row_found_for_the_target"
                        if not len(mine)
                        else why_unknown(source_t, list(mine[source_col])[0])
                    ] += 1
                conflicts.append(
                    {
                        "own": r["before"],
                        "linked": ev["linked_deal_ids"][0],
                        "true": t,
                        "planted_wrong_deal": u in wrong,
                        "link_right": None if not srcs else all(x == t for x in srcs),
                        "source_planted": any((uid_of.get(x) or "").split("#")[0] in wrong_base for x in mine[source_col]),
                    }
                )
    for q in res["queue"].rows:
        if q["kind"] == "deal" and "REVIEW link proposes" in q["reason"]:
            t = true_deal(q["table"], q["source_id"])
            if t is not None:
                proposals.append((q["proposed"], t))
    out = le.score_deal_ids(derived, conflicts, proposals)
    out["conflict_rows_planted_wrong_deal"] = sum(1 for x in conflicts if x["planted_wrong_deal"])
    out["conflict_sources_planted_wrong_deal"] = sum(1 for x in conflicts if x["source_planted"])
    out["unknown_reasons"] = dict(unknown_reasons)
    return out


def score_inheritance(res: dict, truth: le.Truth, day: dt.date) -> dict:
    links = res["links"]["links"]
    std = res["std"]
    rec = build_records(std)
    true = le.true_record_pairs(truth, rec["row_to_record"], day.isoformat())
    out = {}
    inh = links[links["inherited"].astype(bool) & (links["recorded_on"] <= day)]
    for t in TYPES:
        sub = inh[inh["link_type"] == t]
        pairs = {(a, b) for a, b in zip(sub["left_record"], sub["right_record"])}
        out[t] = {
            "inherited_links": len(sub),
            "record_pairs": len(pairs),
            "true": len(pairs & true[t]),
            "precision": le._rate(len(pairs & true[t]), len(pairs)),
        }
    linked_sids = set(inh["left_source_id"]) | set(inh["right_source_id"])
    dups = 0
    have = 0
    in_true = {x for t in TYPES for p in true[t] for x in p}
    for table, df in std.items():
        if "dq_dup_of" not in df.columns or table not in rec["row_to_record"]:
            continue
        d = df[(~df["dq_use"]) & (df["dq_dup_of"] != "")]
        for sid in d["source_id"]:
            if rec["row_to_record"][table].get(sid) in in_true:
                dups += 1
                have += sid in linked_sids
    out["duplicates_of_linked_records"] = {"n": dups, "with_an_inherited_link": have, "rate": le._rate(have, dups)}
    return out


def names_items(res: dict) -> list:
    return [(q["source_id"].split("/")[0], q["current"]) for q in res["queue"].rows if q["kind"] in ("name", "new_party")]


def summary_of_run(res: dict) -> dict:
    lk = res["summary"].get("linkage", {})
    keep = ("estimator", "em_ratio", "lag_band", "auto", "review", "unlinked", "cap_hits", "left_records", "pairs")
    return {
        "seconds": res["manifest"]["total_seconds"],
        "stages": {s["stage"]: s["seconds"] for s in res["manifest"]["stages"]},
        "linkage": {t: {k: v for k, v in lk[t].items() if k in keep} for t in TYPES if t in lk},
        "fx_reference": res["summary"].get("fx_reference"),
        "ids_stage": res["summary"]["stage_counts"].get("ids"),
        "deal_links": res["summary"]["stage_counts"].get("link_deals"),
    }


def score_world(profile: str, seed: int, out: Path, keep_world: bool = False) -> dict:
    t0 = time.time()
    work = out / f"world_{profile}_{seed}"
    eng, d_base, d_last, gen, indep = build_world(profile, seed, work)
    days = {"baseline_end": d_base, "last_built_day": d_last}
    truth = le.Truth(eng.root)
    cfg = quality_config()
    result = {"profile": profile, "seed": seed, "scans": "off", "as_of_days": {k: v.isoformat() for k, v in days.items()}}
    # ---- headline: independent FX, veto positive
    head = run_quality(
        eng.root, None, run_id="head", stages=HEADLINE_STAGES, veto="positive", fx_table=indep, cfg=copy.deepcopy(cfg)
    )
    result["headline"] = {
        "run": summary_of_run(head),
        "links": score_links(head, truth, days),
        "veto": le.score_veto(decisions_from_ledger(head["ledger"].rows, head["std"], truth)),
        "deal_ids": score_deals(head, truth),
        "inheritance": score_inheritance(head, truth, d_last),
        "names": le.name_repetition(names_items(head)),
    }
    del head
    gc.collect()
    # ---- ablations: veto strict and off (the id stage only), the same-seed FX upper bound, the cap-40 what-if
    for mode in ("strict", None):
        r = run_quality(eng.root, None, run_id=f"veto_{mode}", stages=("names", "ids"), veto=mode, cfg=copy.deepcopy(cfg))
        result[f"veto_{mode or 'off'}"] = le.score_veto(decisions_from_ledger(r["ledger"].rows, r["std"], truth))
        del r
        gc.collect()
    same = run_quality(
        eng.root,
        None,
        run_id="same_fx",
        stages=("names", "ids", "deals", "links"),
        veto="positive",
        fx_table=gen,
        cfg=copy.deepcopy(cfg),
    )
    result["upper_bound_same_seed_fx"] = {"run": summary_of_run(same), "links": score_links(same, truth, days)}
    del same
    gc.collect()
    cfg40 = copy.deepcopy(cfg)
    cfg40["linkage"]["subset_sum_cap"] = 40  # a copy in memory: the frozen config is not touched
    cap = run_quality(
        eng.root, None, run_id="cap40", stages=("names", "ids", "deals", "links"), veto="positive", fx_table=indep, cfg=cfg40
    )
    result["whatif_cap_40"] = {
        "run": summary_of_run(cap),
        "links": {k: {t: v[t] for t in ("L4", "L6")} for k, v in score_links(cap, truth, days).items()},
    }
    del cap
    gc.collect()
    result["seconds_total"] = round(time.time() - t0, 1)
    out.mkdir(parents=True, exist_ok=True)
    (out / f"cp3e_{profile}_{seed}.json").write_text(json.dumps(result, indent=1, default=str), encoding="utf-8")
    if not keep_world:
        import shutil

        shutil.rmtree(work, ignore_errors=True)
    return result


def score_scan_world(profile: str, seed: int, out: Path) -> dict:
    """Item H: a scans-ON world (no pipeline run): which rows exist only as a scan, and how much of the link truth depends on
    them."""
    from deal_finance.evaluation.link_eval import scan_only_link_coverage

    work = out / f"scans_{profile}_{seed}"
    eng, d_base, d_last, gen, indep = build_world(profile, seed, work, scans=True)
    res = {"profile": profile, "seed": seed, "scans": "on", "coverage": scan_only_link_coverage(le.Truth(eng.root))}
    out.mkdir(parents=True, exist_ok=True)
    (out / f"cp3e_scans_{profile}_{seed}.json").write_text(json.dumps(res, indent=1, default=str), encoding="utf-8")
    import shutil

    shutil.rmtree(work, ignore_errors=True)
    return res


def score_long_world(
    profile: str, seed: int, out: Path, daily_rows: int = 40, baseline_days: int = 96, probes: int = 12, equiv_days: int = 10
) -> dict:
    """Item J: ONE long world (about 120 days, fewer rows a day). (1) linkage scored at the longer horizon; (2) per-day cost
    (seconds and rows loaded, from the
        manifest) at probe days spread over the world: it must stop growing once the 42-day window is full; (3) daily-versus-full
        equivalence over the last
        `equiv_days` consecutive days (ledger rows and links carried on the day)."""
    from deal_finance.quality.load import list_drops
    from deal_finance.quality.state import flagged_deal_cells, rebuild_state

    t0 = time.time()
    work = out / f"long_{profile}_{seed}"
    eng, d_base, d_last, gen, indep = build_world(profile, seed, work, daily_rows=daily_rows, baseline_days=baseline_days)
    cfg = quality_config()
    truth = le.Truth(eng.root)
    t_build = round(time.time() - t0, 1)
    full = run_quality(
        eng.root, None, run_id="long_full", stages=HEADLINE_STAGES, veto="positive", fx_table=indep, cfg=copy.deepcopy(cfg)
    )
    all_days = [d for d, _, _ in list_drops(eng.root)]
    result = {
        "profile": profile,
        "seed": seed,
        "daily_rows": daily_rows,
        "world_days": len(all_days),
        "rows": int(sum(full["summary"]["rows"].values())),
        "build_seconds": t_build,
        "full_run": summary_of_run(full),
        "linkage_at_the_longer_horizon": score_links(full, truth, {"baseline_end": d_base, "last_built_day": d_last}),
    }
    state_dir = work / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    flagged = flagged_deal_cells(full["ledger"])

    def daily_run(day):
        state = state_dir / f"s_{day.isoformat()}.parquet"
        rebuild_state(full["std"], [d for d in all_days if d < day], flagged).to_parquet(state, index=False)
        return run_quality(
            eng.root,
            None,
            run_id="long_daily",
            stages=HEADLINE_STAGES,
            veto="positive",
            fx_table=indep,
            mode="daily",
            day=day,
            state_path=state,
            write_state=False,
            cfg=copy.deepcopy(cfg),
        )

    idx = sorted({int(round(i)) for i in [10 + k * (len(all_days) - 11) / (probes - 1) for k in range(probes)]})
    cost = []
    for i in idx:
        r = daily_run(all_days[i])
        stages = {s["stage"]: s for s in r["manifest"]["stages"]}
        cost.append(
            {
                "day_index": i,
                "day": all_days[i].isoformat(),
                "rows_loaded": stages["s0_load"]["rows_out"],
                "drops_loaded": stages["s0_load"].get("drops_loaded"),
                "total_seconds": r["manifest"]["total_seconds"],
                "linkage_seconds": stages["s4_linkage"]["seconds"],
            }
        )
        del r
        gc.collect()
    result["cost_per_day"] = cost
    equiv = []
    key = lambda x: (x["table"], x["source_id"], x["field"], x["rule"], x["action"], str(x["after"]))  # noqa: E731
    fl = full["links"]["links"]
    for day in all_days[-equiv_days:]:
        r = daily_run(day)
        want = {key(x) for x in full["ledger"].rows if x["source_id"].startswith(day.isoformat() + "/")}
        got = {key(x) for x in r["ledger"].rows}
        fday = fl[(fl["recorded_on"] == day) & ~fl["inherited"].astype(bool)]
        dday = r["links"]["links"]
        dday = dday[~dday["inherited"].astype(bool)]
        wl, gl = set(fday["link_id"]), set(dday["link_id"])
        equiv.append(
            {
                "day": day.isoformat(),
                "ledger_rows_full": len(want),
                "ledger_rows_same": len(want & got),
                "ledger_rows_only_daily": len(got - want),
                "links_full": len(wl),
                "links_same": len(wl & gl),
                "links_only_daily": len(gl - wl),
            }
        )
        del r
        gc.collect()
    result["equivalence_last_days"] = equiv
    result["seconds_total"] = round(time.time() - t0, 1)
    out.mkdir(parents=True, exist_ok=True)
    (out / f"cp3e_long_{profile}_{seed}.json").write_text(json.dumps(result, indent=1, default=str), encoding="utf-8")
    import shutil

    shutil.rmtree(work, ignore_errors=True)
    return result


def _keys(ledger_rows, links):
    """The comparable content of one day's output: ledger rows (table, row, field, rule, action, value written) and the ids of
    its own links."""
    led = {(x["table"], x["source_id"], x["field"], x["rule"], x["action"], str(x["after"])) for x in ledger_rows}
    lk = set()
    if links is not None and len(links):
        lk = set(links[~links["inherited"].astype(bool)]["link_id"])
    return led, lk


def _delta(a, b):
    """(same, only in a, only in b) for two (ledger, links) key pairs."""
    return {
        "ledger": [len(a[0] & b[0]), len(a[0] - b[0]), len(b[0] - a[0])],
        "links": [len(a[1] & b[1]), len(a[1] - b[1]), len(b[1] - a[1])],
    }


def diagnose_equivalence(
    profile: str,
    seed: int,
    out: Path,
    long_world: bool,
    daily_rows: int = 40,
    baseline_days: int = 96,
    last_n: int | None = 10,
    veto: str | None = None,
) -> dict:
    """Why does a daily run differ from a full run? Four configurations, each compared with the FULL run over ALL the data (A)
    and with a daily run
        that has the WHOLE history as its window and no state table (the same code on data cut at the day: look-ahead removed,
        window removed, state removed):
          W42   daily, 42-day window, per-deal state table updated day by day (the operational mode)
          WFULL daily, window = the whole history, state table
          REF   daily, window = the whole history, NO state table (= a full run on the data cut at the day,
          keeping only that day's
          rows)
        Pairs reported as [same, only first, only second] per day, ledger rows and own links:
          FULL_vs_REF   differences from data that arrives LATER (the full run sees the future)       -> not a defect
          REF_vs_WFULL  the state table alone                                                          -> a defect if not equal
          REF_vs_W42    the window and the state table                                                 -> the
          window if REF_vs_WFULL
          is equal
    """
    from deal_finance.quality.load import list_drops

    t0 = time.time()
    work = out / f"equiv_{profile}_{seed}_{'long' if long_world else 'short'}"
    kw = {"daily_rows": daily_rows, "baseline_days": baseline_days} if long_world else {}
    eng, d_base, d_last, gen, indep = build_world(profile, seed, work, **kw)
    cfg = quality_config()
    all_days = [d for d, _, _ in list_drops(eng.root)]
    mine = all_days if last_n is None else all_days[-last_n:]
    full = run_quality(
        eng.root, None, run_id="eq_full", stages=HEADLINE_STAGES, veto=veto, fx_table=indep, cfg=copy.deepcopy(cfg)
    )
    fl = full["links"]["links"]
    full_day = {
        d: _keys([x for x in full["ledger"].rows if x["source_id"].startswith(d.isoformat() + "/")], fl[fl["recorded_on"] == d])
        for d in mine
    }
    n_hist = len(all_days) + 5
    del full
    gc.collect()
    state42, stateF = work / "s42.parquet", work / "sF.parquet"
    work.mkdir(parents=True, exist_ok=True)
    res = {}
    for d in all_days:  # the operational path: one run per day, in order, the state table carried
        got = {}
        for tag, win, st in (("W42", None, state42), ("WFULL", n_hist, stateF)):
            r = run_quality(
                eng.root,
                None,
                run_id="eq_" + tag,
                stages=HEADLINE_STAGES,
                veto=veto,
                fx_table=indep,
                mode="daily",
                day=d,
                state_path=st,
                window_days=win,
                write_state=True,
                cfg=copy.deepcopy(cfg),
            )
            got[tag] = _keys(r["ledger"].rows, r["links"]["links"])
            del r
        if d in mine:
            r = run_quality(
                eng.root,
                None,
                run_id="eq_ref",
                stages=HEADLINE_STAGES,
                veto=veto,
                fx_table=indep,
                mode="daily",
                day=d,
                state_path=None,
                window_days=n_hist,
                write_state=False,
                cfg=copy.deepcopy(cfg),
            )
            got["REF"] = _keys(r["ledger"].rows, r["links"]["links"])
            del r
            res[d.isoformat()] = {
                "FULL_vs_REF": _delta(full_day[d], got["REF"]),
                "REF_vs_WFULL": _delta(got["REF"], got["WFULL"]),
                "REF_vs_W42": _delta(got["REF"], got["W42"]),
                "FULL_vs_W42": _delta(full_day[d], got["W42"]),
                "size_full": [len(full_day[d][0]), len(full_day[d][1])],
            }
        gc.collect()
    tot = {}
    for name in ("FULL_vs_REF", "REF_vs_WFULL", "REF_vs_W42", "FULL_vs_W42"):
        tot[name] = {k: [sum(v[name][k][i] for v in res.values()) for i in range(3)] for k in ("ledger", "links")}
    result = {
        "profile": profile,
        "seed": seed,
        "long": long_world,
        "veto": veto,
        "days_compared": len(res),
        "world_days": len(all_days),
        "totals": tot,
        "per_day": res,
        "seconds": round(time.time() - t0, 1),
    }
    out.mkdir(parents=True, exist_ok=True)
    (out / f"cp3e_equiv_{profile}_{seed}_{'long' if long_world else 'short'}.json").write_text(
        json.dumps(result, indent=1), encoding="utf-8"
    )
    import shutil

    shutil.rmtree(work, ignore_errors=True)
    return result


def score_headline_only(profile: str, seed: int, out: Path, veto: str | None) -> dict:
    """The headline run alone (independent FX), scored for deal ids and links at the last built day
    (3e item 3 and the veto-off comparison). No ablations."""
    work = out / f"hl_{profile}_{seed}_{veto or 'off'}"
    eng, d_base, d_last, gen, indep = build_world(profile, seed, work)
    truth = le.Truth(eng.root)
    cfg = quality_config()
    head = run_quality(eng.root, None, run_id="head", stages=HEADLINE_STAGES, veto=veto, fx_table=indep, cfg=copy.deepcopy(cfg))
    res = {
        "profile": profile,
        "seed": seed,
        "veto": veto or "off",
        "run": summary_of_run(head),
        "deal_ids": score_deals(head, truth),
        "links_last_built_day": score_links(head, truth, {"last_built_day": d_last})["last_built_day"],
    }
    out.mkdir(parents=True, exist_ok=True)
    (out / f"cp3e_hl_{profile}_{seed}_{veto or 'off'}.json").write_text(json.dumps(res, indent=1, default=str), encoding="utf-8")
    import shutil

    shutil.rmtree(work, ignore_errors=True)
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Score one world for checkpoint 3e")
    ap.add_argument("--profile", required=True)
    ap.add_argument("--seed", required=True, type=int)
    ap.add_argument("--out", required=True)
    ap.add_argument("--keep-world", action="store_true")
    ap.add_argument("--scans", action="store_true", help="item H: a scans-on world, link-truth coverage of scan-only rows")
    ap.add_argument(
        "--long", action="store_true", help="item J: the long world (cost per day, equivalence, linkage at the longer horizon)"
    )
    ap.add_argument(
        "--daily-rows",
        type=int,
        default=40,
        help="rows per day of the long world (reduce this, not the days, if memory is short)",
    )
    ap.add_argument(
        "--equiv",
        choices=("long", "short"),
        help="diagnose daily-versus-full equivalence on the long world or on one standard world",
    )
    ap.add_argument("--last-n", type=int, default=10, help="equivalence: compare the last N days (0 = every day)")
    ap.add_argument("--veto", default="off", help="equivalence and deals-only runs: off, positive or strict")
    ap.add_argument(
        "--headline-only",
        action="store_true",
        help="the headline run alone (deal ids and links), with --veto off|positive|strict",
    )
    a = ap.parse_args(argv)
    if a.headline_only:
        r = score_headline_only(a.profile, a.seed, Path(a.out), None if a.veto == "off" else a.veto)
        print("done headline", a.profile, a.seed, a.veto, json.dumps(r["deal_ids"].get("unknown_reasons")))
        return 0
    if a.equiv:
        r = diagnose_equivalence(
            a.profile,
            a.seed,
            Path(a.out),
            a.equiv == "long",
            daily_rows=a.daily_rows,
            last_n=a.last_n or None,
            veto=None if a.veto == "off" else a.veto,
        )
        print("done equivalence", a.equiv, r["days_compared"], "days", r["seconds"], "s", json.dumps(r["totals"]))
        return 0
    if a.scans:
        r = score_scan_world(a.profile, a.seed, Path(a.out))
        print("done scans", a.profile, a.seed, r["coverage"].get("share_of_true_pairs"))
        return 0
    if a.long:
        r = score_long_world(a.profile, a.seed, Path(a.out), daily_rows=a.daily_rows)
        print("done long", a.profile, a.seed, r["seconds_total"], "s")
        return 0
    r = score_world(a.profile, a.seed, Path(a.out), a.keep_world)
    print("done", a.profile, a.seed, r["seconds_total"], "s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

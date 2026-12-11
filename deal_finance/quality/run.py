"""Run the quality stages built so far (S0 load, S1 standardise, S2 rules) and write their outputs.

Outputs under `out_dir`: std_<table>.parquet, dq_ledger.parquet, review_queue.parquet, quality_summary.json.
The raw layer is checksummed before and after: the run refuses to report success if it changed.
"""
from __future__ import annotations

import datetime as dt
import json
import time
from collections import Counter
from pathlib import Path

import pandas as pd

from deal_finance.linkage.deal_ids import derive_deal_ids
from deal_finance.linkage.engine import run_linkage
from deal_finance.linkage.veto import build_veto
from deal_finance.quality.deals import Profiles
from deal_finance.quality.deals import resolve_deals
from deal_finance.quality.ids import possible_duplicates, repair_ids
from deal_finance.quality.ledger import Ledger
from deal_finance.quality.lines import relink_lines, repair_deal_ids, repair_scale
from deal_finance.quality.load import list_drops, load_raw, raw_checksum
from deal_finance.quality.manifest import Manifest, rows_total
from deal_finance.quality.names import match_names
from deal_finance.quality.review import ReviewQueue
from deal_finance.quality.rules import run_rules
from deal_finance.quality.standardise import standardise
from deal_finance.quality.state import flagged_deal_cells, load_state, update_state
from deal_finance.settings import load_yaml


class RawLayerChanged(RuntimeError):
    pass


def quality_config() -> dict:
    return load_yaml("quality.yaml")


def run_quality(synth_root, out_dir=None, run_id: str = "q0001", ingested_at: str | None = None, cfg: dict | None = None,
                use_sequence: bool = False, master: list | None = None, stages: tuple = ("names", "ids", "deals"),
                mode: str = "full", day=None, state_path=None, window_days: int | None = None, write_state: bool = True,
                fx_table=None, veto: str | None = "config", until=None) -> dict:
    """Returns {'std', 'raw', 'ledger', 'queue', 'summary', 'manifest'}; writes files when out_dir is given.

    mode="full": every drop. mode="daily" with `day`: loads only the drops in [day - window_days, day]; the window rows are
    READ-ONLY
    context (groups, candidates), only rows recorded on `day` (the delta) are returned, changed or written to the ledger and
    queue. With
    `state_path` the deal profiles come from the per-deal state table, which is then updated with the day (idempotent, and skipped
    when write_state is False).

    "links" in `stages` adds the linkage stage (opt-in: it needs an FX reference table; `fx_table` is the market layer's table,
    and when
    it is None one is built from the configured default seed, which is INDEPENDENT of a generated world unless the seeds
    coincide).

    `veto` turns on the id veto (linkage/veto.py, frozen policy). "config" (the default) reads `linkage.veto.default` from the
    config, which is "off" since 3e (log row 31): checkpoint 2 behaviour. "positive" (fires only on positive counterpart evidence)
    and "strict" are the labelled ablations; None or "off" is off. "link_deals" in `stages`
    (after "links") derives bank and ERP deal ids from AUTO links, one hop, after all linking.

    `until` (full mode only): load only the drops dated on or before that day, so the run is a full run on the data as the system
    held it on `until`
    (every row returned, no look-ahead). Used to rebuild the state table and to compare a daily run with a no-state run.

    use_sequence turns on the id-numbering feature (ablation only: the headline numbers are without it). `master` replaces the
    master name list (the missing-from-master tests). `stages` chooses which checkpoint 2 stages run after the field rules."""
    if mode not in ("full", "daily"):
        raise ValueError("mode must be 'full' or 'daily'")
    if mode == "daily" and day is None:
        raise ValueError("a daily run needs `day`")
    t0 = time.time()
    cfg = cfg or quality_config()
    if veto == "config":
        veto = cfg.get("linkage", {}).get("veto", {}).get("default", "off")
    if veto == "off":
        veto = None
    daily = mode == "daily"
    if daily:
        window_days = int(window_days if window_days is not None else cfg["daily"]["history_window_days"])
        span = (day - dt.timedelta(days=window_days), day)
    elif until is not None:
        window_days, span = None, (dt.date.min, until)
    else:
        window_days, span = None, None
    manifest = Manifest(run_id, mode, **({"day": day.isoformat(), "window_days": window_days} if daily else {}))
    before = raw_checksum(synth_root, span)
    with manifest.stage("s0_load") as st:
        raw = load_raw(synth_root, ingested_at or cfg["ingested_at"], span)
        st.rows_out = rows_total(raw)
        if daily:
            st.extra["drops_loaded"] = len(list_drops(synth_root, span))
    ledger, queue = Ledger(run_id), ReviewQueue(run_id)
    with manifest.stage("s1_standardise", rows_total(raw), ledger, queue) as st:
        std = standardise(raw, cfg, ledger, queue)
        st.rows_out = rows_total(std)
    n_after_s1 = len(ledger.rows)
    raw_hash = {t: int(pd.util.hash_pandas_object(df.astype(str), index=False).sum()) for t, df in raw.items()}
    with manifest.stage("s2_rules", rows_total(std, True), ledger, queue) as st:
        run_rules(std, cfg, ledger, queue)
        st.rows_out = rows_total(std, True)
    state = load_state(state_path) if (daily and state_path is not None) else None
    stage_counts = {}
    if "names" in stages:
        with manifest.stage("s3_names", rows_total(std, True), ledger, queue) as st:
            stage_counts["names"] = match_names(std, cfg, ledger, queue, master)
            st.rows_out = rows_total(std, True)
    fx_source = "explicit" if fx_table is not None else "default"
    fx_ref = fx_table
    if fx_ref is None and ("links" in stages or veto):
        fx_ref = default_fx_table(std)
    vt = None
    if veto and "ids" in stages:
        if veto not in ("positive", "strict"):
            raise ValueError("veto must be 'positive', 'strict' or None")
        with manifest.stage("s3_veto_evidence", rows_total(std, True), ledger, queue) as st:
            vt = build_veto(std, cfg, fx_ref, veto)
            st.rows_out = int(sum(len(v) for v in vt.counts.values()))
    if "ids" in stages:
        with manifest.stage("s3_ids", rows_total(std, True), ledger, queue) as st:
            stage_counts["ids"] = repair_ids(std, cfg, ledger, queue, use_sequence=use_sequence, veto=vt)
            st.rows_out = rows_total(std, True)
            st.extra["veto"] = veto
    if "deals" in stages:
        with manifest.stage("s3_deals", rows_total(std, True), ledger, queue) as st:
            stage_counts["deals"] = resolve_deals(std, cfg, ledger, queue, state, day if daily else None)
            st.rows_out = rows_total(std, True)
            st.extra["profiles_from_state"] = state is not None
    link_out = None
    if "links" in stages:
        with manifest.stage("s4_linkage", rows_total(std, True), ledger, queue) as st:
            link_out = run_linkage(std, cfg, ledger, queue, fx_ref, day if daily else None, span[0] if daily else None)
            st.rows_out = int(len(link_out["links"]))
            keep = ("estimator", "em_ratio", "auto", "review", "unlinked", "pairs", "seconds", "cap_hits",
                    "work_limit_hit", "lag_band")
            st.extra["linkage"] = {
                k: ({kk: vv for kk, vv in v.items() if kk in keep} if isinstance(v, dict) else v)
                for k, v in link_out["summary"].items()
            }
        counted = ("inherited_links", "outside_window_possible", "work_limit_hit")
        stage_counts["links"] = {k: v for k, v in link_out["summary"].items() if k in counted}
    deal_links = None
    if "link_deals" in stages:
        if link_out is None:
            raise ValueError("'link_deals' needs 'links' in `stages`")
        with manifest.stage("s5_deal_ids", rows_total(std, True), ledger, queue) as st:
            established = Profiles(std, cfg, state, day if daily else None).established
            deal_links = derive_deal_ids(std, cfg, link_out["links"], established, ledger, queue)
            st.rows_out = rows_total(std, True)
            st.extra["deal_ids"] = deal_links["counts"]
        stage_counts["link_deals"] = deal_links["counts"]
    lines_counts = None
    if "lines" in stages:
        if link_out is None:
            raise ValueError("'lines' needs 'links' in `stages`")
        with manifest.stage("s6_lines", rows_total(std, True), ledger, queue) as st:
            established = Profiles(std, cfg, state, day if daily else None).established
            lines_counts = {
                "deal_id": repair_deal_ids(std, link_out["links"], cfg, ledger, queue, established),
                "scale": repair_scale(std, link_out["links"], cfg, ledger, queue),
            }
            if cfg["lines"]["relink"]["enabled"]:
                lines_counts["relink"] = relink_lines(std, cfg, ledger, queue)
            st.rows_out = rows_total(std, True)
            st.extra["lines"] = lines_counts
        stage_counts["lines"] = lines_counts
    if raw_hash != {t: int(pd.util.hash_pandas_object(df.astype(str), index=False).sum()) for t, df in raw.items()}:
        raise RawLayerChanged("a raw frame changed during the run")
    after = raw_checksum(synth_root, span)
    if before != after:
        raise RawLayerChanged("the raw layer changed during the run")
    if daily:
        with manifest.stage("keep_delta", rows_total(std), ledger, queue) as st:
            prefix = f"{day.isoformat()}/"
            ledger.rows = [r for r in ledger.rows if r["source_id"].startswith(prefix)]
            queue.rows = [r for r in queue.rows if r["source_id"].startswith(prefix)]
            if link_out is not None:
                link_out["links"] = link_out["links"][link_out["links"]["recorded_on"] == day].reset_index(drop=True)
                un = link_out["unlinked"]
                link_out["unlinked"] = un[un["recorded_at"] == day].reset_index(drop=True) if len(un) else un
            std = {t: df[df["recorded_at"] == day].reset_index(drop=True) for t, df in std.items()}
            raw = {t: df[df["recorded_at"] == day].reset_index(drop=True) for t, df in raw.items()}
            st.rows_out = rows_total(std)
        if state_path is not None and write_state:
            with manifest.stage("update_state", rows_total(std)) as st:
                new_state = update_state(state_path, std, day, flagged_deal_cells(ledger))
                st.rows_out = int(len(new_state))
    by_rule = Counter((r["rule"], r["action"]) for r in ledger.rows)
    summary = {"run_id": run_id, "mode": mode, "raw_checksum": before, "raw_unchanged": True,
               "seconds": round(time.time() - t0, 2),
               "use_sequence": use_sequence, "stage_counts": stage_counts,
               "rows": {t: int(len(df)) for t, df in std.items()},
               "rows_not_used": {t: int((~df["dq_use"]).sum()) for t, df in std.items()},
               "ledger_rows": len(ledger.rows), "ledger_rows_after_standardise": n_after_s1, "review_items": len(queue.rows),
               "by_rule_action": {f"{r}|{a}": n for (r, a), n in sorted(by_rule.items())},
               "review_by_kind": dict(Counter(r["kind"] for r in queue.rows))}
    if link_out is not None or veto:
        summary["fx_reference"] = {"source": fx_source, "seed": None if fx_source == "explicit" else _default_seed()}
    summary["veto"] = veto
    if link_out is not None:
        summary["linkage"] = link_out["summary"]
    manifest_dict = manifest.to_dict()
    summary["manifest"] = manifest_dict
    if out_dir is not None:
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        for t, df in std.items():
            df.assign(**{c: df[c].map(lambda x: None if x is pd.NaT else x) for c in df.columns if df[c].dtype == object}) \
                .to_parquet(out / f"std_{t}.parquet", engine="pyarrow")
        ledger.write(out / "dq_ledger.parquet")
        queue.write(out / "review_queue.parquet")
        (out / "quality_summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True), encoding="utf-8")
        (out / "run_manifest.json").write_text(json.dumps(manifest_dict, indent=2, sort_keys=True, default=str), encoding="utf-8")
        if link_out is not None:
            link_out["links"].to_parquet(out / "dq_links.parquet", engine="pyarrow", index=False)
            link_out["unlinked"].to_parquet(out / "dq_unlinked.parquet", engine="pyarrow", index=False)
        dups = possible_duplicates(ledger)
        if len(dups):
            dups.to_parquet(out / "dq_possible_duplicates.parquet", engine="pyarrow", index=False)
        if deal_links is not None and len(deal_links["fx_unresolved"]):
            deal_links["fx_unresolved"].to_parquet(out / "dq_fx_unresolved.parquet", engine="pyarrow", index=False)
    return {"std": std, "raw": raw, "ledger": ledger, "queue": queue, "summary": summary, "manifest": manifest_dict,
            "links": link_out}


def _default_seed() -> int:
    from deal_finance.settings import seed as default_seed
    return int(default_seed())


def default_fx_table(std: dict):
    """The market layer's FX table over the data's dates, from the configured default seed (an independent reference: see
run_quality)."""
    import datetime as _dt

    from deal_finance.assumptions import market_assumptions as ma
    from deal_finance.settings import seed as default_seed
    days = [d for df in std.values() for c in ("recorded_at",) if c in df.columns for d in (df[c].min(), df[c].max()) if d == d]
    start = min(days) - _dt.timedelta(days=60)
    end = max(days) + _dt.timedelta(days=700)
    return ma.fx_table(start, end, start, default_seed())

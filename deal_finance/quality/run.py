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

from deal_finance.quality.deals import resolve_deals
from deal_finance.quality.ids import repair_ids
from deal_finance.quality.ledger import Ledger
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
                mode: str = "full", day=None, state_path=None, window_days: int | None = None, write_state: bool = True) -> dict:
    """Returns {'std', 'raw', 'ledger', 'queue', 'summary', 'manifest'}; writes files when out_dir is given.

    mode="full": every drop. mode="daily" with `day`: loads only the drops in [day - window_days, day]; the window rows are
    READ-ONLY
    context (groups, candidates), only rows recorded on `day` (the delta) are returned, changed or written to the ledger and
    queue. With
    `state_path` the deal profiles come from the per-deal state table, which is then updated with the day (idempotent, and skipped
    when write_state is False).

    use_sequence turns on the id-numbering feature (ablation only: the headline numbers are without it). `master` replaces the
    master name list (the missing-from-master tests). `stages` chooses which checkpoint 2 stages run after the field rules."""
    if mode not in ("full", "daily"):
        raise ValueError("mode must be 'full' or 'daily'")
    if mode == "daily" and day is None:
        raise ValueError("a daily run needs `day`")
    t0 = time.time()
    cfg = cfg or quality_config()
    daily = mode == "daily"
    if daily:
        window_days = int(window_days if window_days is not None else cfg["daily"]["history_window_days"])
        span = (day - dt.timedelta(days=window_days), day)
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
    if "ids" in stages:
        with manifest.stage("s3_ids", rows_total(std, True), ledger, queue) as st:
            stage_counts["ids"] = repair_ids(std, cfg, ledger, queue, use_sequence=use_sequence)
            st.rows_out = rows_total(std, True)
    if "deals" in stages:
        with manifest.stage("s3_deals", rows_total(std, True), ledger, queue) as st:
            stage_counts["deals"] = resolve_deals(std, cfg, ledger, queue, state, day if daily else None)
            st.rows_out = rows_total(std, True)
            st.extra["profiles_from_state"] = state is not None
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
        (out / "run_manifest.json").write_text(json.dumps(manifest_dict, indent=2, sort_keys=True), encoding="utf-8")
    return {"std": std, "raw": raw, "ledger": ledger, "queue": queue, "summary": summary, "manifest": manifest_dict}

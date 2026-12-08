"""Run the quality stages built so far (S0 load, S1 standardise, S2 rules) and write their outputs.

Outputs under `out_dir`: std_<table>.parquet, dq_ledger.parquet, review_queue.parquet, quality_summary.json.
The raw layer is checksummed before and after: the run refuses to report success if it changed.
"""
from __future__ import annotations

import json
import time
from collections import Counter
from pathlib import Path

import pandas as pd

from deal_finance.quality.deals import resolve_deals
from deal_finance.quality.ids import repair_ids
from deal_finance.quality.ledger import Ledger
from deal_finance.quality.load import load_raw, raw_checksum
from deal_finance.quality.names import match_names
from deal_finance.quality.review import ReviewQueue
from deal_finance.quality.rules import run_rules
from deal_finance.quality.standardise import standardise
from deal_finance.settings import load_yaml


class RawLayerChanged(RuntimeError):
    pass


def quality_config() -> dict:
    return load_yaml("quality.yaml")


def run_quality(synth_root, out_dir=None, run_id: str = "q0001", ingested_at: str | None = None, cfg: dict | None = None,
                use_sequence: bool = False, master: list | None = None, stages: tuple = ("names", "ids", "deals")) -> dict:
    """Returns {'std', 'raw', 'ledger', 'queue', 'summary'}; writes files when out_dir is given.

    use_sequence turns on the id-numbering feature (ablation only: the headline numbers are without it). `master` replaces the
    master name
    list (the missing-from-master tests). `stages` chooses which of the checkpoint 2 stages run after the field rules."""
    t0 = time.time()
    cfg = cfg or quality_config()
    before = raw_checksum(synth_root)
    raw = load_raw(synth_root, ingested_at or cfg["ingested_at"])
    ledger, queue = Ledger(run_id), ReviewQueue(run_id)
    std = standardise(raw, cfg, ledger, queue)
    n_after_s1 = len(ledger.rows)
    raw_hash = {t: int(pd.util.hash_pandas_object(df.astype(str), index=False).sum()) for t, df in raw.items()}
    run_rules(std, cfg, ledger, queue)
    stage_counts = {}
    if "names" in stages:
        stage_counts["names"] = match_names(std, cfg, ledger, queue, master)
    if "ids" in stages:
        stage_counts["ids"] = repair_ids(std, cfg, ledger, queue, use_sequence=use_sequence)
    if "deals" in stages:
        stage_counts["deals"] = resolve_deals(std, cfg, ledger, queue)
    if raw_hash != {t: int(pd.util.hash_pandas_object(df.astype(str), index=False).sum()) for t, df in raw.items()}:
        raise RawLayerChanged("a raw frame changed during the run")
    after = raw_checksum(synth_root)
    if before != after:
        raise RawLayerChanged("the raw layer changed during the run")
    by_rule = Counter((r["rule"], r["action"]) for r in ledger.rows)
    summary = {"run_id": run_id, "raw_checksum": before, "raw_unchanged": True, "seconds": round(time.time() - t0, 2),
               "use_sequence": use_sequence, "stage_counts": stage_counts,
               "rows": {t: int(len(df)) for t, df in std.items()},
               "rows_not_used": {t: int((~df["dq_use"]).sum()) for t, df in std.items()},
               "ledger_rows": len(ledger.rows), "ledger_rows_after_standardise": n_after_s1, "review_items": len(queue.rows),
               "by_rule_action": {f"{r}|{a}": n for (r, a), n in sorted(by_rule.items())},
               "review_by_kind": dict(Counter(r["kind"] for r in queue.rows))}
    if out_dir is not None:
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        for t, df in std.items():
            df.assign(**{c: df[c].map(lambda x: None if x is pd.NaT else x) for c in df.columns if df[c].dtype == object}) \
                .to_parquet(out / f"std_{t}.parquet", engine="pyarrow")
        ledger.write(out / "dq_ledger.parquet")
        queue.write(out / "review_queue.parquet")
        (out / "quality_summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True), encoding="utf-8")
    return {"std": std, "raw": raw, "ledger": ledger, "queue": queue, "summary": summary}

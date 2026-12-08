"""Report data-quality metrics as a RANGE across seeds, never a single draw.

One seed's scale-slip recall can be 94% and another's 75%, so a single number would mislead. `evaluate_seeds` builds a
world per seed, runs the quality stages, scores them against the truth, and writes `quality_summary.json` with min, max and
the per-seed values of every metric. It builds data (the generator) and reads the truth, so it lives in the evaluation
package.
"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

from deal_finance.evaluation.quality_eval import evaluate_standardise_and_rules
from deal_finance.quality.run import run_quality
from deal_finance.synthetic.runner import Engine
from deal_finance.synthetic.spec import load_spec

METRICS = ("damaged", "recall", "repair_accuracy", "precision", "proposals", "proposals_correct")
NOTE = ("Ranges across seeds: one draw is not a result. The thresholds single_evidence_max_spread and low_max_spread were "
        "fixed at the commit that introduced this report and are not tuned on later data.")


def summarise_seeds(scores_by_seed: dict) -> dict:
    """{operator: {metric: {min, max, values{seed: value}}}} over the seeds; a None (metric not applicable) is skipped."""
    ops = {}
    for seed, scores in scores_by_seed.items():
        for op, s in scores.items():
            if op == "false_repairs":
                continue
            for metric in METRICS:
                v = s.get(metric)
                if v is not None:
                    ops.setdefault(op, {}).setdefault(metric, {})[str(seed)] = v
    out = {}
    for op, metrics in ops.items():
        out[op] = {m: {"min": min(vals.values()), "max": max(vals.values()), "values": vals}
                   for m, vals in metrics.items()}
    fr = {str(seed): s["false_repairs"]["on_undamaged_cells"] for seed, s in scores_by_seed.items() if "false_repairs" in s}
    out["false_repairs_on_undamaged_cells"] = {"min": min(fr.values()), "max": max(fr.values()), "values": fr} if fr else {}
    return out


def evaluate_seeds(seeds, profile: str = "realistic_rates", out_path=None, work_dir=None, overrides: dict | None = None) -> dict:
    scores, first_summary = {}, None
    work = Path(work_dir) if work_dir else Path(tempfile.mkdtemp(prefix="quality_seeds_"))
    for seed in seeds:
        over = {"profile": profile, "scan_share": {"invoices": 0, "bank": 0}}
        over.update(overrides or {})
        spec = load_spec(overrides=over, use_env=False)
        eng = Engine(spec, seed=int(seed), synth_root=work / f"s{seed}" / "synth", registry_root=work / f"s{seed}" / "reg")
        eng.build_through(eng.ensure_baseline()["end"])
        res = run_quality(eng.root, None, run_id=f"q{seed}")
        scores[seed] = evaluate_standardise_and_rules(res, eng.root)
        first_summary = first_summary or res["summary"]
    report = {"run": first_summary, "evaluation": {"profile": profile, "seeds": [int(s) for s in seeds], "note": NOTE,
                                                    "operators": summarise_seeds(scores)}}
    if out_path is not None:
        path = Path(out_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report, indent=2, sort_keys=True, default=str), encoding="utf-8")
    return report

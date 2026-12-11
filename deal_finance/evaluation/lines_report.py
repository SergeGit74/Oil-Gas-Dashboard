"""Run one world with the line-level repair stage and score it against the mess truth (Phase 3B step 1). One world per process.
Usage: python -m deal_finance.evaluation.lines_report --profile realistic_rates --seed 11 --out DIR"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from deal_finance.evaluation.lines_eval import score_lines
from deal_finance.evaluation.link_report import build_world
from deal_finance.quality.run import run_quality

STAGES = ("names", "ids", "deals", "links", "link_deals", "lines")


def lines_world(profile: str, seed: int, out: Path) -> dict:
    t0 = time.time()
    work = out / f"lines_{profile}_{seed}"
    eng, d_base, d_last, gen, indep = build_world(profile, seed, work)
    res = run_quality(eng.root, None, run_id="lines", stages=STAGES, fx_table=indep)
    r = {
        "profile": profile,
        "seed": seed,
        "stage_counts": res["summary"]["stage_counts"].get("lines"),
        "score": score_lines(res, eng.root),
        "stage_seconds": next(s["seconds"] for s in res["manifest"]["stages"] if s["stage"] == "s6_lines"),
        "seconds": round(time.time() - t0, 1),
    }
    out.mkdir(parents=True, exist_ok=True)
    (out / f"lines_{profile}_{seed}.json").write_text(json.dumps(r, indent=1, default=str), encoding="utf-8")
    import shutil

    shutil.rmtree(work, ignore_errors=True)
    return r


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", required=True)
    ap.add_argument("--seed", required=True, type=int)
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    r = lines_world(a.profile, a.seed, Path(a.out))
    print("done", a.profile, a.seed, r["seconds"], "s", json.dumps(r["stage_counts"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

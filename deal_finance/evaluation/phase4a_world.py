"""Phase 4 item 4a: build ONE standard (21-day) world with only the two states item 4a needs, in the layout phase4a_report reads: p3e_<profile>_<seed>/state_clean (the clean reference)
and state_v3 (the cleaned state, one full run with the v3 pipeline), next to synth/ and reg/ (the evaluation side keeps the truth there). One world per process.
Usage: python -m deal_finance.evaluation.phase4a_world --profile realistic_rates --seed 61 --out DIR"""

# ruff: noqa: E501
from __future__ import annotations

import argparse
from pathlib import Path

from deal_finance.evaluation.link_report import build_world
from deal_finance.evaluation.phase3c_report import _derive_line_key, _write_state
from deal_finance.evaluation.phase3d_report import restore_clean
from deal_finance.evaluation.phase4_world import STAGES
from deal_finance.quality.run import run_quality


def build(profile: str, seed: int, out: Path) -> Path:
    work = out / f"p3e_{profile}_{seed}"
    eng, d_base, d_last, gen, indep = build_world(profile, seed, work)
    run_quality(eng.root, work / "state_v3", run_id="v3", stages=STAGES, fx_table=indep)
    raw = run_quality(eng.root, None, run_id="raw", stages=(), fx_table=indep)
    restore_clean(raw["std"], eng.root)
    _derive_line_key(raw["std"]["ctrm_etrm_trades"])
    _write_state(raw["std"], raw["ledger"], raw["queue"], None, work / "state_clean")
    return work


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", required=True)
    ap.add_argument("--seed", required=True, type=int)
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    print("built", build(a.profile, a.seed, Path(a.out)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

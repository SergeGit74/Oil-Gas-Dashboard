"""Phase 5: score the detectors on one built world (phase4_world layout). Usage: python -m deal_finance.evaluation.phase5_report --world DIR --out DIR"""

# ruff: noqa: E501
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from deal_finance.evaluation.phase5_eval import score_world


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--world", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    t0 = time.time()
    world = Path(a.world)
    res, flags = score_world(world)
    res["seconds"] = round(time.time() - t0, 1)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    info = res["world"]
    tag = f"{info['profile']}_{info['seed']}"
    (out / f"phase5_{tag}.json").write_text(json.dumps(res, indent=1, default=str), encoding="utf-8")
    flags.to_parquet(out / f"phase5_flags_{tag}.parquet", index=False)
    print("done", tag, res["seconds"], "s", "flags", res["flags_total"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

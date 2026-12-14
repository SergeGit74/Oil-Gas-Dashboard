# ruff: noqa: E501
"""Phase 6 step 1 (evaluation-side harness): replay N refresh days on one synthetic world, one world at a time, and record the per-stage timings and peak memory.
Usage: python -m deal_finance.evaluation.phase6_replay --out DIR --profile realistic_rates --seed 81 --baseline-days 30 --days 30 --daily-rows 300 [--results FILE]
The baseline is built by the first refresh (its first day is the bootstrap: one full run). Nothing here reads the truth store."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import time
from pathlib import Path

from deal_finance.pipeline.refresh import refresh
from deal_finance.synthetic.runner import Engine
from deal_finance.synthetic.spec import load_spec


def peak_mb() -> float:
    try:
        import ctypes
        from ctypes import wintypes

        class PMC(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD), ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t), ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaNonPagedPoolUsage", ctypes.c_size_t), ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]

        pmc = PMC()
        pmc.cb = ctypes.sizeof(PMC)
        k32, ps = ctypes.WinDLL("kernel32"), ctypes.WinDLL("psapi")
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        ps.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(PMC), wintypes.DWORD]
        ps.GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb)
        return pmc.PeakWorkingSetSize / 1e6
    except Exception:
        return float("nan")


def run(out: Path, profile: str, seed: int, baseline_days: int, days: int, daily_rows: int, results: Path | None, retrain_weekday: int | None = 0) -> dict:
    over = {"profile": profile, "scan_share": {"invoices": 0, "bank": 0}, "daily_rows": daily_rows, "baseline": {"days": baseline_days, "warmup_days": 24}}
    eng = Engine(load_spec(overrides=over, use_env=False), seed=seed, synth_root=out / "synth", registry_root=out / "registry")
    base_end = eng.ensure_baseline()["end"]
    rows = []
    for i in range(1, days + 1):
        day = base_end + dt.timedelta(days=i)
        t0 = time.time()
        m = refresh(day, out, engine=eng, retrain_weekday=retrain_weekday, seed=seed)
        rec = {"day": day.isoformat(), "seconds": round(time.time() - t0, 1), "status": m["status"], "mode": m["quality"]["mode"], "peak_mb_so_far": round(peak_mb()),
               "stages": {s["stage"]: s["seconds"] for s in m["stages"]}, "gate_reasons": m["gate"]["reasons"], "walk": [(d["deal_id"], round(d["residual"], 2), d["closes"]) for d in m["walk"].get("deals", [])],
               "flags": m["anomalies"]["flags"], "recon_gl_allowed": m["recon_to_gl"]["dashboard_allowed"]}
        rows.append(rec)
        print(json.dumps(rec), flush=True)
        if results:
            results.write_text(json.dumps({"profile": profile, "seed": seed, "daily_rows": daily_rows, "rows": rows}, indent=1), encoding="utf-8")
    return {"rows": rows}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--profile", default="realistic_rates")
    ap.add_argument("--seed", type=int, default=81)
    ap.add_argument("--baseline-days", type=int, default=30)
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--daily-rows", type=int, default=300)
    ap.add_argument("--results")
    a = ap.parse_args(argv)
    run(Path(a.out), a.profile, a.seed, a.baseline_days, a.days, a.daily_rows, Path(a.results) if a.results else None)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

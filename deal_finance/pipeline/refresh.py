# ruff: noqa: E501
"""One finance refresh for one desk day: batch, quality (daily deltas on a state table, a full rebuild when needed), canonical views, reconciliation, P&L
snapshot and bridge, forecasts, anomaly detection, checks, the publish gate, the registry. SYNTHETIC DATA ONLY; every figure is an upper bound.

Runs in the CHILD process only (jobs/run_finance_refresh.py). Reads no truth store: the generator Engine writes its truth write-only and nothing here reads it.
The cleaned state of all days up to the desk day is kept in <out>/state (append-only daily deltas; a full run replaces it on a rebuild day)."""

from __future__ import annotations

import datetime as dt
import json
import shutil
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from deal_finance import registry
from deal_finance.assumptions import market_assumptions as ma
from deal_finance.checks.harness import CheckLog
from deal_finance.forecasting import backtest, cash_timing
from deal_finance.forecasting import models as M
from deal_finance.forecasting.metrics import mase_scale
from deal_finance.forecasting.series import build_first_release
from deal_finance.linkage import l2
from deal_finance.pipeline import gate as gate_mod
from deal_finance.pipeline import view_stage
from deal_finance.pipeline.manifest import RunManifest, config_hash
from deal_finance.pnl import asof, bridge, recon, recon_gl
from deal_finance.pnl.canonical import Canonical, load_clean
from deal_finance.quality.ids import possible_duplicates
from deal_finance.quality.ledger import Ledger
from deal_finance.quality.run import run_quality
from deal_finance.quality.state import flagged_deal_cells, rebuild_state
from deal_finance.settings import finance_config, load_yaml

QUALITY_STAGES = ("names", "ids", "deals", "links", "link_deals", "lines")  # the v3 pipeline (Phase 4/5 worlds)
DETECTORS = ("r1", "r2", "r3", "r4", "r5", "r6", "r7", "r8", "stat")  # R9 stays off (unscored on the generator's truth)
FORECAST_SERIES_EXTRA = ["inv_paid_amount", "inv_paid_count"]


# ---- the cleaned state store (append-only daily deltas) ------------------------------------------------------------------------


def _obj_clean(df: pd.DataFrame) -> pd.DataFrame:
    return df.assign(**{c: df[c].map(lambda x: None if x is pd.NaT else x) for c in df.columns if df[c].dtype == object})


def _append_frame(path: Path, delta: pd.DataFrame, day: dt.date, day_col: str, replace: bool = True) -> int:
    """Append a day's delta; rows of the same day already in the file are replaced (idempotent). Returns the row count after the write."""
    out = delta
    if path.exists():
        old = pd.read_parquet(path)
        if replace and day_col in old.columns:
            old = old[old[day_col] != day]
        out = pd.concat([old, delta], ignore_index=True) if len(old) else delta
    _obj_clean(out).to_parquet(path, engine="pyarrow", index=False)
    return len(out)


def _append_table(path: Path, rows_writer, day: dt.date) -> None:
    """Ledger and review queue: the day's rows are written to a temporary Parquet file and concatenated with the accumulated ones (same schema)."""
    tmp = path.with_suffix(".delta.tmp")
    rows_writer(tmp)
    new = pq.read_table(tmp)
    tmp.unlink()
    if path.exists():
        old = pq.read_table(path)
        keep = [i for i, s in enumerate(old.column("source_id").to_pylist()) if not str(s).startswith(day.isoformat() + "/")]
        new = pa.concat_tables([old.take(keep), new])
    pq.write_table(new, path)


def _write_full(store: Path, res: dict) -> None:
    if store.exists():
        shutil.rmtree(store)
    store.mkdir(parents=True)
    for t, df in res["std"].items():
        _obj_clean(df).to_parquet(store / f"std_{t}.parquet", engine="pyarrow", index=False)
    res["ledger"].write(store / "dq_ledger.parquet")
    res["queue"].write(store / "review_queue.parquet")
    lk = res["links"]
    (lk["links"] if lk else pd.DataFrame()).to_parquet(store / "dq_links.parquet", engine="pyarrow", index=False)
    (lk["unlinked"] if lk else pd.DataFrame()).to_parquet(store / "dq_unlinked.parquet", engine="pyarrow", index=False)


def _append_day(store: Path, res: dict, day: dt.date) -> dict:
    counts = {}
    for t, df in res["std"].items():
        counts[t] = _append_frame(store / f"std_{t}.parquet", df, day, "recorded_at")
    _append_table(store / "dq_ledger.parquet", res["ledger"].write, day)
    _append_table(store / "review_queue.parquet", res["queue"].write, day)
    lk = res["links"]
    if lk:
        _append_frame(store / "dq_links.parquet", lk["links"], day, "recorded_on")
        _append_frame(store / "dq_unlinked.parquet", lk["unlinked"], day, "recorded_at")
    return counts


def _store_counts(store: Path) -> dict:
    return {p.stem[4:]: pq.read_metadata(p).num_rows for p in sorted(store.glob("std_*.parquet"))}


def independent_fx(history_start: dt.date, cfg: dict):
    c = cfg["pipeline"]["fx"]
    return ma.fx_table(history_start, history_start + dt.timedelta(days=int(c["span_days"])), history_start, int(c["seed"]))


# ---- stages -------------------------------------------------------------------------------------------------------------------


def _quality(eng, store: Path, day: dt.date, fx, cfg: dict, run_id: str, rebuild: bool, manifest: RunManifest) -> dict:
    """Bring the cleaned state to `day`. Returns {mode, days, rows_delta, counts, summary}."""
    progress_path = store / "progress.json"
    last = dt.date.fromisoformat(json.loads(progress_path.read_text())["last_day"]) if progress_path.exists() else None
    state_path = store / "deal_state.parquet"
    gap = None if last is None else (day - last).days
    qcfg = cfg["pipeline"]["quality"]
    last_full = json.loads(progress_path.read_text()).get("last_full_seconds") if progress_path.exists() else None
    forced = (
        rebuild
        or last is None
        or gap is None
        or gap < 0
        or gap > int(cfg["pipeline"]["catch_up_max_days"])
        or not state_path.exists()
    )
    cheap = qcfg["mode"] == "full" or (qcfg["mode"] == "auto" and last_full is not None and last_full <= float(qcfg["full_budget_seconds"]))
    full = forced or cheap
    info = {"mode": "full" if full else "daily", "days": [], "rows_delta": {}, "reason": None}
    if full:
        info["reason"] = (
            "rebuild day"
            if rebuild
            else "first run, a gap, or no state table"
            if forced
            else f"full run is cheap (last {last_full}s <= {qcfg['full_budget_seconds']}s)"
        )
        with manifest.stage("quality_full") as st:
            res = run_quality(eng.root, None, run_id=run_id, stages=QUALITY_STAGES, fx_table=fx, mode="full", until=day)
            _write_full(store, res)
            days = sorted({d for df in res["std"].values() for d in df["recorded_at"]})
            rebuild_state(res["std"], days, flagged_deal_cells(res["ledger"])).to_parquet(state_path, index=False)
            st.rows_out = sum(len(df) for df in res["std"].values())
            info["rows_delta"] = {t: int(len(df)) for t, df in res["std"].items()}
            info["summary"] = {k: res["summary"][k] for k in ("seconds", "ledger_rows", "review_items", "raw_unchanged")}
            info["full_seconds"] = float(res["summary"]["seconds"])
        info["days"] = [day.isoformat()]
    else:
        todo = (
            [last + dt.timedelta(days=i) for i in range(1, gap + 1)] if gap > 0 else [day]
        )  # gap 0: the same day again (idempotent replace)
        for d in todo:
            with manifest.stage(f"quality_daily_{d.isoformat()}") as st:
                res = run_quality(
                    eng.root, None, run_id=run_id, stages=QUALITY_STAGES, fx_table=fx, mode="daily", day=d, state_path=state_path
                )
                _append_day(store, res, d)
                st.rows_out = sum(len(df) for df in res["std"].values())
                st.extra["raw_unchanged"] = res["summary"]["raw_unchanged"]
            info["days"].append(d.isoformat())
            info["rows_delta"] = {t: info["rows_delta"].get(t, 0) + int(len(df)) for t, df in res["std"].items()}
            info["summary"] = {k: res["summary"][k] for k in ("seconds", "ledger_rows", "review_items", "raw_unchanged")}
    progress_path.write_text(json.dumps({"last_day": day.isoformat(), "last_full_seconds": info.get("full_seconds", last_full)}), encoding="utf-8")
    info["counts"] = _store_counts(store)
    return info


def _reconciliation(can: Canonical, frames: dict, T, fx) -> tuple:
    cur = can.as_of(T)
    links, unl = frames["links"], frames["unlinked"]
    lk, _ev = l2.l2a_freight(frames, links, cur["trades"], cur["invoices"])
    pops = {}
    own = links[~links["inherited"].astype(bool) & (links["recorded_on"] <= T)] if len(links) else links
    for lt in ("L1", "L3", "L4"):
        a = set(own[own["link_type"] == lt]["left_record"]) if len(own) else set()
        b = set(unl[(unl["link_type"] == lt) & (unl["recorded_at"] <= T)]["record"]) if len(unl) else set()
        pops[lt] = len(a | b)
    pops["L2a"] = int((cur["trades"]["trade_type"] == "Freight").sum())
    layers = recon.layer_table(links, unl, lk, pops, T)
    prices = frames.get("price_feeds")
    return layers, cur, recon.uniqueness_report(cur), prices


def _walk(can: Canonical, frames: dict, T, fx, tol: float) -> dict:
    deals = bridge.scenario_deal(frames["trades"])
    if not deals:
        return {"status": "no_scenario_deal", "deals": []}
    out = []
    for d in deals:
        r = bridge.bridge_for_deal(can, d, T, fx)
        out.append(
            {
                "deal_id": d,
                "entry_netback": r["entry_netback"],
                "final_netback": r["final_netback"],
                "components": r["components"],
                "residual": r["residual"],
                "closes": bool(abs(r["residual"]) <= tol),
                "quantity_conflict": r["quantity_conflict"],
            }
        )
    return {"status": "computed", "residual_tolerance_usd_mt": tol, "deals": out}


def _previous_snapshot(out_dir: Path):
    rid = registry.latest_run_id(out_dir / "registry")
    if not rid:
        return None
    mpath = out_dir / "runs" / rid / "manifest.json"
    if not mpath.exists():
        return None
    m = json.loads(mpath.read_text(encoding="utf-8"))
    day = m.get("desk_day")
    snap = out_dir / "runs" / rid / f"pnl_snapshot_{day}_v1.parquet"
    return (dt.date.fromisoformat(day), snap) if snap.exists() else None


def _forecasts(frames: dict, cur_invoices: pd.DataFrame, T, run_dir: Path, store: Path, full: bool) -> tuple:
    cfg = load_yaml("forecasting.yaml")
    H = int(cfg["horizon_days"])
    series = build_first_release(frames, tuple(cfg["skip_drop_kinds"]))
    sel_path = store / "forecast_selection.json"
    sel = json.loads(sel_path.read_text()) if sel_path.exists() else {}
    names = list(cfg["series"]) + FORECAST_SERIES_EXTRA
    min_err = int(cfg["interval"]["min_realised_errors"])
    q_lo, q_hi = cfg["interval"]["quantiles"]
    rows, status = [], {}
    for name in names:
        y = series[name].astype(float)
        if len(y) < int(cfg["first_origin_index"]) + H + 1:
            status[name] = f"insufficient history ({len(y)} days)"
            continue
        retrain = full or name not in sel
        fc, _ = backtest.run(y, cfg, name=name, models=None if retrain else {sel[name]: M.MODELS[sel[name]]})
        if retrain:
            if fc.empty:
                status[name] = "no backtest rows"
                continue
            sel[name] = backtest.select(backtest.leaderboard(fc, cfg), cfg)["selected"]
        model = sel[name]
        out = M.MODELS[model](y, H, min_cycles=int(cfg["min_seasonal_cycles"]), ctx=None)
        if out is None:
            model, out = "median28", M.MODELS["median28"](y, H)
        scale = mase_scale(y.to_numpy())
        sigma = 1.25 * scale if scale == scale else float(y.std())
        for k in range(1, H + 1):
            p = float(out["pred"][k - 1])
            g = fc[(fc["model"] == model) & (fc["step"] == k)] if len(fc) else fc
            if len(g) >= min_err:
                e = (g["actual"] - g["pred"]).to_numpy()
                lo, hi, basis = p + float(pd.Series(e).quantile(q_lo)), p + float(pd.Series(e).quantile(q_hi)), "realised_errors"
            else:
                lo, hi, basis = p - 1.2816 * sigma, p + 1.2816 * sigma, "seasonal_naive_in_sample"
            rows.append(
                {
                    "series": name,
                    "model": model,
                    "origin_date": y.index[-1].date().isoformat(),
                    "target_date": out["dates"][k - 1].date().isoformat(),
                    "step": k,
                    "pred": p,
                    "lo": lo,
                    "hi": hi,
                    "interval_basis": basis,
                    "selected": True,
                    "explain": json.dumps(
                        {"method": out["explain"]["method"], "summary": out["explain"]["summary"]}, default=float
                    ),
                }
            )
        status[name] = f"{model}"
    if "inv_paid_amount" in series.columns and len(series) >= int(
        cfg["first_origin_index"]
    ):  # cash timing: the invoice-level model, no interval
        try:
            ct = cash_timing.forecast(frames["invoices"][frames["invoices"]["recorded_at"] <= T], pd.Timestamp(T), H)
            for k in range(1, H + 1):
                rows.append(
                    {
                        "series": "inv_paid_amount",
                        "model": "cash_timing",
                        "origin_date": str(T),
                        "target_date": str(T + dt.timedelta(days=k)),
                        "step": k,
                        "pred": float(ct["pred"][k - 1]),
                        "lo": None,
                        "hi": None,
                        "interval_basis": "none",
                        "selected": False,
                        "explain": json.dumps({"method": "cash_timing", "summary": ct["explain"]["summary"]}, default=float),
                    }
                )
        except Exception as exc:  # a missing cash-timing forecast is reported, never fatal
            status["cash_timing"] = f"not run: {type(exc).__name__}"
    sel_path.write_text(json.dumps(sel), encoding="utf-8")
    df = pd.DataFrame(rows, columns=gate_mod.FORECAST_COLUMNS + ["explain"])
    df.to_parquet(run_dir / "forecasts.parquet", index=False)
    return df, status


# ---- the run ------------------------------------------------------------------------------------------------------------------


def refresh(
    day: dt.date,
    out_dir,
    engine=None,
    run_id: str | None = None,
    retrain_weekday: int | None = 0,
    force_full: bool = False,
    seed: int | None = None,
) -> dict:
    """Run one refresh for `day` and return the manifest dict (status 'published', 'gate_failed' or 'failed'). `latest` moves only when the gate passed."""
    from deal_finance.settings import seed as default_seed
    from deal_finance.synthetic.runner import Engine

    cfg = finance_config()
    out_dir = Path(out_dir)
    seed = int(seed if seed is not None else default_seed())
    run_id = run_id or f"R{day:%Y%m%d}T{dt.datetime.now(dt.timezone.utc):%H%M%S}"
    run_dir = out_dir / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    store = out_dir / "state"
    store.mkdir(parents=True, exist_ok=True)
    manifest = RunManifest(
        run_id, day, seed, config_hash(cfg["pipeline"], load_yaml("anomaly.yaml"), load_yaml("forecasting.yaml"))
    )
    checks = CheckLog()
    try:
        eng = engine or Engine(seed=seed, synth_root=out_dir / "synth", registry_root=out_dir / "registry")
        with manifest.stage("batch") as st:
            drops = eng.build_through(day, desk_date=day)
            manifest.data["batches"] = [
                {"day": d.day.isoformat(), "kind": d.kind, "rows": d.n_rows, "checksum": d.checksum, "reused": d.reused}
                for d in drops[-3:]
            ]
            st.rows_out = sum(d.n_rows for d in drops)
            st.extra["new_days"] = sum(1 for d in drops if not d.reused)
        fx = independent_fx(eng.ensure_baseline()["history_start"], cfg)
        rebuild = bool(
            force_full
            or (retrain_weekday is not None and day.weekday() == retrain_weekday and (store / "progress.json").exists())
        )
        q = _quality(eng, store, day, fx, cfg, run_id, rebuild, manifest)
        manifest.data["quality"] = {k: q[k] for k in ("mode", "days", "reason", "summary", "rows_delta")}
        with manifest.stage("canonical") as st:
            frames = load_clean(store)
            frames["price_feeds"] = pd.read_parquet(store / "std_price_feeds.parquet")
            can = Canonical(frames)
            st.rows_out = sum(len(frames[k]) for k in ("trades", "erp", "invoices", "bank", "terminal"))
        with manifest.stage("reconciliation") as st:
            layers, cur, uniq, _ = _reconciliation(can, frames, day, fx)
            layers.assign(top_break_reasons=layers["top_break_reasons"].astype(str)).to_parquet(
                run_dir / "recon_layers.parquet", index=False
            )
            gl = recon_gl.recon_to_gl(can, day, fx, None, basis=cfg["pipeline"]["basis"], quarantined=frames["quarantined"])
            gl["items"].to_parquet(run_dir / "recon_to_gl_items.parquet", index=False)
            manifest.data["recon_to_gl"] = {
                k: gl[k]
                for k in (
                    "as_of",
                    "operational_pnl",
                    "gl_pnl",
                    "difference",
                    "gross_difference",
                    "unexplained_share",
                    "dashboard_allowed",
                    "dashboard_text",
                )
            }
            st.rows_out = len(layers)
        with manifest.stage("pnl") as st:
            basis = cfg["pipeline"]["basis"]
            snap = asof.write_snapshot(can, day, fx, basis, run_dir)
            tol = float(load_yaml("pnl.yaml")["bridge"]["residual_tolerance_usd_mt"])
            manifest.data["walk"] = _walk(can, frames, day, fx, tol)
            self_ok = asof.verify_snapshot(Canonical(asof.frames_through(frames, day)), day, fx, basis, snap)
            prev, regress = _previous_snapshot(out_dir), None
            if prev is not None and q["mode"] == "daily" and prev[0] < day:
                p_snap = {
                    "path": str(prev[1]),
                    "checksum": asof.checksum(pd.read_parquet(prev[1])),
                    "as_of": prev[0].isoformat(),
                    "basis": basis,
                }
                regress = bool(asof.verify_snapshot(can, prev[0], fx, basis, p_snap))
            elif prev is not None:
                regress = None  # a rebuild (or the first run) may legitimately revise earlier days: reported, not gated
            manifest.data["snapshot"] = {
                "rows": snap["rows"],
                "checksum": snap["checksum"],
                "self_consistent": bool(self_ok),
                "previous_day_regression": regress,
                "previous_day": None if prev is None else prev[0].isoformat(),
            }
            leaks = asof.leakage_check(can, day)["leaks"]
            st.rows_out = snap["rows"]
        with manifest.stage("forecast") as st:
            fdf, fstatus = _forecasts(frames, cur["invoices"], day, run_dir, store, full=rebuild)
            manifest.data["forecast_status"] = fstatus
            st.rows_out = len(fdf)
        with manifest.stage("anomaly") as st:
            from deal_finance.anomaly.run import detect

            ledger = Ledger("x")
            ledger.rows = pd.read_parquet(store / "dq_ledger.parquet").to_dict("records")
            dups = possible_duplicates(ledger)
            flags = detect(frames, frames["price_feeds"], day, fx, run_id=run_id, ledger_dups=dups, only=DETECTORS)
            flags.to_parquet(run_dir / "anomalies.parquet", index=False)
            manifest.data["anomalies"] = {
                "flags": int(len(flags)),
                "by_type": flags["anomaly_type"].value_counts().to_dict() if len(flags) else {},
                "by_priority": flags["investigation_priority"].value_counts().to_dict() if len(flags) else {},
            }
            st.rows_out = len(flags)
        with manifest.stage("view") as st:
            try:
                manifest.data["withheld"] = view_stage.build(frames, flags, can, day, fx, cfg["pipeline"]["basis"], run_dir, store, manifest.data["walk"], store / "dq_ledger.parquet")
                st.rows_out = manifest.data["withheld"]["n_withheld"]
            except Exception as exc:                  # display tables only: a failure is reported, never gated
                manifest.data["withheld"] = {"error": f"{type(exc).__name__}: {exc}"[:300]}
        with manifest.stage("checks") as st:
            shutil.copy(store / "review_queue.parquet", run_dir / "review_queue.parquet")
            expected = q["counts"]
            ctl_ok = (
                all(int(n) == int(expected[t]) for t, n in _store_counts(store).items())
                and q.get("summary", {}).get("raw_unchanged", True) is True
            )
            checks.record("store_row_counts", "pass" if ctl_ok else "fail", expected)
            manifest.data["checks"] = checks.to_manifest()
            st.rows_out = len(checks.results)
        with manifest.stage("gate") as st:
            evidence = {
                "layers": layers.to_dict("records"),
                "uniqueness": uniq,
                "snapshot_regression": bool(self_ok),
                "leaks": leaks,
                "control_totals_ok": ctl_ok,
                "bridge_ran": manifest.data["walk"]["status"] in ("computed", "no_scenario_deal"),
                "recon_gl_ran": "recon_to_gl" in manifest.data,
                "forecast_columns": list(fdf.columns),
                "anomaly_columns": list(flags.columns),
            }
            verdict = gate_mod.evaluate(evidence, cfg["pipeline"])
            manifest.data["gate"] = verdict
        with manifest.stage("publish") as st:
            tables = {}
            for p in sorted(run_dir.glob("*.parquet")):
                tables[p.stem] = {"rows": pq.read_metadata(p).num_rows}
            manifest.data["tables"] = tables
            status = "published" if verdict["passed"] else "gate_failed"
            m = manifest.finish(status)
            registry.upsert(
                "finance_runs",
                {
                    "run_id": run_id,
                    "desk_date": day.isoformat(),
                    "started_at": m["started_at"],
                    "finished_at": m["finished_at"],
                    "status": status,
                    "seed": seed,
                    "baseline_id": eng.ensure_baseline()["baseline_id"],
                    "config_hash": m["config_hash"],
                    "code_version": m["code_version"],
                    "n_checks": len(verdict["checks"]),
                    "n_failed": len(verdict["reasons"]),
                    "published": bool(verdict["passed"]),
                    "message": "; ".join(verdict["reasons"])[:500],
                },
                out_dir / "registry",
            )
            manifest.write(run_dir)
            if verdict["passed"]:
                registry.set_latest(run_id, out_dir / "registry")
        return manifest.data
    except BaseException as exc:
        manifest.data["error"] = f"{type(exc).__name__}: {exc}"[:800]
        manifest.finish("failed")
        manifest.write(run_dir)
        raise

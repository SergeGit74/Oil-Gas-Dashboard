# Finance refresh job (Phase 6)

SYNTHETIC DATA ONLY. Every figure the job produces is an upper bound on what a real ledger would give. The job is OFF by default.

## What it is

One extra scheduler job, `finance_refresh`, that runs `python -m jobs.run_finance_refresh` as a **subprocess** with a timeout and publishes one run per desk day to
`outputs/finance/runs/<run_id>/`. The news collection, the 05:30 brief, `claim_daily_run`, `cost_run` and demo mode are unchanged: the finance job is a separate
APScheduler job (own thread, `max_instances=1`, `coalesce=True`), so a failed, hung or slow finance run cannot block a collection cycle or the brief.

## Turn it on

| Variable | Default | Meaning |
|---|---|---|
| `FINANCE_ENABLED` | `false` | Off: nothing is registered and the scheduler is identical to before (a test compares the job list). |
| `FINANCE_REFRESH_TIMEOUT_MIN` | `20` | The child is killed (whole process tree) after this many minutes; status `failed`, detail `timeout after N minutes`. |
| `FINANCE_SEED` | the configured seed | Seed of the synthetic world. |
| `FORECAST_FULL_RETRAIN_WEEKDAY` | `monday` | Weekly full rebuild of the cleaned state and full forecast re-selection on this weekday (name or 0-6). |
| `FINANCE_STALE_HOURS` | `36` | A `degraded` row "stale" is logged (once a day) when the newest published run is older than this. |
| `FINANCE_MIN_FREE_MB` | `0` (check off) | Skip the run (job_runs `skipped`) when free physical memory is below this (Windows only, `GlobalMemoryStatusEx`; skipped elsewhere). |
| `FINANCE_USE_MARKET_FEATURES` | `false` | Reserved: the synthetic walk is the default; the Phase 4B ablation found no market-context effect. |

A bad value disables the finance job with a logged warning; it never stops the scheduler. The variables live in `finance_config.py`, not in `config.py`.

## When it runs

- Local mode: an interval job every `COLLECTION_INTERVAL_MINUTES` (id `finance_refresh`) and a cron at 05:20 desk time (`finance_refresh_0520`, ten minutes before the brief).
  Both call the same function. It returns at once when a published run for today's desk day exists ("done today"), otherwise it claims
  `claim_daily_run("finance_refresh", desk_day, 2, 30)`: at most 2 attempts a day, 30 minutes apart.
- Deployment mode: one cron job at minute 5 of each `DEPLOY_RUN_HOURS` hour.
- Demo mode: nothing is registered; the function and the child both refuse (`demo_mode.block_in_demo`).
- No `cost_run`: no paid call is made, and a `run_costs` row would appear in the dashboard's run list.

## One refresh

batch (generator, idempotent per day) -> quality (daily deltas on the per-deal state table; a full run on the first run, after a gap of more than 7 days, or on the
retrain weekday) -> canonical views -> reconciliation layers and recon_to_gl -> P&L as-of snapshot, TERM-0001 bridge -> forecasts -> anomaly detection (R1-R8 and the
statistical layer; R9, item 4a and the withheld-flag view stay off) -> checks -> publish gate -> registry (`latest` moves only when the gate passed).
`manifest.json` holds the run id, code version, config hash, seed, desk day, batches, per-stage timings, check results, the walk status, the gate result and reasons.

## What a passing gate means

A passing gate means **structurally sound data**: keys unique, no fan-out in the one-to-one layers, the as-of snapshot reproducible on frames cut at T with no future
rows, control totals, the reconciliation floors (L1 0.60, L3 0.55, L4 0.45 of the matched share, from the measured Phase 3 layers), valid forecast and anomaly outputs,
and the bridge and the GL reconciliation having RUN. It does **not** mean every walk closes: the TERM-0001 residual is written to the manifest and shown, never gated
(it closes in few worlds). Thresholds are frozen (log row 59, `tests/finance/test_fin_gate_config.py`).

## Health and alerts

`jobs/finance_health.py` (a new file; `jobs/source_health.py` is not edited): every run writes one `job_runs` row, `finance_refresh`, status `success`, `degraded` (gate
failed, or stale) or `failed` (error, crash, timeout), skipped rows for a low-memory skip. After 2 consecutive `failed`/`degraded` rows `alerts.send_alert` is called.
The dashboard's source-health list does not show finance until `SOURCE_HEALTH_CONFIG` gets an entry (an original-file edit that was not approved).

## Failure isolation

The parent never raises into the scheduler: every error becomes a `job_runs` row. A failed run leaves `latest` untouched. A child lock file in `outputs/finance`
(`refresh.lock`, stale after the timeout plus 5 minutes) stops two refreshes at once. The child runs at BELOW_NORMAL priority on Windows.

## Dashboard image

`statsmodels`, `scikit-learn`, `mlflow` and `duckdb` are finance-only (`requirements-finance.txt`). The scheduler side (`finance_config.py`, `jobs/finance_hook.py`,
`jobs/finance_health.py`) imports none of them (a test imports `jobs.scheduler` with those libraries blocked); only the child process loads `deal_finance.pipeline`.
Original files edited: `jobs/scheduler.py`, one import line and one call line in `register_jobs` (a test pins that the diff is exactly those two lines).

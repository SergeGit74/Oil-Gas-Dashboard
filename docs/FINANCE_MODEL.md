# Finance model (skeleton, Phase 1)

**All deal-finance data is synthetic.** Illustrative only. This file records the grain of every table; later phases fill
in the canonical tables. Commercial conventions are listed in `docs/DOMAIN_ASSUMPTIONS.md` (Phase 8) with a status.

## Bitemporal fields
Every fact table carries `valid_date` (when it applies in the business) and `recorded_at` (when the system learned it),
plus `source_system`, `source_id`, `source_filename`, `ingestion_timestamp` and `is_synthetic`. An as-of query for T uses
`recorded_at <= T` (a plain date means the end of that day).

## Source systems (data contracts: `deal_finance/schemas/sources.py`)
| Source | Grain in the sample files | Row key in the sample |
|---|---|---|
| ctrm_etrm_trades | one trade line; `trade_id` is a deal-level id that repeats | none: a line surrogate key is created in standardisation |
| erp_accounting | one posting | `document_no` |
| invoice_settlement | one invoice line | none reliable (`invoice_no` can be blank or repeated) |
| bank_statements | one bank movement | `bank_txn_id` |
| terminal_events | one event; `voyage_id` is unique per row | none |
| price_feeds | one assessment (date, benchmark, product, curve month) | none |

The generator (Phase 2) emits a deal-level `deal_id` and a unique line-level `trade_id`; the samples' repeated-id
pattern becomes an "id reuse" mess operator. Matching must not rely on ids alone.

## Canonical entities (to be defined in Phase 2B and 3)
counterparty, contract_terms, deal, lot, cargo, terminal_event, invoice_header, invoice_line, erp_posting, bank_txn,
allocation, price_curve, fx_rate. Grain per entity is added here when the table is built.

## Market assumptions (Phase 1, `deal_finance/assumptions/`)
`price_curve` and `fx_rate` rows: `valid_date`, `recorded_at`, `as_of_ts`, `source`, plus `price_source`
(`real_proxy` or `synthetic_walk`) on prices. Real prices come from the dashboard store through read-only helpers and are
indicative public proxies, never settlement prices.

## Metric registry
`deal_finance/config/metrics.yaml`, read through `deal_finance/pnl/metrics.py`. A metric is defined once there.

## Storage
Run outputs are Parquet under `outputs/finance/` (gitignored). Registries (`finance_runs`, `synthetic_batches`) are Parquet
files in `outputs/finance/registry/`; the `latest` pointer is `outputs/finance/latest.json`. The dashboard reads these
with pandas + pyarrow (`finance_store.py`); DuckDB is only a compute engine.

## Synthetic data engine (Phase 2)

`deal_finance/synthetic/` builds the raw files the later phases clean, match, reconcile and forecast. **All of it is
synthetic.** Settings: `deal_finance/config/synth_spec.yaml` (environment overrides: `SYNTH_BASELINE_DAYS`,
`FINANCE_BASELINE_END`, `FINANCE_BASELINE_ANCHOR`, `SYNTH_DAILY_ROWS`, `SYNTH_MAX_TOTAL_MULTIPLIER`, `SCAN_SHARE_INVOICES`,
`SCAN_SHARE_BANK`, `SYNTH_PROFILE`). Run: `python -m deal_finance.synthetic --through baseline` (refuses in `DEMO_MODE`).

### Drops, recorded_at and history
A *drop* is the set of rows whose `recorded_at` falls on one day. Each drop is a folder with the six CSVs in the sample layout
(the trades file also has `deal_id`) and a `scans/` folder. The row's `valid_date` is its business date column; its
`recorded_at` is the drop's date, so a late invoice sits in a later drop than its `invoice_date`. Deals are created during a
warm-up (`warmup_days`, default 21) before the baseline, and the warm-up days are ordinary drops of kind `history`: every row sits
in the drop of its true recorded date. (An earlier design loaded everything recorded before the baseline into one opening drop
with a single `recorded_at`; 2,537 of 2,782 rows had really been recorded up to 21 days earlier, so as-of reproduction before the
baseline start would have been impossible. Verification log row 9.) The history drops start small and fill up as the lifecycle
catches up; the baseline days after them are in steady state, about `daily_rows` a day.

Layout (gitignored, under `data_synth/`): `history/<day>/`, `baseline/<day>/`, `batches/<day>/`, `_truth/<day>/`,
`baseline_counts.json`.

### Baseline anchoring and the cap
The baseline is anchored once, in the `synthetic_baseline` registry (Parquet): `fixed` uses the configured end date (default
2026-09-22: tests, CI and the demo snapshot); `first_run` ends at the day before the first desk date, so real prices line up and
no months of daily batches are back-filled. After that the registry wins; changing the setting does not move the baseline.

`SYNTH_MAX_TOTAL_MULTIPLIER` (default 10) caps *all rows ever generated* at that multiple of the **frozen baseline count**: every
row recorded from the history start through the baseline end, history and baseline drops together (`baseline_counts.json` `n_rows`;
it also lists `history_rows` and `baseline_rows`). The warm-up length is stored with the baseline and cannot change afterwards. Before building a day after the baseline the engine adds up the rows already
registered; once the total reaches the cap, that day and every later one is *events-only*: no new deals, only what the
existing deals still have to record. The flag is stored per day in `synthetic_batches.events_only`. Worked example with the
defaults: a baseline of about 5,800 rows gives a cap of about 58,000; at about 300 rows a day the cap is reached roughly 175 days
after the baseline, after which daily volume shrinks as open deals finish. Raise the multiplier to run longer. With
`first_run` anchoring the clock starts at the first desk day, not at the fixed date.

### Generated tables (grain)
| Table | Grain | Notes |
|---|---|---|
| trades | one row per version of a trade line | `trade_id` unique per line, `deal_id` per deal; a floating price has a Provisional row, then an Amended row; Settled rows close finished deals. The "id reuse" operator reproduces the samples' repeating `trade_id` |
| ERP | one posting | accrual, its `-REV` reversal, the invoice posting, revenue and its price adjustment, FX revaluation, claims, reallocations; no purchase-cost account (the samples have none) |
| invoices | one invoice line version | an invoice header has one line per lot; a status update (`Paid`) is a later row with the same key |
| bank | one movement | combined payments (several lines) and partial payments (two movements); EUR and AED movements are in their own currency and account |
| terminal | one event version | six events per lot; `Final` and `Corrected` rows supersede the provisional hours |
| prices | one benchmark, curve month and day | five benchmarks, M+0 and M+1; business days only; after the baseline the Brent row may be a real dashboard close, source `Dashboard proxy` |

### Truth stores (write-only; read only by `deal_finance/evaluation`)
`_truth/<day>/`: `mess_truth.parquet` (table, row uid, file row number, column, original, corrupted, operator, detail),
`anomalies.parquet` (type, deal, size in USD, scenario, locations), `facts.json` (scenario components, allocations, price
sources), `scans.parquet`, `clean_<table>.parquet` (the clean value of every cell), `locations.json`. Global:
`weekday_multipliers.json`. Isolation is checked by an import and string scan (`test_fin_synth_truth.py`); it guards against
accidental use and is not a security boundary.

### Scenarios
`TERM-0001` (a four-lot term contract, entry netback 14.0 USD/t, final 6.0, planted components: pricing period -3.0, FX -0.8,
provisional-to-actual freight -1.5, late demurrage -2.2, cost reallocation -0.5; all inside the baseline). Its trade date and every
invoice, payment, ERP and reallocation date fall on business days (rolled forward, order kept); ships and terminal events are not
adjusted. It starts 7 days before the baseline so that, after rolling, it still finishes inside a 14-day baseline whatever weekday the
baseline starts on (tested for 14 start dates). `DUP-0001` (a
duplicated freight invoice), `REALLOC-0001` (a net-zero reallocation between two deals), `SCAN-0001` (an invoice present only as
a scan). Their offsets are in `synth_spec.yaml`; scenarios that start before the baseline need a warm-up at least as long.

### Known simplifications
Lags are compressed (an invoice cycle takes days, not weeks); purchase cost is not booked in the ERP; paper hedges generate no
cash or postings; GL accounts for inspection and agency reuse the storage and freight accounts; the FX path is a seeded walk
anchored on a configured last value; all commercial conventions are simplified and to be validated with a practitioner.

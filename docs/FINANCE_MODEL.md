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

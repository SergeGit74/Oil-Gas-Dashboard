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

## Data quality (Phase 2B, in progress)

Code: `deal_finance/quality/` (S0 load, S1 standardise, S2 rules, ledger, review queue); scoring: `deal_finance/evaluation/quality_eval.py`
(the only code that reads the truth). Settings: `deal_finance/config/quality.yaml`. Run: `python -m deal_finance.quality`.
Built so far (checkpoint 1): load, standardise, the field-level rules, the ledger and the queue. Identifier repair, name matching,
linkage and scan extraction follow.

**Limits, stated up front**
- **The layout parser fits my renderer only.** The scan extractor (to come) reads the one layout `synthetic/documents.py` draws. It is not
  a general invoice reader and says nothing about real documents.
- **The master lists come from the generator's vocabulary.** The counterparties, vendors, terminals and vessels the quality code matches
  against are `config/vocabulary.yaml`, the same invented names that generate the data. A real lake's master data would be messier and
  incomplete; the evaluation therefore also tests names missing from the master list.
- **Clean-scan OCR is not the headline.** Tesseract reads the clean scans without error (716 of 716 key fields), which shows they are
  legible and nothing more. The OCR numbers that count are on the degraded render set (to come).
- **Everything is measured on data my generator made.** Id blocks, the FX path and the scan layout come from it, so a matcher can look
  better than it would on real data. Headline numbers are reported without the id-sequence feature, on held-out days, and for a second seed.

**The ledger** (`dq_ledger`): one row for every change or flag: `ledger_id, run_id, table, source_id, row_key, field, before, after,
action, rule, model, confidence, evidence`. Actions: `standardise` (a format change, certain), `repair` (a value change above the
threshold), `downgrade` (a label weakened because it cannot be trusted), `derive` (a value filled from other fields), `flag` (kept and
marked). Nothing changes without a row; `before` is the value as it stood, numbers are written with their round-trip form, and replaying
the changing rows over the raw text reproduces the standardised data (tested). The raw layer is checksummed before and after every run.

**S1 and S2 in one line each.** S1 types the columns and puts dates, numbers, ids and text in canonical form; it never infers one field
from another (account and currency, for instance, are left alone). S2 repairs what the data supports on its own (duplicates, units,
benchmark, period, precision, inverted windows, scale slips, signs, internal snapshots, bank account against billing currency) and flags the rest.

### Checkpoint 1 results, as ranges across five seeds

Five worlds (seeds 20260101, 11, 12, 13, 14), the default 14-day baseline, scored against the truth by
`deal_finance/evaluation/quality_report.py`; the same ranges, with the per-seed values, are in `quality_summary.json` (key `evaluation`).
One seed is not a result, so every figure here is a minimum to maximum.

| Class | realistic_rates | sample_rates (stress) |
|---|---|---|
| Scale slips (x1000): found | **75% to 94%** | **77% to 85%** |
| Scale slips: precision of the flags | 94% to 100% | 100% |
| Scale slips: corrected automatically | 25% to 39% | 18% to 30% |
| Sign errors: found / corrected automatically | 100% / 22% to 56% | 100% / 0% to 38% |
| Account vs currency: corrected | 83% to 100% | 87% to 95% |
| Dates, numbers, malformed ids, periods, unit and benchmark labels, inverted windows, duplicates: found and corrected | 100% | 100% (duplicates precision 97% to 100%) |
| False repairs (a changed cell no operator had damaged) | 0 in every seed | 0 in every seed |

The scale-slip range is wide because a value whose original sits in the tail of its group cannot be told from a legitimate large
value without a second piece of evidence, and how many such cells a seed draws is chance. The two thresholds that control it
(`single_evidence_max_spread`, `low_max_spread`) are frozen (see `docs/VERIFICATION_LOG.md`); a higher figure has to come from new
evidence (linked records), not from tuning them. Every proposed value on a flagged slip was right in the runs examined.

## Data quality, checkpoint 2: identifiers, deals, names

Code: `deal_finance/quality/ids.py`, `deals.py`, `names.py` (run after the field rules, in that order); scoring:
`deal_finance/evaluation/quality_eval_ids.py` and `quality_report.py`. Settings: `deal_finance/config/quality.yaml` (`ids`, `deals`, `names`).
The raw layer is never touched: a repaired id lives only in the standardised frame, the raw text is the ledger's `before`, and a run
raises if a raw frame changes.

**Ids.** Rows that describe one real record share a key made of the other fields (a voyage: deal, vessel, terminal, quantity; an invoice
line; a trade line; an ERP entry). If they carry different ids, the ids are rivals. The probability that the majority id is right comes from a
model of independent corruption, not a vote share: odds `A^(k_y - k_x)` with `A = (1 - 0.05) / (0.05 x 0.02)`, about 950, times 1.4 per row
of support (the same deal and column carries the id in other rows, capped at 8, only for ids within two edits), times the sequence factor
when that ablation is on, then capped by a 0.02 key-collision prior. So any strict majority is 0.98, and an exact tie is 0.49 and stays a tie.
A change is made at or above 0.90; between 0.50 and 0.90 it is queued with the candidate; below, it is queued without one. A well-formed id
further than two edits from its rival is queued, not repaired. An id that fails the column's format never wins; a blank reversal takes
the `-REV` suffix its partner lacks. Several equal lots with one id each are several records and are left alone. A blank id nobody can fill
is queued (`id_missing`). Every trade row also gets a `trade_line_key` (its id, or a hash of the record key marked as derived).

**Sequence feature (ablation).** The generator numbers ids in blocks per deal, so the distance from an id to the deal's other ids is a
feature. It is reported separately and the headline is WITHOUT it, because real numbering would not be so tidy.

**Deals.** A deal id is repaired only if the row agrees with the candidate deal's profile (counterparty or vendor, commodity, quantity,
vessel, terminal, a date window) on at least three fields with a margin of one, built from deals seen in at least three rows and with the
judged row's own contribution removed. A new deal numbered next to an existing one is not evidence and is left alone (tested in the unit and
daily-batch settings). An established deal id that does not fit the row is NEVER changed: it is flagged with the better deal as a proposal,
because that is exactly what a planted cost reallocation looks like. Bank movements and the other ERP rows need linked amounts and wait for
the linkage checkpoint.

**Names.** rapidfuzz `ratio` on normalised names (case, punctuation and legal suffixes removed): accept at 92 with a margin of 8 over the
runner-up, review from 75, otherwise "not in the master", which is kept as written, flagged and queued as a possible new party. A name is
never forced onto the nearest master name.

**Frozen before scoring.** All of the thresholds above were fixed in `quality.yaml` before any checkpoint 2 scoring run and pinned by a
test (`docs/VERIFICATION_LOG.md`). One key, `ids.repair_edit_distance_max` (2), was added after the first scoring run (log row 19): it is
a new rule, not a retuned number, and the pin test records it as such.

**Documented failure mode: two records, one key, unequal row counts.** When two real records share every field except the id (equal
lots of one deal, equal invoice lines) and one has more rows than the other, the majority id is the wrong record's, and the cleaner repairs
the smaller record's id, or fills a blank id from the other record. On the first seed this produced five wrong or false id repairs
(listed one by one in the evaluation output, `wrong_or_false_id_repairs`). The stated probability is high (0.98) because the model assumes
independent corruption, so these are not caught by the threshold. Nothing was tuned to remove them. The way out is evidence from another
table (linkage), not a different number.

**What cannot be recovered.** A corrupted bank transaction id or a single-row ERP document number has no other row that names the id, so it
is undetectable without the sequence feature. A collision between two clean records identical on every other column is unrecoverable: a
tie sent to review counts as correct and an automatic repair counts as an error.

**Limits.** The probabilities are calibrated against my generator's corruption rates (the checks are in the evaluation, not fitted to it).
The profile evidence (one commodity per deal, freight quantity equal to a lot quantity, one vessel per lot) is how my generator builds
deals; real data would offer less or different evidence. The master name list is the generator's vocabulary, 30 counterparties and 20
vendors with similar pairs on purpose; real master data is messier. Name results on engine data are weak evidence; the 60-name test with 5%
withheld is the headline for missing-from-master behaviour.

### Checkpoint 2 results

Five seeds (20260101, 11, 12, 13, 14), default 14-day baseline plus 21 history days, **scans off** (they do not affect ids, deals or
names), headline WITHOUT the sequence feature. Every figure is a minimum to maximum across seeds; per-seed values are in
`reports/finance/quality_summary_cp2.json`. Shares are of damaged ids.

Damaged ids, three ways (realistic_rates):

| Id column | Exact repair | Queued, correct candidate ranked first | Queued, tied (truth among the unranked candidates) | Queued, truth not offered | Not detected |
|---|---|---|---|---|---|
| voyage_id | 82% to 91% | 1% to 4% | 0% to 1% | 1% to 7% | 5% to 8% |
| trade_id | 23% to 40% | 0% to 1% | 3% to 7% | 9% to 26% | 39% to 51% |
| invoice_no | 22% to 38% | 0% to 6% | 7% to 11% | 13% to 29% | 27% to 52% |
| document_no (ERP) | 15% to 18% | 0% | 3% to 8% | 24% to 34% | 45% to 54% |
| bank_txn_id | 0% | 0% | 0% | 0% | 100% |
| all recoverable | 38% to 41% | 0% to 2% | 3% to 5% | 12% to 18% | 38% to 43% |

A repair that was wrong (not in the columns above): 0% to 4% of damaged ids by column, 0% to 1% overall. The stress profile
(sample_rates) gives exact repair 35% to 37% overall, with voyages 78% to 87% and ERP documents 11% to 20%.

- **Why queued-with-the-right-candidate is so small.** A tie has no ranking: its queue item names no proposal and lists the rivals, and the
  truth is among them for 3% to 5% of damaged ids. The "truth not offered" share (12% to 18%) is items queued with nothing to offer: a blank
  id with no donor (`id_missing`), or a tie whose rivals do not include the true id because the damaged row's own id was lost.
- **Sequence feature (ablation, realistic_rates).** At the frozen thresholds it repairs nothing more (a tie with the sequence factor reaches
  0.89, below the 0.90 auto-accept): exact repair is unchanged (38% to 41%), and the effect is to rank the right candidate first in the queue:
  3% to 5% of all damaged ids (0% to 2% without it), up to 5% to 11% for invoice numbers.
- **Deals (exact repair of damaged deal ids).** Trades 54% to 60%, terminal events 61% to 73%, invoices 39% to 45%; ERP and bank 0% to 2%
  (they wait for linkage). False deal repairs on undamaged cells: 0 to 1 per seed (realistic), 0 to 3 (stress).
- **Names.** 0 wrong acceptances in every seed and both profiles. Of the damaged names, 67% to 74% are repaired and 26% to 33% go to review:
  142 to 170 queue items over the 35 loaded days, **4.1 to 4.9 per drop day** (realistic), 3.9 to 4.4 (stress). The days include the 21
  history days, so this is the volume of a first load; a later daily batch brings only its own names.
- **Calibration.** Repairs stated at 0.95 to 0.98: 511 of 525 right (97.3%); stated 0.98 and above: 426 of 432 (98.6%); the stress profile
  98.0% and 99.4%. The model slightly overstates the lower band and the failure mode below is where the errors are.
- **Unrecoverable collisions** (two identical clean records): none occurred in these seeds, so that code path is exercised by tests only.

**Stated plainly.**
- **Bank transaction ids are 0% repaired by design.** One row per movement means no other row names the id, so a corrupted one cannot be
  detected without the sequence feature, and even with it nothing is auto-repaired.
- **The sequence feature added nothing at the frozen thresholds.** A tie with the sequence factor reaches 0.89, below the 0.90 auto-accept;
  exact repair is unchanged and the only effect is queue ranking. Reaching auto-repair would need a new threshold, logged and re-measured.
- **The unrecoverable-collision path is covered by tests only.** No such case (two clean records identical but for the id) occurred in
  any of the 15 seed runs, so the scoring rule (a repair is an error, a tie sent to review is correct) has no engine-data evidence.
- **A steady-state daily review volume is not yet measured.** The names figure above is over the 35 loaded days, a first load including
  the 21 history days; what a normal later day brings has not been measured.

**Documented failure mode: the group is not one record.** In the realistic headline, 20 of about 957 id repairs were wrong (about 2.1%)
across the five seeds: 5 on the first seed, 1 to 6 on the others. The stress profile had 27 of about 1,606. None was avoided by a
threshold, and none was tuned away: the thresholds are frozen. They fall into four patterns, all of which break the one assumption the
probability model makes, that the rows of a group are one record and only one of them is damaged:
1. A blank id in a group of two filled from the other row, which belongs to a different, numerically adjacent record (equal lots or
   equal invoice lines): `TR-100046` for `TR-100078`, `INV-200437` for `INV-200441`.
2. A majority id that belongs to a neighbouring record when two records share a key and have unequal row counts (and the minority row was
   undamaged): `TR-102741` changed to `TR-102737`, `JE-703905` to `JE-703904`. These are the false repairs on undamaged cells (0 to 2 per seed).
3. A donor that is itself damaged: `JE-7036706` repaired to `JE-703607` when the truth is `JE-703670` (two damaged rows in one group).
4. An id replaced by the deal id, repaired from a sibling line of the same deal: `DL-1029` to `TR-100674` (truth `TR-100672`), and a blank
   reversal given the wrong `-REV` partner.
The stated probability of these is 0.98 because the model cannot see the problem, so they are not rarer in the high band. Evidence from
another table (linkage) is the way to catch them; a different number would not.

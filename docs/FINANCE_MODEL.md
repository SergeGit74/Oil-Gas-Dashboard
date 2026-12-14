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
- **Linkage depends on the generator's regularity.** Payments in this generator equal the invoice total in the invoice's currency
  (exact amounts), arrive after tidy lags (a configured range, with a slow-payment share), have one counterparty per payment, and are
  split only as 60/40 (invoices) or 70/30 (receipts). There are NO short-pays and NO bank-fee or withholding deductions, and a payment
  never covers a different amount than the invoices it settles. Real payments are messier, so linkage accuracy measured here
  (checkpoint 3 onward) is an upper bound for what the same method would do on real data, not an estimate of it.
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
  142 to 170 queue items over the 35 loaded days, **4.1 to 4.9 per drop day** (realistic; the steady-state daily figure measured in
  checkpoint 3a is 6.5 and is explained below), 3.9 to 4.4 (stress). The days include the 21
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

## Run manifest, daily run and per-deal state (checkpoint 3a)

Code: `deal_finance/quality/manifest.py`, `state.py`, `window.py`; `run_quality(mode="daily", day=D, state_path=...)`; CLI
`python -m deal_finance.quality --daily YYYY-MM-DD --state <file>`. Settings: `daily:` in `deal_finance/config/quality.yaml`.

**Run manifest.** From Phase 3 on, every stage writes its wall-clock seconds and row counts to the run manifest
(`run_manifest.json`, also under `summary.manifest`): stage name, seconds, rows in, rows out, ledger rows added, review items added and
stage facts (drops loaded, whether profiles came from the state table). Stages so far: `s0_load`, `s1_standardise`, `s2_rules`,
`s3_names`, `s3_ids`, `s3_deals`, and in a daily run `keep_delta` and `update_state`. Every ledger row and review item belongs to exactly
one stage (tested). Later stages (linkage and on) must wrap themselves the same way.

**Daily run.** It loads only the drops dated within `[day - window, day]` (the checksum covers only those files too, so cost does not
grow with the history), runs the same stages over the window plus the day, and keeps only the DELTA (rows recorded on `day`): the ledger,
the review queue, the standardised frames and the raw frames it returns are delta only. Window rows are read-only context (the other rows
of a record, candidates, duplicates); they are never written out. A daily run cannot see rows recorded after its day, which a full run can.

**Window length.** Derived, not chosen: `quality/window.py` measures from the standardised data how many days one record spans across
recorded dates (an invoice from its first row to its "Paid" update, a voyage's events, a trade line's amendments, an accrual to its
reversal), takes the p99, multiplies by a safety factor of 1.5 and rounds up. On 10 worlds (5 seeds, both profiles) the longest p99 was
27.53 days (trade lines across amendments), the longest single span 34 days, giving **42 days**, stored in config with that derivation.
**The lags come from the synthetic generator's settings (payment lag, slow payment, partial payments, record lags): they say nothing
about real payment behaviour.** The test worlds are only 32 to 35 days long, so the derived window covers the whole of them; the
boundedness of the cost is shown with shorter windows.

**What a window costs, measured on the last day of one world** (same ledger as the full run, in rows): derived window 42 days: 77 of 77;
21 days: 75; 14 days: 74; 7 days: 73; 3 days: 71. What is lost with a short window is context: id repairs and ties whose other rows are
older than the window, a scale flag whose group is thinner, a deal repair. Rows loaded and seconds fall with the window (3 days: 641 rows,
2.4 s; 42 days: 3,796 rows, 8.9 s). On the three last days, which a full run sees with later rows too, the daily ledger agrees with the
full run on 168 of 169 rows; the one difference is a row that depended on a later day.

**Per-deal state table** (`deal_state.parquet`, in the registry). A deal's profile needs the deal's whole life, which a bounded window
does not hold, so the profile stage reads a compact table instead: one row per (deal, day, table, field, value) with a count. It is built
ONLY from standardised values and the ledger (rows whose deal id the ledger flagged as conflicting, unresolved or deferred feed
nothing), never from the truth or the generator. Updating a day first removes that day's rows, so running a day twice gives the same
table, and rebuilding from the full history equals the daily-updated table (both tested, on a hand-built case and on a built world). In a
daily run the history of a profile comes from the table (days before `day`) and only the day's own rows are read from the data.

**Steady-state review volume (measured for the first time).** Real daily runs over the 14 baseline and batch days of 5 seeds
(realistic_rates, scans off, 70 runs), state table updated day by day: **names review 6.5 items a day on average (1 to 15)**; all review
items 19 a day (4 to 38): names 6.5, id_missing 3.6, deal 3.4, blank_time 1.7, id_tie 1.4, scale 0.8, negative_hours 0.6, sign 0.4, id 0.3,
account_currency 0.2. A day carries 113 to 477 rows. This supersedes the earlier 4.1 to 4.9 names items per drop day, which averaged over all 35 loaded
days of a first load. **Why they differ (checked on two seeds):** the 21 history days carry about 121 to 123 rows a day and the 14
baseline and batch days about 253 to 260, because the generator's warm-up is thinner. Names items per 100 rows are the same in both
(2.4 to 2.6 on history, 2.4 to 2.9 on baseline and batch), so the volume follows the row count. A first load averages 4.2 to 4.9 a day;
the baseline and batch days alone average 5.9 and 7.5 on those two seeds (6.5 over the five-seed daily runs). No row is counted twice:
the 14 daily runs produced 105 and 83 name items, exactly the full run's items for the same days (105 and 83), with no duplicate
items in any daily queue. Quote the steady-state figure as items per 100 rows (about 2.4 to 2.9) or per day at 250 rows a day.

**Distinct unresolved name strings (70 daily runs, 5 seeds).** The queue holds one item per row, but many items can carry the same
string. Per day: 6.5 name items (1 to 15) and **6.0 distinct strings (1 to 14)**; distinct (string, proposed master name) pairs also 6.0.
So only about 8% of a day's name items repeat a string already seen that day. Repetition ACROSS days (the same unknown name returning on
later days) was not measured. **The review queue should group identical strings** (one decision for a string, applied to every row
that carries it), which Phase 7's UI has to do; the queue as built lists rows, not strings. It is a figure for this generator's rates, not for real data. Seconds per day (5.6 to 16.5) are NOT a
bounded-cost figure: the 42-day window covers these whole 35-day worlds.

**Limits.** The window holds only what is recent: a link or a duplicate whose counterpart is older than the window is not seen (the
linkage stage will report it as "outside window", not guess). Id support counts rows only inside the window. The state table keeps
profiles, not groups, so the id stage has no equivalent for old records. The equivalence figures above are on one world.

## Link truth (checkpoint 3b)

What the generator knows about which rows belong together, written for scoring a linker. **Evaluation code only** reads it
(`deal_finance/evaluation/truth_reader.read_links`, expanded to row pairs by `evaluation/link_truth.link_pairs`); the quality and linkage
code must not import either.

**Format.** `_truth/<day>/links.parquet`: one row per MEMBER of a linked record: `link_id, link_type, uid, table, role, share, deal_id`.
A link between two rows is a pair of members of one group whose roles are paired as declared in `link_truth.ROLE_PAIRS`. `deal_id` is the
deal that CREATED the row (a planted wrong-deal invoice line therefore carries the true deal, not the wrong one in its own column).

| Type | Group | Roles |
|---|---|---|
| L1 | a trade lot and its voyage | trade_buy, trade_sell (every version), voyage_event |
| L2 | a lot's freight trade line and its freight and demurrage invoice lines | freight_trade, invoice_line, invoice_update |
| L3 | one invoice line | invoice_line, invoice_update ("Paid"), erp_accrual, erp_reversal, erp_invoice |
| L4 | one bank payment (a part, if split) and the invoice lines it pays, with the share | payment, invoice_line |
| L5 | a foreign-currency payment and its FX revaluation entry | payment, erp_fx |
| L6 | a deal settlement bank row and the lot's trade rows (and revenue ERP rows, for a sale) | settlement, trade_buy, trade_sell, erp_revenue |

Not linked: claim provisions and reallocation entries.

**Additive, proved.** The links are captured from rows the generator already builds (no new random draw, no change to a row). The engine
takes `write_links` (default on); `test_link_truth_changes_no_existing_byte` builds the same world with it off and on and checks that
every other file (drop CSVs and scans, mess truth, anomalies, facts, locations, clean rows, baseline counts, global files) is
byte-identical, and that the only difference is the new `links.parquet` files.

**Groups are complete only once their last member day is built.** A member row is stored on the day its row is recorded, and a group's rows
land on different days (an invoice, then its payment weeks later). A world built to day D holds the members recorded by D, so a group can
be partial until its last member day exists. A linker must be scored as-of: only against pairs whose rows are both recorded by the day
being scored. Mess-operator copies carry the uid of their original plus a `#dup` suffix and inherit its links.

**What the links say about the generator** (checked in `test_the_generator_regularity_linkage_will_depend_on_is_stated_and_true`): a USD
payment equals the invoices it settles to the cent; an invoice line is paid whole (share 1.0) or in two parts (0.6 and 0.4), and the
shares of a paid line add to 1; a voyage's events and the lot's trade lines carry the same quantity. There are no short-pays and no fee
deductions, so linkage accuracy measured against this truth is an upper bound for real data.

## Linkage design (checkpoint 3c, fixed before the engine is built)

Decided from an arithmetic pass over UNLABELLED standardised data (one world; the link truth was not read). Nothing below is a result of
scoring, and **no projected queue volume is quoted: only volumes measured in a run are** (checkpoint 3e).

**Evidence.** No column other than `invoice_no` repeats an invoice number: the bank `reference` has two generic values ("INV settlement",
"Deal settlement"), the ERP `description` has 12 fixed texts, and the invoice table has no currency column. So a link rests on amount, party
name, currency, date lag and deal id. There are no FX rates in the data.

**Link records, not rows.** A trade's amendments, an invoice line and its "Paid" update, a voyage's events are ONE candidate; the margin is
taken between distinct records. (Linking rows gave about six "matches" per settlement and made the runner-up margin meaningless.)

**Rule-gated bands; probabilities are diagnostics.** An auto-link needs the amount, the party name and the date lag to agree and a margin of
0.20 over the best other record. The deal id is evidence, never required; a conflicting ESTABLISHED deal id is flagged and never changed.
The stated probability (Fellegi-Sunter, fitted by EM, with fixed fallback priors as a second estimate) is reported per link and per band
(0.95 and 0.50 edges) but never promotes a link, and **no claim is made that it is calibrated** unless the scoring step measures
precision per band and supports it. EM is used only if its implied number of true links is at most 1.5 times the left rows; otherwise the
fallback priors are used and the run says which. Measured: payments 1.03 (EM used); invoice lines 1.59, settlements 3.9 and trade lines
3.5 (fallback used): the features are correlated (same vendor, same deal, same dates), which breaks EM's independence assumption.

**What a link can supply (diagnostic probabilities, EM / fixed fallback priors; the one in use is the fallback wherever EM fails its sanity
check).** A bank payment's deal id on amount, name and date agreeing with the deal id missing: 0.994 / 0.976 (EM used, 1.03 sanity ratio).
An ERP invoice posting's deal id through an EXACT USD invoice line: 0.991 / 0.991; through a FOREIGN line whose FX agrees: 0.992 / 0.79
against the generator's own FX table and 0.91 / 0.46 against an independent one, and here the fallback is the one in use (EM fails the
check), so the foreign case stays below the 0.95 edge: those links are made by the rules, reported with a low diagnostic probability,
and measured in 3e. **L1 (trade line to voyage) can confirm a deal id but cannot supply one:** quantity alone does not discriminate (many
lines share a quantity, 0.3% of random pairs agree), and quantity and date agreeing with the deal id missing gives 0.92 / 0.50, below the
edge under either estimate; the deal id carries that link.

**Payments are assigned, not just paired.** Only half of the payments (121 of 240) equal ONE ERP invoice posting. Candidates are restricted
to OPEN postings (same party and currency, not yet linked, inside the lag band, amount at most the payment); a subset sum is found by
meet-in-the-middle with a cap of 20 candidates (a longer list is truncated to the 20 nearest in time and counted as a cap hit, per stage);
a part of a split is completed by a second payment. On the unlabelled recount: one posting 121; a sum of several postings 13; one part of a
split pair 64; unexplained 42 of 240 (down from 58 with a size-3 search); 5 ambiguous (two subsets hit the same amount); cap hits 11
payments in the single stage and 5 attempts in the split stage (longest list 30). The 42 are a count, not a diagnosis: what they are is
established against the truth in 3e with evaluation code.

**FX, and why the reference flatters linkage.** Foreign amounts are compared with the market layer's FX table (as-of lookup, the invoice
date). **The generator builds its FX with the same function, seed and dates as that table**, so a linker handed the table of the same
seed sees the generator's own path: verified cell by cell, the two differ on exactly ONE day (EUR on 2026-09-15, where the TERM-0001
scenario plants a payment-day rate). AED is a constant peg in both. A linker given the generator's table therefore has almost no FX error,
which **flatters linkage**: the foreign-amount feature is nearly as sharp as an exact USD match (agreement by chance 0.05% against 0.03%).
Against an independent EUR walk from another seed the same feature is 15 times weaker (0.7%): EUR is off by 27.5% on median with a
spread of 1.2%, so the derived tolerance is 3.6% after correcting the bias. The tolerance is derived per run from unambiguous pairs
(vendor, deal and lag band agree, one candidate each way): bias = median, spread = 1.4826 x MAD, tolerance = max(0.001, 3 x spread). The
first rule tried, the p99 of the error, was rejected: it measured damaged amounts and mis-pairs (29% for AED, 635% for EUR). Both runs'
bias and spread are reported. A constant bias is correctable; a bias that drifts across a longer world is not, and is not tested here.

**Date lag.** The band is learned from pairs that agree on amount and name. With a correct FX the L3 band is 12 days wide (-1..11); with a
loose one it was 32 days. In a 35-day world the date feature is weak either way; the 3e long-world test (about 120 days, fewer rows a day)
also reports linkage at the longer horizon.

**Limits.** One world and one profile; the 35-day length; the invoice table has no currency, so foreign payments are linked through the
ERP posting; scan-only rows are not in this data. Payments here are exact and tidy with no short-pays or fee deductions (see "Linkage
depends on the generator's regularity" above), so linkage measured against this generator is an upper bound for real data.

## Linkage engine (checkpoint 3c, built)

Code: `deal_finance/linkage/` (`engine.py`, `fs.py`, `fx.py`, `assign.py`, `records.py`); run it by adding `"links"` to `run_quality(stages=...)`
(opt-in: it needs an FX reference table; `fx_table` is the market layer's table, and when none is given one is built from the configured
default seed, which is independent of a generated world unless the seeds coincide). The linkage code imports neither the generator nor the
truth (a test checks it). Outputs: `dq_links.parquet` and `dq_unlinked.parquet`; a ledger row for every link (action `link` for AUTO,
`flag` for REVIEW; neither changes a value) and a review item for every REVIEW link and every unexplained payment or settlement; a stage
`s4_linkage` in the run manifest with its seconds and row counts.

**Built:** L3 invoice line to ERP invoice posting, L4 bank payment to ERP postings (assignment), L6 deal settlement to trade line, L1 trade
line to voyage. **Not built:** L2 (freight trade line to freight and demurrage invoice lines) and L5 (payment to its FX revaluation entry):
no arithmetic was done for them, so they were not built on a guess. No SQL view was needed: candidates are generated in pandas
(chunked, so memory does not grow with the square of the window); the plan's SQL views for candidate generation were therefore not added.

**Rule-gated bands; probabilities are diagnostics; no calibration is claimed.** AUTO needs the amount (quantity for L1), the party name (not
L1) and the date lag to agree; a margin of 0.20 over the best OTHER record; no better-scoring record claiming the same right-hand record
(one-to-one for L3); no deal conflict; and, for a payment, a unique assignment. Everything else that passes the gate is REVIEW. A blank deal
id is missing, never a disagreement; a conflicting deal id sends the link to review. The engine reads deal ids and writes none, so a deal id
derived from a link cannot feed back into linking in the same pass (tested). The probabilities (Fellegi-Sunter by EM, and fixed fallback
priors) are reported per link next to the band edges 0.95 and 0.50, and **no claim is made that they are calibrated unless the scoring
step (3e) measures precision per band and supports it.** EM is used for a link type only if it implies at most 1.5 times as many links as
left records; otherwise the fallback priors are used. Every run reports, per type, which was used and why (`summary.linkage[type].estimator`
and `estimator_why`). Measured on the exploration world: payments use EM (ratio 1.04); invoice lines (1.8), settlements (4.0) and trade lines
(3.2) use the fallback priors.

**Payments are assigned.** Open postings only (same party and currency, not yet linked, lag inside the learned band, amount at most the
payment); meet-in-the-middle with a cap of 20 candidates, two solutions counted (two means ambiguous: REVIEW, nothing consumed); a part of
a split is completed by a second payment whose sum matches the set (candidates are taken relative to the EARLIER payment). **Every cap hit is
counted** (`assignment.cap_hits_single`, `cap_hits_split`, `max_candidates`). A payment nothing explains is unlinked and queued.

**L6 split receipts reuse the same assignment.** A settlement the exact pass could not link is tried, over OPEN trade lines (not already
linked), as the sum of several lines, and in pairs: two unlinked settlements of one party and direction whose SUM equals a set of open lines
(candidates taken relative to the EARLIER of the two, same cap of 20 and two solutions counted). A unique split with a unique partner is AUTO,
as for payments; an ambiguous one is REVIEW and consumes nothing. Candidate logic only: no frozen number changed. Counts on the exploration
world (not correctness): unlinked settlements fell from 97 to 59, 38 settlements (19 split pairs) were linked, no cap hit.

**Records, not rows.** A trade's amendments, an invoice line and its "Paid" update, a voyage's events are one candidate. A duplicate (exact or
near) of a row inherits the links of its original's record (`inherited` links, on the duplicate's own row; tested on a real run); a
duplicate is never linked as an original.

**Daily mode.** Links are carried on the later-recorded of their two rows (the day the link becomes knowable), so a daily run returns the
links of its day. A record on the delta day whose counterpart could lie before the loaded window (its learned lag band reaches before the
window start) and that is unlinked is reported `outside_window_possible`; when one side is empty, every record on the other side is
reported unlinked, never dropped. Measured on one world, last day, window 14 days: the daily run found 80 of the full run's 93 links for that
day and added 2 the full run does not have; the missing ones had context older than the window.

**Scoring (3e).** The HEADLINE is the run against an INDEPENDENT FX reference; the run against the generator's own FX table (the same seed)
is reported as the labelled UPPER BOUND. Pairs are scored as-of (both rows recorded by the day scored).

## Id veto, duplicate invoices and deal ids from links (checkpoint 3d, built)

Code: `deal_finance/linkage/veto.py`, `deal_ids.py`; the hook in `quality/ids.py`; `run_quality(veto="positive" | "strict" | None, stages=(..., "links",
"link_deals"))`. The policy was FROZEN before the veto was built (`quality.yaml` `linkage.veto` and `linkage.deal_ids_from_links`, pinned by a test, log rows
26 to 28). Everything below is counts of decisions made, NOT correctness: nothing has been scored against the truth (3e).

**The veto's evidence is a multiplicity test that uses no id.** The engine keys records by the id being judged, so record-level links would always
say "same record" after a merge. Instead, for a group of rows sharing a key, count the counterpart records that gate to the key by amount (or
quantity), party and date band, and compare with the potential records (distinct ids, plus one for a blank-id row): VETO if counterparts are at
least as many (and there are two or more potential records), CONFIRM if exactly one, otherwise no evidence. A VETO keeps every id and queues the
group; the headline fires ONLY on positive evidence (no evidence keeps the checkpoint 2 behaviour); `strict` (a repair without CONFIRM goes to review) and
`None` (checkpoint 2) are labelled ablations.

**Variants A and B side by side, and why B.** Unlabelled step 0, one world, the 192 id repairs checkpoint 2 makes:
A (count every counterpart that gates): CONFIRM 43%, VETO 32%, no evidence 25%.  B (count only counterparts whose deal id does not conflict; a blank
deal id is "missing", never "disagree"; an established conflicting id is not evidence): CONFIRM 64%, VETO 9%, no evidence 28%. A is distorted by lot
sizes that repeat across deals (41% of voyage repairs vetoed, one group counted 25 counterparts); B cuts that to 8%. B is the frozen definition.
The real build reproduces step 0 exactly: invoices CONFIRM 13 / no evidence 4; ERP documents 22 no evidence; trades CONFIRM 12 / VETO 8 / no evidence
15; voyages CONFIRM 97 / VETO 9 / no evidence 12.

**Reach.** The veto reaches invoices, Physical Purchase and Sale trade lines and voyages (156 of the 192 repairs here). It does NOT reach ERP
document ids or Freight and Paper Hedge trade rows (no counterpart type here: 36 of 192): they keep the checkpoint 2 behaviour. **3e reports wrong
repairs INSIDE and OUTSIDE the veto's reach.** What it prevented and what it wrongly blocked are unknown until then.

**Duplicate invoices (log row 26).** Checkpoint 2 merged an identical-key duplicate invoice onto the original's number when the original had more rows
(its "Paid" update), even when the duplicate was dated later. Fixed: the invoice date is part of the invoice group key (a duplicate dated days
later is its own group); and any repair that merges two WELL-FORMED, different ids writes an `ids.possible_duplicate` flag (ledger flag and review
item `id_possible_duplicate`, and the file `dq_possible_duplicates.parquet` / `ids.possible_duplicates(ledger)`) naming BOTH numbers and whether they
were kept as two. The number as delivered stays in the raw layer and in the ledger's `before`. **The flag is noisy:** on the exploration world 52 of its
54 flags are on voyage ids (a damaged voyage id that stays well-formed looks exactly like two real numbers), 1 on a trade, 1 on an ERP document, none on
invoices; The Phase 5 VIEW (`ids.possible_duplicates(ledger)`, `dq_possible_duplicates.parquet`) is therefore RESTRICTED to invoices and trades; the ledger flag and the review items stay on every table; Phase 5 should still combine the flag with other evidence. The generated duplicate (DUP-0001) is not merged: its rate
is varied, so its amount differs and it falls in another group.

**Missing dates in the 3c engine (log row 27).** A missing time became the integer minimum. Fixed (floats with NaN, a finite filter in the band
learning). Measured on one world with an identical explicit FX table: the lag bands and the L3, L4, L6 and L1 counts are IDENTICAL before and after
(this world has no undated invoice or ERP row, and 3 undated voyage groups). A run without an explicit FX table uses a default table whose seed comes
from `finance.yaml` or `FINANCE_SEED`; a first comparison that used it was confounded (two checkouts resolved different seeds). The run summary now
records `fx_reference` (explicit or default, and the seed).

**Deal ids from links.** Only a BLANK or NOT-ESTABLISHED deal id is derived, from the AUTO link of the record: a payment from its postings (unanimous and
established), a settlement from its trade line, an ERP posting from its invoice line. ONE HOP, ORIGINAL IDS ONLY (a derived id is never a source), applied
after all linking (the engine writes nothing, tested), a REVIEW link only proposes, an established conflicting id is flagged and never changed, an ERP FX
revaluation row (no party) is never derived and the unresolved ones are listed (`dq_fx_unresolved.parquet`, the reconciling item "FX rows whose deal id
could not be resolved"). Counts on the exploration world (decisions, not correctness): 28 derived (14 ERP postings, 5 payments, 9 settlements), 40
established-id conflicts flagged and left unchanged (22 postings, 10 settlements, 8 payments), 18 review proposals, 2 payments unresolved because their
postings had no established original id, 2 of 76 FX rows unresolved.

## Linkage, veto and deal ids scored against the truth (checkpoint 3e, results)

READ THIS FIRST. Every figure is measured on the SYNTHETIC generator's exact amounts, tidy payment lags and no short-pays or fee deductions. Linkage depends on that
regularity, so these are an UPPER BOUND for real data, not an estimate of it. Scoring is as-of (a pair counts only if both rows were recorded by the day scored) and
is done in evaluation code only; nothing here changed a frozen number. Definitions and the veto pattern rules were fixed before the first scoring run (log row 29).
Precision = true pairs among the pairs the engine made. Recall = true pairs found among the true pairs whose two records both exist in the data ("findable").
AUTO+REVIEW = AUTO links plus REVIEW links. Counts are shown behind every rate (true/n).

Coverage of this run: realistic_rates and sample_rates, clean seeds 11, 12, 13, 14 (ranges are min to max over the four; the pooled count is in brackets),
seed 20260101 is the EXPLORATION world (the design was looked at on it) and is shown separately, not in the range. Both exploration worlds (seed 20260101) ran; the scans-on world and the 120-day long world each ran once (seed 11, realistic_rates; see the end of this section). Each world is
scored at two as-of days: the baseline end (2026-09-22) and the last built day (2026-09-29, seven batch days later). Headline = INDEPENDENT FX reference.

PROBABILITIES ARE DIAGNOSTICS, NOT CALIBRATED. A UI must show the BAND (auto / review / unlinked) and never a probability. Observed precision per probability band
(last built day, pooled, realistic_rates): L4 band 0.5 to 0.95 is 153/380 = 0.40; L1 band below 0.5 is 70/193 = 0.36 (EM) and 27/47 = 0.57 (fallback); L3 band at
least 0.95 is 1979/2108 = 0.94. No "calibrated" claim is made or supported.

### Linkage: headline ranges, last built day (baseline-end ranges are in PHASE2B_CP3E_RESULTS.txt and reports/finance)
Each cell: range over seeds 11 to 14 (pooled true/n). The exploration seed 20260101 (realistic_rates only) is in the last column.

**realistic_rates**

| link | AUTO precision | AUTO+REVIEW precision | AUTO recall | AUTO+REVIEW recall | seed 20260101 AUTO prec / AUTO recall / AUTO+REVIEW recall |
|---|---|---|---|---|---|
| L3 | 0.983 to 0.988 (1986/2015) | 0.899 to 0.918 (2155/2381) | 0.761 to 0.820 (1986/2486) | 0.841 to 0.892 (2155/2486) | 0.9917 (477/481) / 0.782 (477/610) / 0.8639 (527/610) |
| L4 | 0.997 to 1.000 (1317/1318) | 0.825 to 0.917 (1545/1785) | 0.631 to 0.690 (1317/1990) | 0.748 to 0.799 (1545/1990) | 1.0 (321/321) / 0.6888 (321/466) / 0.7833 (365/466) |
| L6 | 1.000 (1500/1500) | 0.984 to 0.987 (1633/1657) | 0.744 to 0.772 (1500/1974) | 0.813 to 0.853 (1633/1974) | 1.0 (369/369) / 0.7235 (369/510) / 0.7843 (400/510) |
| L1 | 0.995 to 1.000 (2124/2130) | 0.916 to 0.952 (2312/2491) | 0.788 to 0.818 (2124/2634) | 0.846 to 0.895 (2312/2634) | 0.9982 (562/563) / 0.8477 (562/663) / 0.9005 (597/663) |

**sample_rates**

| link | AUTO precision | AUTO+REVIEW precision | AUTO recall | AUTO+REVIEW recall | seed 20260101 AUTO prec / AUTO recall / AUTO+REVIEW recall |
|---|---|---|---|---|---|
| L3 | 0.974 to 0.985 (1898/1937) | 0.931 to 0.961 (2104/2235) | 0.766 to 0.793 (1898/2430) | 0.850 to 0.883 (2104/2430) | 0.9797 (435/444) / 0.7449 (435/584) / 0.8425 (492/584) |
| L4 | 1.000 (875/875) | 1.000 (965/965) | 0.656 to 0.751 (875/1230) | 0.731 to 0.839 (965/1230) | 1.0 (196/196) / 0.6469 (196/303) / 0.7162 (217/303) |
| L6 | 0.997 to 1.000 (1400/1401) | 0.982 to 0.987 (1506/1529) | 0.648 to 0.709 (1400/2056) | 0.703 to 0.767 (1506/2056) | 1.0 (352/352) / 0.697 (352/505) / 0.7505 (379/505) |
| L1 | 0.989 to 0.996 (2055/2068) | 0.906 to 0.934 (2281/2485) | 0.684 to 0.771 (2055/2785) | 0.798 to 0.840 (2281/2785) | 0.9961 (508/510) / 0.7299 (508/696) / 0.8103 (564/696) |

Composed L4 truth (payment to invoice line through line to ERP posting): 1992 of 2005 true payment-to-line pairs reach an ERP posting (0.9935) on realistic_rates and
1243 of 1250 (0.9944) on sample_rates (last built day, seeds 11 to 14), so the composition leaves out 13 and 7 pairs; recall is over the composed pairs.

Upper bound (the generator's own FX table) against the headline (independent FX), AUTO, last built day: only L3 differs. L3 recall 0.761 to 0.820 (headline) against
0.814 to 0.847 (same-seed FX) on realistic_rates, and 0.766 to 0.793 against 0.793 to 0.817 on sample_rates; L3 precision moves by under 0.01; L4, L6 and L1 are identical.

### What the unlinked records are (last built day, seeds 11 to 14 pooled)
L4 payments unexplained: 277 realistic_rates (split part not recognised 186, other 49, amount differs 26, no true counterpart yet 12, counterpart off the lag band 4)
and 228 sample_rates (119, 37, 59, 4, 9). L6 settlements unexplained: 245 realistic_rates (amount differs 103, other 101, counterpart not in the candidate frame 32,
off the lag band 9) and 484 sample_rates (207, 81, 187, 9). L4 split parts: the engine found 668 split parts, 554 with the true share, of 726 true split parts
(realistic_rates); 342, 310 and 416 on sample_rates. "other" is large and not explained: it is a gap in the diagnosis, not a finding.

### Cap 20 against a cap of 40 (a what-if; the frozen cap stays 20)
L6 never hits the cap and is identical. L4 cap hits fall from 35, 113, 184, 115 to 0, 6, 25, 4 (realistic_rates) but AUTO recall does not improve: it goes from
0.685, 0.690, 0.645, 0.631 to 0.689, 0.657, 0.605, 0.625; AUTO precision stays 0.997 to 1.000. On sample_rates recall is the same or up to 0.017 higher. The cap is
not what limits L4 recall here, and a higher cap loses recall on some seeds. No change is made.

### The id veto (pooled over seeds 11 to 14; inside the veto's reach / outside it)
Realistic_rates, headline (positive evidence): inside the reach 700 right repairs applied, 6 wrong repairs applied and not seen, 3 wrong repairs PREVENTED and 88 right
repairs WRONGLY VETOED. Outside the reach (ERP documents, Freight and Hedge rows): 199 right and 9 wrong repairs applied. Sample_rates: inside 1106 right applied, 14
wrong not seen, 6 wrong prevented and 211 right repairs wrongly vetoed; outside 313 right and 5 wrong.
THE VETO COSTS MORE THAN IT SAVES ON THIS DATA: it prevented 3 (and 6) wrong repairs and blocked 88 (and 211) right ones. With the veto off (checkpoint 2) there are 9 (and 20)
wrong repairs inside the reach and none blocked. DECISION (log row 31): the hypothesis "a multiplicity veto prevents wrong id repairs" was tested on the clean seeds and
REJECTED. The pipeline default is now OFF (checkpoint 2 behaviour, `linkage.veto.default: "off"`); "positive" and "strict" stay as labelled ablations; the veto and
deal-id code is not redesigned. The second profile in these figures is sample_rates, which is the STRESS profile (a wrong earlier note said the stress profile was not run; log row 32). Wrong repairs by pattern (realistic_rates, inside + outside): P1 blank filled from another record 2, P2 overwrote a correct id 2, P3 donor
damaged 11, P4 id replaced by a deal id 2, other 1; sample_rates: P1 13, P2 3, P3 8, P4 0, other 1. Strict mode sends the same repairs to review and prevents the
same 3 and 6.

### Deal ids from links (pooled seeds 11 to 14)
Derived ids right: 126/132 = 0.95 (realistic_rates), 361/370 = 0.98 (sample_rates). Review proposals right: 89/99 = 0.90 and 93/100 = 0.93. Established-id conflicts flagged and
left unchanged: 425 and 229 (realistic_rates, sample_rates). Classified by the truth, none unclassified now (the earlier "unknown" share was a scoring bug: it looked only at
AUTO links, but a conflict can also come from a REVIEW link): own id right and the linked source's own id damaged 131 and 104; own id right and the LINK wrong 183 and 16; own id
damaged and the link right 103 and 105; both differ from the truth 8 and 4. Planted wrong-deal invoices are almost absent: 2 of the 425 and 1 of the 229 conflicts have a planted
wrong-deal invoice as the link source. The conflicts are mostly damaged ids and, on realistic_rates, wrong links from the REVIEW band. The derivation policy is unchanged.

### Duplicates and names
Duplicates of linked records with an inherited link: 146/160 = 0.91 (realistic_rates), 123/138 = 0.89 (sample_rates). Inherited record pairs that are true: L3 58/65 and 55/62,
L6 65/65 and 46/46, L1 79/83 and 63/68; no L4 link is inherited. Cross-day name repetition: the share of unresolved name items whose string comes back on another day is
0.75 to 0.80 (realistic_rates) and 0.71 to 0.79 (sample_rates) per seed (797 and 758 items, 345 and 356 distinct strings).

### Scan-only rows (scans-on world, seed 11, realistic_rates, one world only)
451 rows exist only as a scan (260 invoice rows, 191 bank-statement rows); every one has link members in the truth. 1104 of 9594 true link pairs (11.5%) involve a
scan-only row, so extracting the scans can raise reconciliation by at most that share of the true pairs. By type (pairs involving a scan / all pairs): L3 442/1582, L4
199/464 (43%), L6 246/1027, L2 182/680, L5 35/117, L1 0/5724 (trade-to-voyage links never touch a scan). For 981 of the 1104 pairs the counterpart is in the structured
files; the other 123 have a scan on both sides. These are truth-file pairs (row level, all six link types including L2 and L5, which the engine does not build),
not the engine's record pairs, so they are not comparable with the precision and recall figures above. One seed and one profile: not a range. No scan was linked or read here.

### Long world (seed 11, realistic_rates, 127 days, 40 rows a day = 4585 rows; one world, not a range)
Memory was not a problem at this size (built in 14 s, whole job 231 s); rows per day were NOT reduced from the 40 I chose, and 40 a day is far fewer than the five-seed worlds.
Per-day cost of a daily run (12 probe days): the rows loaded and the seconds rise while the 42-day window fills (day 10: 139 rows, 0.9 s; day 42: 1343 rows, 3.9 s) and are FLAT
once it is full (1589 to 1769 rows loaded, 43 drops; 5.2 to 7.0 s in total, linkage 1.4 to 2.8 s, from day 52 to day 126). Cost does not grow with the length of the world.
Linkage at the longer horizon (last built day, AUTO precision / AUTO recall / AUTO+REVIEW recall, counts in brackets): L3 0.996 (265/266) / 0.815 (265/325) / 0.889;
L4 1.000 (287/287) / 0.738 (287/389) / 0.874; L6 1.000 (171/171) / 0.713 (171/240) / 0.804; L1 1.000 (207/207) / 0.831 (207/249) / 0.892. Recall is in the same range as at 35 days,
so a longer history did not by itself raise it.
DAILY VERSUS FULL EQUIVALENCE: NOT PROVEN, and daily mode must not be described as equal to a full run on long worlds. The first test (a daily run against the full run, last 10 days)
failed. A time-boxed diagnosis (veto off; key = ledger rows and own links of a day; counts are same / only first / only second) compared four things: FULL (one run over all the data),
REF (a daily run whose window is the whole history and which has NO state table: the same code on data cut at the day), WFULL (whole-history window WITH the per-deal state table) and
W42 (the operational mode: 42-day window and state table).
 - Long world, last 10 days: REF against WFULL is EXACT (ledger 261/0/0, links 122/0/0), so the state table is not the cause there. REF against W42 differs a little (ledger 257/4/5, links
   120/2/4): that is the WINDOW ("outside window"; the history beyond 42 days is not seen). FULL against REF differs more (ledger 231/9/30, links 94/8/28): the full run sees data that arrives
   LATER, and a daily run on day d cannot, so a daily result is provisional and a later full run can revise it. That is by design, not a defect.
 - Short world (seed 11, all 42 days; here W42 and WFULL coincide because the window covers the whole history): REF against the state-table run is NOT exact: ledger 5825/28/51, links
   3021/6/4, differing on 24 of 42 days by 0 to 5 ledger rows of about 100 to 260 (0 to 2 links). FULL against REF: ledger 4304/415/1549, links 1657/179/1370 (look-ahead).
 - Hypothesis tested and NOT confirmed: the state table leaves out rows whose deal id was flagged. With the flagged set emptied, 1 of the 7 days checked became exact and 6 still differ at
   the same size. The cause of the state-table difference on the short world is UNFOUND; nothing was changed in daily mode.

### Not run, or not verified
- Daily-versus-full equivalence is not proven; the state-table difference on the short world is unexplained (see above).
- The 3e linkage ranges were measured with the veto "positive"; the pipeline default is now off. On one world (seed 11, realistic_rates, last built day) L3, L4 and L6 are identical with the veto off
  and L1 differs: AUTO recall 0.818 (467/571) with the veto on, 0.870 (480/552) off (precision 1.0 in both); derived deal ids 27/29 in both. The other worlds were not re-run with the veto off.
- Time and memory per world were 10 to 19 minutes each; one background job was reaped for low memory after its last world had finished.
- Nothing here is on real data; the held-out days and the second-seed headline close the whole data-quality phase (checkpoint 4).

## Phase 3: reconciliation, deal view, bridge, as-of and recon_to_gl (built; read the gate result first)

Code: `deal_finance/pnl/` (`canonical.py` with the as-of SQL in `pnl/sql/*.sql` run by DuckDB over pandas frames, `deal_view.py`, `bridge.py`, `recon.py`, `allocation.py`,
`asof.py`, `recon_gl.py`), `deal_finance/linkage/l2.py` (L2a), scoring in `deal_finance/evaluation/` (`l2_eval.py`, `phase3_report.py`, `phase3_summary.py`, the only code that reads the
truth). Settings: `config/pnl.yaml` and `config/allocation_bases/v1.yaml`, `v2.yaml`, frozen by `tests/finance/test_fin_pnl_config.py` (log rows 33 to 40). Conventions:
`docs/DOMAIN_ASSUMPTIONS.md` (every item "to validate with a practitioner"). All figures are measured on SYNTHETIC worlds made by my generator.

### THE GATE: the TERM-0001 walk recovered from the CLEANED data. It closes on few worlds.
*Reading note (Phase 3E): the gate is ONE planted scenario on ONE deal, an illustration of what a walk needs. The headline measure of the data is the deal-level error over all deals (Phase 3D and 3E below).*
The walk (entry netback 14.0 USD/t to final 6.0: pricing period -3.0, FX -0.8, freight provisional to actual -1.5, late demurrage -2.2, cost reallocation -0.5) is computed from the cleaned
tables only (never the truth), with tolerances fixed before the first computation (0.15 USD/t per component, 0.25 USD/t on the residual; log row 33). Result with the final code, per world
and as-of day (seeds 11 to 14 are the clean range, 20260101 the exploration world, both profiles):

| profile | as-of baseline end | as-of last built day |
|---|---|---|
| realistic_rates | passes on 2 of 5 worlds (seeds 11, 14); fails on 12, 13, 20260101 | passes on 1 of 5 (seed 11); fails on 12, 13, 14, 20260101 |
| sample_rates (the stress profile) | passes on 0 of 5 | passes on 1 of 5 (seed 12); fails on 11, 13, 14, 20260101 |

On the passing world (seed 11, realistic_rates) the walk is: entry 14.00, price -3.00, FX -0.80, freight -1.50, demurrage -2.20, reallocation -0.42 (the planted -0.5, a 0.08 difference from a
9,180 USD credit reallocation on the same deal), final 6.08, residual 0.00. **The gate therefore does not pass in general.** The failures are in the cleaned data, not in a tolerance:
 - **A stray or missing lot** (most failures): one version of a trade line carries a damaged deal id that nothing in the cleaned data can correct, so a sale or purchase lot is attributed to the
   wrong deal; the deal then has 5 sale lots against 4 purchase lots (or the reverse), and every per-tonne figure is diluted or wrong. The bridge reports `quantity_conflict` for it.
 - **Scale slips left in the cleaned data** (stress profile): a quantity of 30,150,000 MT or a price component of -143,641 USD/t. 3 of the 5 slips seen on seed 11 carried no flag at all.
 - On the stress profile, seeds 11 and others fail with the components off without a flagged defect (entry 14.0, final 6.5): not diagnosed.
**This result is not a first-pass result.** Four definition problems were found by inspecting runs and fixed before the figures above (log rows 34, 35, 36, 40): the one-deal-per-line rule, the
entry view, the invoice-line key (the vendor name had an unresolved variant), and the plausibility quarantine. Before the quarantine and the final fixes the gate passed on 1 of 10 worlds; the
first run on seed 11 gave a price component of +134.4. The tolerances never changed and nothing was tuned to a planted value.

### L2a, freight invoice line to freight trade line (score against the link truth; AUTO precision and recall with the counts, seeds 11 to 14, seed 20260101 separate)
realistic_rates, last built day: AUTO precision 1.000 (649/649), AUTO recall 0.821 to 0.924 (649/740), AUTO+REVIEW recall 0.950 to 0.975 (715/740); 20260101: 166/167 and 0.865. At the baseline end:
AUTO precision 1.000 (508/508), AUTO recall 0.846 to 0.952, AUTO+REVIEW recall 0.967 to 0.992. sample_rates (stress), last built day: AUTO precision 0.995 to 1.000 (643/644), AUTO recall 0.783 to 0.861
(641/787), AUTO+REVIEW recall 0.922 to 0.964 (733/787); baseline end: AUTO precision 1.000 (467/467), AUTO recall 0.770 to 0.905, AUTO+REVIEW 0.919 to 0.974. The voyage-completion-date tie-breaker is
almost unused: on seed 11 there is ONE equal-lots class (the scenario deal) and the date order agrees with the trade-line order. The generator's freight invoices are exact and tidy, so these are upper bounds.
L2b (demurrage) is not built (decision D5). The accrual to invoice link per lot is an unlabelled evidence check only (seed 11: 303 of 540 accruals reversed; 280 of 332 reversals followed by a final
posting of the same deal and vendor within 3 days).

### Reconciliation layers (AUTO matched, REVIEW pending, no link open; scan-only rows are unrecovered until checkpoint 4)
Pooled over seeds 11 to 14, realistic_rates, last built day: trade to terminal 2165 of 2666 matched (0.81), 307 pending, 194 open; trade to invoice (freight only) 649 of 1367 matched (0.47, the
rest are freight lines not invoiced yet or other services awaiting L2b), 68 pending, 650 open; invoice to ERP 2015 of 2578 (0.78), 366 pending, 197 open; ERP to bank 1115 of 1698 (0.66), 313
pending, 270 open. The stress profile is in the same range. Trade to price (seed 11): 276 floating-price trades matched to a full benchmark window, 0 partial, 3 unmatched, 45 pending (window not ended).
One-to-one fan-out is 0 everywhere. **A join defect was found:** repeated ERP document numbers make one L4 link appear twice at record level (1 to 9 pairs per world); the layer counts and drops them
(`repeated_pairs_dropped`, log row 39); the engine is unchanged.

### Allocation bases, as-of and the other controls
Allocation bases v1 (by volume) and v2 (by days) are versioned; a P&L figure names its basis. `pnl_as_of(T, basis)` uses `recorded_at <= T`; the snapshot written from data physically cut at the baseline
end is reproduced exactly on the larger later data in every clean world, and the leakage check found no row recorded after T in any as-of view (both as-of days, all worlds). Every stage records seconds and
rows in a manifest (Phase 3 stages: a few seconds each; the whole analysis about 25 to 30 seconds per world; the quality run about 55 to 150 seconds, with one outlier: sample_rates 20260101 took 2507 s
in the quality run; Phase 3B found and fixed the cause, see below).

### recon_to_gl (items sum to the difference in every world; the sum is asserted)
Items: purchase cost not booked in the GL (the ERP has no purchase-cost account), revenue difference, invoice not yet posted, GL open accrual, translation and rounding, unexplained line difference,
GL postings without a deal, and "FX rows whose deal id could not be resolved" (listed: 4 to 7 rows per world). On seed 11 (last built day, USD million): operational P&L 147, GL P&L 4,346, difference
-4,199 = purchase cost not booked -7,245, revenue difference +2,120, unexplained line difference +1,300, GL postings without a deal -371, invoice not yet posted -3, FX rows unresolved -0.02.
**Do not read this as a good reconciliation:** the "unexplained" and "revenue" items are large because value damage that is not yet repaired or quarantined (scale slips under the quarantine limits, stray lots)
flows into both views. The reconciliation is correct by construction (the items add up) but not yet informative.

### Daily mode (items 6a to 6c)
Not proven equal to a full run on long worlds (see the 3e section): the 42-day window and later-arriving data explain most of the difference; a state-table difference on a 42-day world is unexplained.
Split by day index on that world, the differences do NOT concentrate on the early days (first third of the days: 2 of 14 differ, 1.2% of ledger rows; middle third: 13 of 14, 2.0%; last third: 9 of 14,
0.85%), so a cold-start rebuild of the state table is not indicated and was not changed. The "rebuild then daily against a no-state run" test was built in Phase 3B (below). The linkage headline
figures stay labelled "measured with the veto on" until they are re-measured with the veto off (the default) in checkpoint 4 on fresh seeds and held-out days.

### For Phase 5 (6d)
Link conflicts are **not** an anomaly signal for wrong-deal costs: of 425 established-id conflicts only 2 involved a planted wrong-deal invoice (1 of 229 on the stress profile). Wrong-deal detection must
compare invoices with trades and contract rates instead.

### What could not be verified here
The gate on real data; the cause of the stress-profile failures without a flagged defect; whether a better line-level deal-id repair would close the walk (the data-quality phase owns it); recon_to_gl against a real ledger; every number is on the generator's exact, tidy data.

## Phase 3B: line-level repair, the gate on repaired data, the GL trace, daily cold start, work limit
All rules were frozen in config with a pin test and a dated log row before scoring (rows 42, 43, 44); nothing was tuned on scored data. The TERM-0001 gate was not an optimisation target.

**Line repair (`quality/lines.py`, stage `lines`).** Deal ids on trade lines (single-version lines included) are repaired when two independent views (voyage via L1, other versions of the line, deal profile, freight invoice quantity,
ERP revenue) propose the same established deal; one view is a flag with the proposal. Scale slips (quantity, price) are repaired when two sources agree on the /1000 or x1000 value, otherwise flagged with the proposal.
Scored against the mess truth, seeds 11 to 14 (20260101 separate in the JSONs): trade deal ids right 54-61% -> 77-81% (realistic, 470 damaged cells), 62-69% -> 74-83% (stress, 882). Of the stage's deal-id changes
about 17% are FALSE repairs on undamaged cells (realistic 21 of 126, stress 18 of 130): damaged ids that collide with another line's id corrupt every key-based view. Not tuned; a line-consistency check is a candidate v2.
Scale slips are all-but-always found (trade price recall 1.0 after, trade quantity 1.0; all tables 0.82-0.94 realistic, 0.84-0.90 stress, a range over seeds). Exact repair of trade quantity 0.00-0.40 (realistic) and
0.18-0.23 (stress): quantity slips usually have one source only and are flagged with the proposal. Scale false repairs on clean cells: 0 in every world.

**The gate on repaired data (16 worlds).** Realistic: clean seeds 11-14 passes 2 of 4 at the baseline end and 1 of 4 at the last built day; FRESH seeds 21-23 (run once): 0 of 3 and 0 of 3. Stress: 0 of 4 and 0 of 4; fresh 0 of 3 and 0 of 3.
The gate does not close in general. Silent failures (failing walks with no flag in the cleaned data): 0 in every group, **but the flag test is broad** (any review-queue item on the deal's rows, a quantity conflict, a quarantined
value or a pipeline flag counts), so this is weak evidence that failures are visible: a reviewer would see a flag on almost any deal. A narrower flag would be a better silent-failure test.

**recon_to_gl trace (config pnl.yaml `recon_to_gl`, 11 frozen causes, dashboard threshold 0.10 of the gross difference).** Pooled on seeds 11-14 realistic: purchase cost not booked 76%, revenue not yet posted 20%,
unexplained 1.7%. Unexplained share per world: realistic 0.8-12.1% (seed 11 above the threshold), stress up to 23.5% (seeds 11, 14, 21 above). It stays OFF every dashboard output.

**Allocation.** The as-of walk shows the reallocation shift under basis v1 (volume) vs v2 (days); in the generated worlds 148 of lots (realistic) and 91 (stress) change share between v1 and v2 over 104 and 78 net-zero pairs.

**Daily mode.** `run_quality(until=day)` gives the run on the data as held on that day. The "rebuild then daily vs no-state" test passes (>= 98% of the day's ledger rows equal). Measured on the short world: 76 of 77 ledger rows identical;
state rebuilt from the until-run equals the final-run state in 6127 of 6135 rows, the 8 differences in the last days, so the earlier cold-start hypothesis is not supported and nothing was changed. PROVEN: rebuild + daily on the short world
with a window covering the history. NOT PROVEN: equality on long worlds with a 42-day window (later-arriving data and the window explain most of it).

**Work limit.** The 2507 s run was one line: `right.iloc[j]["rec_key"]` in the L6 split search (2433 of 2439 s). Fixed with a key array (same links), linkage 2439 s -> 2.8 s on that world. A stage-level limit
(`linkage.work_limit_seconds`, 600) stops the L6 split search, reports `work_limit_hit` in the summary and manifest, and never raises. Only this loop has a limit; other stages were 1-20 s.

## Phase 3C: one bounded improvement round (data-quality work stops here)
Rules, acceptance rules and the narrow silent-failure definition were frozen in config with a pin test and log row 45 BEFORE the new seeds 31, 32, 33 were scored (run once, no tuning). Seeds 21-23 are USED (scored in 3B).
- **v2 line consistency (deal ids).** A trade row whose date, counterparty, commodity or quantity (25%) differs from its line's modal reference is foreign to the line and feeds no key-based view. On 31-33 (both profiles): false changes on
  undamaged cells 16 of 159 (10.1%) -> 1 of 134 (0.7%); right repairs 138 -> 133 (0.96 of the 3B rule); wrong repairs on damaged cells 5 -> 0. Acceptance met, v2 is the default (row 46). On 11-14: false 15.2% -> 0%, right repairs 0.94 of 3B.
- **q linked quantity as the second source (quantity slips).** One agreeing linked quantity (terminal, freight invoice, ERP-implied) within 0.1% repairs a quantity slip. On 31-33: right scale repairs 98 -> 137, wrong 0, false on clean cells 0. Acceptance met, default (row 46). On 20260101 realistic it adds nothing.
- **Gate and walk accuracy (raw, 3B cleaned = v1, v2, q, v2q).** The gate pass rate does not improve: over all 32 walks (16 worlds x 2 as-of days) raw passes 9, v1 3, v2 3, q 3, v2q 3. The cleaned data pass LESS often than the data
  with only the checkpoint 1 rules. Mean absolute component error (USD/t, mean over the six components, walks found): raw median 0.31, v1 0.36, v2 0.36; the mean is dominated by x1000 price slips on the stress profile (raw 2.9, v1 2.1, v2 2.0). The line-level repair
  helps the data-quality scores (above) but not the TERM-0001 walk; the cause is diagnosed in Phase 3D below (line identity). Per-component ranges are in PHASE3C_RESULTS.txt.
- **Silent failures, two definitions.** BROAD (any review-queue item or pipeline flag on any row of the deal): 0 silent among failing walks in every state. NARROW (the bridge's own flag, a quarantined value on the walk, or a ledger flag on a walk-relevant field of
  the walk's OWN input rows recorded by the as-of day): 1 silent walk (raw state, seed 32 realistic, baseline end) of 23 failing raw walks; 0 of 29 failing walks in v1/v2/q/v2q. Small numbers; it says the cleaned data flag every failing walk, not that the flags locate the defect.
- **recon_to_gl at runtime.** `dashboard_allowed` stays; `dashboard_text` says "not informative: unexplained share X% ..." above the 10% limit.

## Phase 3D: why the cleaned data pass the gate less often than raw (diagnosis only; no data-quality or bridge change)
Evaluation-side only (`evaluation/phase3d_report.py`, `phase3d_summary.py`; the deal-level scoring is frozen in `pnl.yaml` `phase3d`, log row 47). 16 worlds (seeds 11-14, 20260101, 31-33, both profiles), six data states per world: clean (the generator's clean rows), raw, v1, v2, q, v2q. Log row 48.
- **Clean-world control.** The clean state is the standardised raw state with every damaged cell restored to its original value from the mess truth; it matches the generator's clean rows in all 1,371,287 compared cells. The unchanged bridge passes 32 of 32 walks (residual 0.000; the reallocation component is -0.42 to -0.50 against -0.50). So the bridge, its definitions and the as-of timing are sound, and nothing was changed; the 41-43 re-score was not needed.
- **Walk on the identified and the true deal.** No state ever identifies a wrong deal. "Deal not found" is 0 in the clean, raw and realistic states and 4 to 6 of 16 walks in the stress cleaned states; the walk on the true deal passes exactly as often as the identified walk, so the lower cleaned pass rate is "walk wrong", not identification. Gate passes of 32 walks: clean 32, raw 9, v1 3, v2 3, q 3, v2q 3.
- **Deal level (all deals vs the clean world; within = margin per tonne within 0.25 USD/t).** Cleaned is better than raw in 16 of 16 worlds: share within tolerance, last built day, realistic raw 0.47 -> v2q 0.64, stress 0.26 -> 0.44; the median margin error falls from 0.5 and 20 USD/t to 0.0 and 0.6; lost deals fall from 57 to 23 and from 133 to 66. The mean errors stay large (USD 5 to 13 million per deal) because of x1000 slips and lost deals; the summed P&L of the cleaned state is further from the clean total than raw's (realistic -1,392 vs clean 1,020 USD m; raw 1,717), which is not diagnosed. The stage ablation was not run: cleaned is not worse than raw on the frozen deal-level measures.
- **Cause: line identity.** A trade row whose trade id is blank or corrupted keeps a hash or corrupted `trade_line_key`. The deal-id repair then (correctly) puts the row on its true deal, where it counts as an extra line: a fifth sale lot (every component shrinks by 20%, the walk's "quantity conflict" flag), a second freight estimate (+3.88 USD/t in one world). Raw leaves such a row on a blank or wrong deal, so it never appears in the walk. Counterfactual on the true deal (restore ONE kind of damage from the clean world; passes of 16 walks, realistic / stress): v2q as is 3 / 0; line key restored 11 / 5; deal ids restored 3 / 0; quantity and price restored 3 / 0; all trade attributes 14 / 9; invoice and ERP values 3 / 2; everything 14 / 13. For raw, restoring only the deal ids lowers the passes (7 -> 3 and 2 -> 0): the repair exposes the identity problem. Persistent component errors (same wrong value in raw, v1 and v2) are all data errors: ratios of 0.80 or 1.33 of the planted value are one extra or one missing sale lot, 0.00 a missing ERP posting (fx, reallocation), a few x1000 price slips; none is a definition or bridge error because the control is exact.
- **Not fixed, not verified.** The id stage does not re-link an orphan version to its line; data-quality work stopped in Phase 3C, so this is reported, not built. (Phase 3E: the orphan re-link was then built and the realistic seed 13 walk traced to the ERP document number.) Two realistic walks (seed 13, both days) and three stress walks stay wrong even with every trade, invoice and ERP attribute restored (not diagnosed: status order, bank or terminal rows, rows excluded as duplicates). The ratio explanations for persistent errors are consistent with the data, not each tested.

## Phase 3E: line re-linking (the last bounded data-quality round), total P&L, and the walks that stay wrong
Code: `quality/lines.py` `relink_lines` (config `quality.yaml` `lines.relink`, rule `lines.relink`, field `trade_line_key`; the trade id stays as delivered), scoring `evaluation/relink_eval.py`, `phase3e_report.py`, `phase3e_summary.py`. Rules frozen and pinned before scoring (log row 49), result and switch-on in log row 50. 16 worlds (fresh seeds 41-43 run once; dev 11-14; exploration 20260101; both profiles); states: clean, raw, v2q (the Phase 3C default), v3 (v2q + re-link).
- **Rule.** After the deal ids are repaired, rows of one deal, trade type, trade date, quantity (0.5 mt) and counterparty (name similarity 0.85) form a cluster. A line has at most one version per drop, so a cluster needs as many lines as its most crowded drop has rows: one line means every row takes one key; identical lots (four identical freight lots exist) are never merged, a later version joins the only line without a row in its drop, else the line with the same price, else it is flagged. The key is the most common one, a well-formed TR- key first, a key also carried by rows outside the cluster last.
- **Acceptance (fresh 41-43, both profiles pooled): MET, thin.** 305 changes, 301 right, 4 false merges of different true lines (1.3%, limit 5%); 380 of 473 orphans that have a true line in the data re-linked right (80.3%, needs 80%); lost deals 38 -> 37 (no increase). Realistic 125 of 125 right, 84% of orphans; stress 176 of 180 right, 78% of orphans (below 80%: the rule is pooled, so it is met, but stress alone is not: 79% on dev and 76% on the exploration world). Clean lines split over several keys 373 -> 73; orphans 980 -> 791. The stage is ON by default (log row 50).
- **Headline = deal level (all deals vs the clean world, within 0.25 USD/t, last built day, pooled over 16 worlds).** Realistic: raw 0.46, v2q 0.63, v3 0.71 (780, 1071, 1196 of 1694 deals); stress: 0.26, 0.43, 0.51 (472, 771, 911 of 1785). Lost deals: realistic 64 -> 30 -> 27, stress 136 -> 70 -> 69. v3 beats v2q and raw in all 16 worlds, both days. Mean margin errors stay large (tens to hundreds of USD/t, USD 2 to 20 million per deal): a few wrong deals with a x1000 slip or a missing lot dominate the mean; the median is 0.0 in the cleaned states.
- **The gate (an illustration).** It does not move: 32 walks, clean 32, raw 8, v2q 3, v3 3 (fresh seeds, 12 walks: raw 2, v2q 0, v3 0). "Deal not found" is 6 (stress cleaned states) and 2 (raw). No wrong deal is identified. Every failing walk carries a flag (no broad or narrow silent failure).
- **Total P&L (last built day, USD m, state minus clean total, summed over the worlds).** Realistic fresh (clean 402): raw +1,104, v2q +398, v3 +90, closer to the clean total after the re-link in 3 of 3 worlds; realistic dev (clean 454): raw +271, v2q -958, v3 -543 (3 of 4 closer; summed absolute error 896, 1,003, 891). Stress fresh (clean 437): -5,266, -6,417, -6,856 (1 of 3 closer); stress dev (clean 481): -3,388, -5,108, -4,453 (4 of 4 closer). So the re-link moves the total toward the clean total in 11 of 16 worlds but the total is still wrong, in stress by thousands of USD m. One-at-a-time undoing of a damage kind shows the cause: in stress, restoring the ERP amounts alone brings the total to -818 (fresh) and -42 (dev); restoring the invoice amounts and quantities brings it to -4,678 and -3,215; restoring the trade values, trade deal ids or line keys does not (the trade side is already close). In realistic worlds the picture is mixed (a lost lot and an extra line cancel). The kinds interact, so the figures do not add up, and "everything restored" leaves 37 to 533 USD m (see below). Which scale or amount damage in ERP and invoices stays below the quarantine limit was NOT measured.
- **ERP postings without a deal (last built day).** Realistic: 478 of 17,769 in raw, 369 after cleaning; stress: 1,634 of 18,119 in raw, 1,316 after cleaning. A link of any kind exists for only 16 (realistic) and 53 (stress) of them, an AUTO link for 14 and 47, and the linked partner carries the true deal in 9 and 15. So almost all of them cannot get a deal from the links; they are outside every deal.
- **The walks that stay wrong with every attribute restored.** Realistic seed 13 (diagnosed on the kept world): restoring the ERP `document_no` alone makes the walk pass (FX -0.8 instead of 0.0). The reversal pairing in the deal view matches an accrual to its `-REV` reversal by document number (`deal_view.py`); a damaged document number breaks the pair. That is a data defect in the ERP document number (the ids stage does not repair it for these rows), not a bridge error: the clean control passes. Realistic seed 43 has the same signature (FX 0.0, all else exact), not tested. In stress, two walks (seeds 12 and 41, baseline) fail with a purchase and sale quantity conflict, one (seed 14) with price -2.25, one (seed 42) with reallocation 0.0: NOT diagnosed (their worlds were not kept; one hour time-box).
- **What is still wrong.** Orphans that have no mate in the data cannot be re-linked and stay as extra lines only if their deal is also right; stress re-links 78%; identical lots with a later version are flagged, not linked (about one flag in nine changes); ERP postings without a deal (above); damaged ERP document numbers; x1000 slips in ERP and invoice amounts (suspected from the total P&L, not measured); the gate fails on 29 of 32 walks. Data-quality work stops here (not started: checkpoint 4, Phase 4).

## Phase 4 and 4B: forecasting (fresh seeds 51-53 scored once) and item 4a (acceptance on 61-63: NOT met; switch OFF)
Code: `deal_finance/forecasting/` (`series.py` first-release series and market context, `models.py`, `backtest.py`, `metrics.py`, `cash_timing.py`, `tracking.py`), config `forecasting.yaml` (rules frozen, log rows 51 and 53), evaluation `evaluation/phase4_world.py`, `phase4_report.py`, `phase4_summary.py`, `phase4_lookahead.py`. Full text, rules and results: `docs/MODEL_SELECTION.md`; log rows 54 (forecasting result) and 55 (4a result).
- A series point is the FIRST release of a day (entities first recorded that day, values of their first row) from the cleaned state of one full run; the scored backtest uses one full run cut by recorded_at. Look-ahead (dev 11, daily mode at 11 weekly origins): the first-release values of the day are equal in the daily run and the full run at all 11 origins; 6.6% of invoice rows differ in a key field.
- Fresh seeds, realistic profile (the rules): R3 pass (7 of 7 weekdays within 0.10 of the CLEAN world), R4 pass (coverage 0.71 to 0.78), R5 pass; R6 per class: counts 4.9% = no claim, amounts 22.4% and bank 36.6% = claim holds, but 10 of 16 robust-baseline selections are attributed to data damage (median or mean of damaged days beats seasonal models). Seasonality adds little (Holt-Winters selected 4 of 30 times). No market-context effect. Nothing registered.
- Deviation to remember (decision D3): the generator's weekday multipliers are not the realised pattern (rejected days roll forward), so R3 compares with the clean world's own pattern, not the spec multipliers.
- Amount-series accuracy is bounded by data damage: best 7-day WAPE cleaned versus clean world, bank receipts 80-89% against 11-19%, invoice amount up to 43% against 18%; counts are not affected. The cause is not measured (suspect x1000 slips under the quarantine limit; Phase 5 plan rule R1).
- Item 4a (ERP accrual/reversal pairing and posting identity by content, `pnl/erp_pairing.py`, config `pnl.yaml` `erp_pairing`, OFF): on the fresh seeds 61-63 (both profiles) the clean control is identical and the deal-level share rises in all 12 world-days, but the false pairs are 4 of 142 (2.8% against the 2% limit): acceptance NOT MET; the switch stays OFF. The mean margin error is unchanged on realistic and worse on stress (6 of 6 world-days) because the switch brings back postings with damaged amounts (3 to 7 x1000 slips per stress world-day).

## Phase 5: anomaly detection (fresh seeds 71-73 scored once; R6 recall NOT met)
Code `deal_finance/anomaly/` (R1-R9, statistical, unify, the withheld-flag view), config `anomaly.yaml` (frozen: log rows 56, 57), evaluation `evaluation/phase5_*.py`; full text and tables in `docs/ANOMALY_DETECTION.md`; log row 58 has the result.
- Fresh realistic worlds pooled: R1 53 of 64 slips (0.83, 0 false), R2 129 of 129, R3 299 of 299, R4 30 of 72 planted (explained precision 0.64: most unplanted flags sit on invoices whose deal id the mess damaged), R5 36 of 83, **R6 22 of 29 = 0.76 (NOT met, 0.80)**, R7 64 of 71, R8 64 of 69; planted USD captured 0.91 with R8, 0.75 without. Stress is reported and misses R1 (0.76), R5 and R7.
- R9 (payment and timing) is unscored; the injection harness finds 10 of 10 designed cases (labelled recall of cases the author designed). The Isolation Forest ablation found nothing the rules missed (dev only). The detectors never read the truth (test).
- 4a diagnostic: withholding R1-flagged postings brings the mean error with 4a on to or below the 4a-off level in 11 of 12 world-days, but most of that is the withholding itself and 4a still adds error on stress; the switch stays OFF.


## Phase 6: the finance refresh job on the scheduler (built; SYNTHETIC)

One extra APScheduler job runs `jobs/run_finance_refresh.py` as a subprocess (timeout `FINANCE_REFRESH_TIMEOUT_MIN`, default 20), gated by `FINANCE_ENABLED` (default off). Original code touched: two lines in `jobs/scheduler.py`. Operator notes: `docs/FINANCE_SCHEDULER.md`.
Measured on a 30-day replay (realistic profile, seed 81, 300 rows a day, 30-day baseline, one world, the child run in-process by the replay harness): all 30 refreshes published; total 152-357 s (median 262 s), full quality run 72-225 s, reconciliation 20-44 s, P&L and bridge 16-39 s, forecasts 4-35 s, anomaly detection 30-67 s, peak working set 489 MB. The TERM-0001 walk closed on every day of this world.
The first replay used daily-delta quality: the frozen gate failed on 10 of 23 days (duplicated one-to-one L1 links across days), so the refresh now runs a full quality run each day while the last full run took at most 480 s (log rows 59-60). A passing gate means structurally sound data, not that every walk closes. Finance is not shown in the dashboard's source-health list (that needs an original-file edit that was not approved).

## Phase 7B: an example of a walk that fails (diagnosis of one snapshot world; SYNTHETIC)
Phase 6 replay world, seed 81, final day 2026-10-22 (`PHASE7B_DIAG.json`, `deal_finance/evaluation/phase7b_diag.py`). Scenario deal DL-1111: clean world entry 14.00 to final 6.00, price -3.00, freight -1.50, 120,000 t bought and sold; cleaned state entry -137.35 to final -147.41, price -2.25, freight -4.30, with 150,000 t purchase against 120,000 t sale (quantity conflict). Cause: one extra purchase lot kept as an orphan line (the line-identity damage of Phases 3D and 3E). Across the 510 deals present in both states, 376 are within 0.25 USD/t of the clean world; median margin per tonne 8.66 cleaned against 8.82 clean. In the exact wording the page uses: entry 14.00 to final 6.00, price -3.00, freight -1.50 (clean world); entry -137.35 to final -147.41, price -2.25, freight -4.30 (cleaned state); 150,000 t purchase against 120,000 t sale.

## Phase 8C notes (dashboard wording; SYNTHETIC)
- **Reconciliation to the GL, the largest item.** "Unbooked purchase cost" exists by design (the synthetic ERP carries no purchase cost; DOMAIN_ASSUMPTIONS A9). On the diagnosed Phase 7B world it is -19.8bn in the cleaned state and -20.0bn in the clean world (`PHASE7B_DIAG.json`), so it is not damage.
- **Fresh seeds 41-43 (realistic, three worlds, Phase 3E summary).** Share of deals within 0.25 USD/t of the clean world after cleaning plus line re-linking (v3): 0.70 in each of the three worlds on the last built day (0.68 to 0.74, median 0.71, at the baseline end); raw 0.42 to 0.49; cleaned without re-linking (v2q) 0.63 to 0.64 on the last built day.
- **Which numbers are fresh.** The deal-level shares pooled over 16 worlds (780, 1,071 and 1,196 of 1,694; stress 472, 771 and 911 of 1,785) include the worlds used during development; only the anomaly results (seeds 71-73) and the forecasting results (seeds 51-53) are fresh seeds scored once.

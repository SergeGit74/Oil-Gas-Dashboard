# Known gaps

SYNTHETIC finance data throughout; every figure is an upper bound. Honest list, grouped by kind. Where a number appears it is the measured one (see `finance_views/measured_results.json`).

## Not built
- **OCR and scanned documents** (Phase 2B checkpoint 4): scan-only rows are reported as unrecovered in the reconciliation layers.
- **Bank slips** (parsing of bank payment documents).
- **"Your book" brief section** (would touch the brief code and the evaluator context; needs its own approval).
- Any write-back from the dashboard (the review queue is read-only).

## Not validated
- **No real-ledger validation.** Nothing was run on a real ledger; the generator's payments are exact and its defects are known, so a real ledger will be worse. All assumptions are in `docs/DOMAIN_ASSUMPTIONS.md` as "to validate with a practitioner".
- LLM judgments on the news side (tagging, sentiment, the brief evaluator) are not validated against analyst judgment.
- The finance refresh job was **never run under the real scheduler for days**; it was exercised by a 30-day replay harness, fake-subprocess tests and a real sleeping child for the timeout.
- **Docker images were never built on this machine** (CI builds and smoke-tests the news image); the finance job and page were not tested in a container; PostgreSQL job rows were tested only on the embedded server.
- Streamlit Community Cloud with the Deal Finance page and the committed snapshot folder was not tested.
- The Deal Finance page was checked by element trees and text, not by screenshots.

## Measured shortfalls
- **The TERM-0001 margin walk closes in only 3 of 32 walks** on cleaned data (clean-world control 32 of 32; raw 8 of 32): the bridge is exact, the data are damaged (mostly line identity: an extra or missing lot).
- **The demo walk is one world.** The page's snapshot shows one run; when its bridge adds up that says nothing about the steps being right. The page shows a failing example and the across-worlds table beside it.
- **R6 duplicates found 22 of 29** (needs 0.80): not met. R4 wrong-deal precision against planted cases is 0.11 (damaged deal ids in the cleaned data); the stress profile misses its lines for x1000 slips (426 of 560), wrong period (24 of 85) and reallocation (47 of 69).
- **Item 4a** (ERP accrual pairing by content) stays **off**: false pairs 2.8% against a 2% line.
- Forecasting: the count series gain 4.9% over seasonal naive (needs 5%: no claim); amount and bank gains are a robust baseline beating a seasonal model on damaged data; amount accuracy is bounded by data damage.
- Total P&L is fragile: Phase 3E totals were off by +90 to +1,104 USD million against clean totals of 402 and 454 (realistic worlds); read medians and distributions.
- recon_to_gl shows a very large "unbooked purchase cost" by design (the synthetic ERP carries no purchase cost).

## Operational
- **Daily-delta fallback.** The refresh runs a full cleaning pass each day while the last one took at most 480 s; beyond that it falls back to daily deltas plus a weekly full rebuild, and daily deltas can leave one-to-one L1 links duplicated until the rebuild (the frozen gate failed on 10 of 23 days in the daily-only replay; log row 60). A link de-duplication rule in the quality layer would be the real fix.
- The snapshot's `code_version` must match the code that built it; rebuild after changes to `pages/`, `finance_views/`, `finance_source.py`, `scripts/` or `deal_finance/` (docs/FINANCE_DASHBOARD.md).
- The default finance run uses a synthetic market walk, not real market data.
- Finance health is a `job_runs` row and an alert; it does not appear in the dashboard's source-health list (that needs an edit of `jobs/source_health.py`).

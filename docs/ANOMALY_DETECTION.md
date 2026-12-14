# Anomaly detection (Phase 5): investigation candidates on the cleaned deal-finance data

SYNTHETIC data only. Every figure is an upper bound on what a real ledger would give. **A flag is an investigation candidate, never a confirmed finding**; every explanation text says so. No flag repairs or changes the cleaned data.

## 1. What is built
`deal_finance/anomaly/`: pure functions of the cleaned state as of a day (`run.detect`), no truth store is read (a test checks the imports and that the code never mentions the truth directory).
- Rules (config `anomaly.yaml`): R1 x1000 slip, R2 invoice amount vs quantity x rate, R3 invoice rate vs contract rate, R4 wrong deal (freight lines against the freight trades of every established deal; other services when a deal carries the same service twice), R5 wrong period (the ERP posting that books an invoice is dated much later than the invoice), R6 duplicates (the content rule plus the `ids.possible_duplicate` view restricted to invoices and trades), R7 net-zero reallocation, R8 related-party price against the benchmark, R9 unusual payment and timing (early payment, aged dispute, second payment, payment above everything the deal can owe).
- Statistical layer: modified z-score on the invoice rate against the contract rate per service; a class-level detector for amounts more than 30 times the 95th percentile of their class (USD 1m minimum).
- Unified output (the brief's columns plus `methods_agreeing`, `run_id`, `table`, `source_id`): the priority is a config function of the score, the USD impact and the number of agreeing methods; the explanation is a deterministic template (expected, actual, difference, impact, method, "an investigation candidate, not a finding").
- The withheld-flag view (`anomaly/view.py`): off by default; leaves R1-flagged ERP postings out of a deal view. A diagnostic for the 4a decision, not a repair.
- Evaluation code (reads the truth): `evaluation/phase5_eval.py` (per type, found of planted, precision, recall, precision at k, planted USD captured, R1 against the mess truth), `phase5_summary.py`, `phase5_inject.py` (R9 harness), `phase5_diag4a.py`, `phase5_ml.py`.

## 2. How it was scored (frozen before scoring; log rows 56, 57, 58)
R1-R3 numbers were frozen BEFORE the first dev look; R4-R8 after the dev look with the dev numbers in the log row; fresh seeds 71, 72, 73 were generated only after everything was frozen and committed, and scored ONCE (realistic profile = the rules, pooled over the three worlds; stress reported). What changed after the first dev look at R1 was the reference set and the direction rule, not a number (log row 57).

## 3. Results on the fresh seeds 71-73, realistic (found of planted; clean-world run in brackets)
| rule | result | verdict |
|---|---|---|
| R1 x1000 (ERP and invoice amounts still wrong in the cleaned state) | found 53 of 64 = 0.83; 53 flags, 0 false | recall MET (0.80), false flags MET (5%) |
| R2 amount vs quantity x rate | found 129 of 129; 136 flags, all true (clean world the same) | MET |
| R3 rate vs contract | found 299 of 299; 310 flags, 310 true | MET |
| R4 wrong deal | found 30 of 72 = 0.42; 284 flags, 30 true; 151 more sit on an invoice whose deal-id cell the mess damaged: explained 181 of 284 = 0.64 | recall MET (0.25), explained precision MET (0.60) |
| R5 wrong period | found 36 of 83 = 0.43; 43 flags, 36 true = 0.84 | MET |
| R6 duplicates | found 22 of 29 = 0.76 (clean world 28 of 29); 32 flags, 32 true | recall **NOT MET** (0.80), precision MET |
| R7 reallocation | found 64 of 71 = 0.90; 198 flags, 128 true = 0.65 | MET |
| R8 related party | found 64 of 69 = 0.93; 145 flags, 109 true = 0.75 | MET |
| planted USD impact captured | with R8 459m of 505m = 0.91; without R8 60.3m of 80.3m = 0.75 | MET (0.70) |
R9 is unscored on the generator's truth (it plants no payment anomaly). Leakage test: pass. Flags per 84-day world: 447 to 532 (realistic; 5,000 on stress: the stress profile plants thousands of amount and rate anomalies).
Stress (reported, not a rule): R1 426 of 560 = 0.76; R2 7,460 of 7,514; R3 4,593 of 4,615; R4 22 of 67; R5 24 of 85 (below the 0.35 line); R6 27 of 28; R7 47 of 69 = 0.68 (below the 0.80 line); R8 68 of 71.

## 4. What the numbers do and do not say
- R2 and R3 are exact comparisons: they find every planted line, also in the cleaned state. R8 and R6 (content) are close behind.
- **R4 cannot separate planted wrong deals from data damage.** The cleaned state still carries invoices whose deal id the mess damaged; the rule finds those too (151 of the 254 unplanted flags). Against the planted lines alone precision is 0.11; the clean world gives 0.62. Wrong-deal flags are real wrong deals, but most are not the planted ones.
- **R6 misses 7 planted duplicates in the cleaned state** (the clean world misses 1): the repeated invoice sits on a damaged deal id or vendor name, so the content match does not pair them.
- **R5** finds about half of the planted shifted postings (the matching of an ERP posting to its invoice by amount is blurred by FX and by lots of equal size); precision is high.
- **R7** flags every equal-and-opposite pair, including the roughly 3% legitimate reallocations and others that happen to match; the system has no way to see the documented basis change, so precision stays near 0.65.
- Data damage lowers recall most visibly on R4, R6 and R5; the clean-world column shows how much.

## 5. R9 injection harness (recall of cases the author designed, NOT a performance claim)
On a copy of the cleaned state of each fresh world, 10 designed cases per rule were injected and the detector run: aged dispute 10 of 10 in all 6 worlds, second payment 10 of 10, payment above everything the deal can owe 10 of 10; early payment 1 of 1, 2 of 2, 1 of 1 on realistic worlds (only one case per vendor can be injected without moving the vendor's own percentile; 0 candidates on stress). The natural flags of the uninjected state (the review load) are 31 to 46 payment-above-total, 15 to 24 aged disputes, 6 to 10 second payments, 2 to 11 early payments per realistic world (and 119 to 156 aged disputes on stress).

## 6. The 4a decision (diagnostic only; the switch stays OFF)
With the R1-flagged ERP postings withheld, does the deal-level mean margin error with 4a on return to the level with 4a off? On the six fresh standard worlds (12 world-days): on-with-withheld is at or below off in 11 of 12 (the exception: realistic 72, last day, 33.7 against 33.1 USD/t). Examples: stress 72 last day off 180.3, on 272.3, on with withheld 165.0; stress 71 baseline 380.2, 380.0, 322.3; realistic 71 last day 79.2, 80.0, 58.3. BUT most of the improvement comes from withholding itself (off with withheld is as low or lower: 57.5, 73.1, 322.4), and in stress world 72 4a on still adds 23 to 92 USD/t over off-with-withheld (94.9 against 71.5 and 165.0 against 73.1): the postings R1 does not catch (recall 0.76 to 0.83) still come back. Share within tolerance rises with 4a in all 12. Conclusion for your decision: withholding R1-flagged postings is worth doing on its own; it does not make the 4a switch safe on stress-like data because of the slips R1 misses and because 4a's false pairs (2.8% in Phase 4B) are not addressed.

## 7. ML layer (ablation, dev worlds only)
Isolation Forest on five ratio features of the latest invoice lines (contamination 5%): found 92 and 107 planted invoice entities but **0** that the rules had missed; 15% and 6% of its flags fall on lines that are neither planted nor rule-flagged (limit 5%). Not adopted; not registered; LOF, One-Class SVM, DBSCAN and the autoencoder were not trained (volume and benefit). The fresh worlds' truth directories were deleted after scoring, so the ablation is dev only.

## 8. What could not be verified
R4 against a precise definition of "wrong deal" in a real ledger; the daily-mode run time of the detectors (the figures are whole-world: 106 to 193 s for detection on the cleaned state, the clean state and scoring); R9 precision (no truth); the stress profile's pass/fail (not a rule); anything on real data.

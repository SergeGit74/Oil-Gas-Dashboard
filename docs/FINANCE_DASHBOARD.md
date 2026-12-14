# Deal Finance page (Phase 7)

SYNTHETIC DATA ONLY. Every figure is an upper bound on what a real ledger would give. Open it locally: `.\venv\Scripts\streamlit.exe run app.py` and choose **Deal Finance** in the sidebar (or `streamlit run demo_app/streamlit_app.py` for the read-only demo).

## Where the data comes from
`finance_source.choose()`: **live** = the `latest` *published* run in `outputs/finance` (a failed or gate-failed run never moves `latest`; DEMO_MODE never reads it); otherwise **snapshot** = `demo/finance/` (`FINANCE_SNAPSHOT_DIR` overrides the folder). The snapshot's meta file lists the sha256 of every file; a changed file stops the page with a message. A live run older than 36 hours shows a warning.
All page logic is in `finance_views/views.py` (pure functions) and `finance_source.py`; the page is a thin shell. No DuckDB, statsmodels, scikit-learn or mlflow is imported; pandas, pyarrow and Altair (shipped with Streamlit) only.

## Tabs
Portfolio, Margin Walk, Data Quality, Reconciliation, Forecast, Anomaly Review, Exposure and Cash, Method and Data. Each opens with the synthetic-data warning and the run id, desk day and code version.

## Margin Walk: what the three labels mean
The walk goes from the booked netback to the final netback in USD per tonne; the steps add up exactly, and what is left is shown as its own bar, "Unexplained". Each step gets one label, decided **only from rows that exist in the run** (the dashboard cannot see the truth, so it never says a step was "recovered"):
- **supported by a document of the right kind**: an invoice or ERP row of that kind exists on the deal (freight, demurrage, FX, reallocation, other); for price, a later trade version with a different price exists.
- **no supporting document found**: the step is not zero, but no such row exists, or only the trade estimate does.
- **not checkable on this data**: the step is zero and no row of that kind exists.
A label does not say the amount is right. The evidence (row counts by source) is computed in `deal_finance/pipeline/view_stage.py` at refresh time and stored in the manifest.
Next to the walk the page always shows "walks that close on cleaned data across synthetic worlds" (clean control 32 of 32; raw 8; cleaned 3; cleaned with re-link, the default, 3 of 32; Phase 3E). Two statements are kept apart (Phase 7B). **"The bridge adds up (residual X USD/t)"** is arithmetic on the shown run (residual within 0.25 USD/t); it says nothing about whether the steps are right. **"The walk closes"** is reserved for the evaluation on synthetic worlds (residual within 0.25 USD/t AND every step matches the clean world, knowable only where the truth is known). The run-level sentence never says "closes" or "nothing unexplained" without saying that the steps are not checked against the truth.
**Portfolio** opens sorted by revenue (largest first), with the distribution above the table (median margin per tonne, share of deals with a negative margin, deals not yet final) and the measured median error and share within tolerance (static, with counts). **Exposure** lists open invoices by resolved canonical vendor name; unresolved name variants are listed separately. **Anomaly Review** keeps up to 40 candidates per type (largest impact first) so every type appears.

## The R1-withheld-flag view (display only)
ERP postings that rule R1 flags as suspected x1000 slips are left out of the displayed deal P&L (`deal_pnl_view`), with the banner "N postings withheld: suspected x1000 slip (R1); some slips may be undetected." The default table (`pnl_snapshot_*`, view off) is what the publish gate and every earlier phase use. Item 4a stays off.

## One source for measured numbers
`finance_views/measured_results.json` (written by `scripts/make_finance_results.py`, copied into the snapshot) feeds Data Quality, Forecast, Anomaly Review, Margin Walk and Method. `tests/test_finance_results.py` checks that every number appears in `docs/ANOMALY_DETECTION.md`, `docs/MODEL_SELECTION.md` or `docs/FINANCE_MODEL.md`. Counts are shown next to every ratio; R6 (22 of 29, rule NOT met) and the stress misses are shown.

## The snapshot: how the run was chosen and how to rebuild
Rule (log row 63, Phase 7B; it SUPERSEDES the row-62 rule): the snapshot world is the STANDARD realistic 84-day world (baseline 77 days, 300 rows a day) with fresh seed 91, run through the Phase 7 refresh on its final day, so that the demo can be read next to the measured results (all on standard 84-day worlds). The earlier snapshot world (a 30-day-baseline replay world) was dropped because the diagnosis found remaining line-identity damage on its scenario deal (extra purchase lot), not because of any walk outcome; seed 91's outcome is reported as it is and no seed was searched.
Build: `python scripts/make_finance_snapshot.py --base <finance output folder> --run-id <published run> --out demo/finance`. It refuses an unpublished run, a size over 5 MB, and a secret/e-mail/path scan match; it is read-only on the output folder; it keeps the top 500 review items and top 300 anomaly candidates. The folder is **not committed by Claude**: review it, then `git add demo/finance`.

## Tests (no network, no paid call)
`tests/test_finance_pages.py` (AppTest renders every tab from a hand-made snapshot and from the real one if present; the rendered text of all tabs must not contain *fraud*, *confirmed* or *error found*; no data and a tampered snapshot give a message; a failed run is never live; the builder refuses and stays read-only), `tests/test_finance_results.py`, `tests/finance/test_fin_pipeline.py` (the new view tables and the walk evidence). `python scripts/render_finance_page.py out.txt` writes the rendered element text for review.

## Manual checklist (no browser tool was used; please send screenshots)
1. Open the page: the yellow synthetic warning is first; the caption names the run, the day and "frozen snapshot".
2. Portfolio: the totals add up with the table; the banner "N postings withheld ..." is visible; sorting a column works.
3. Margin Walk: read the sentence aloud; the bars run entry -> steps -> Unexplained -> Final; the table under it matches the bars; each step has one of the three labels; the across-worlds table shows 3 of 32; a closing walk carries the "one run" note.
4. Data Quality: the review queue has one row per distinct name string; measured tables show "N of M".
5. Reconciliation: the layer table; the GL block only when allowed, else one "not informative" line.
6. Forecast: pick each series; the band (lo, hi) surrounds the line; no sentence claims value; the amount-series caveat is visible.
7. Anomaly Review: every row is an "investigation candidate"; filters work; R6 shows 22 of 29 NOT MET; stress rows are shown.
8. Exposure and Cash: open invoices by vendor and age; 7-day cash bars; R9 stated as off.
9. Method and Data: limitations list, "not built" line, no banned words.
10. Narrow window (about 400 px wide): tables scroll inside their frame; nothing overlaps; tabs stay reachable.
11. Delete or edit one file in `demo/finance/`: the page must stop with a checksum message.

## Snapshot provenance rule (Phase 8)
The snapshot's `code_version` is the commit that was HEAD when the run was made. It must equal the commit of the code that built it, so the snapshot is rebuilt (same rule: standard realistic 84-day world, fresh seed 91, final day) after ANY later change to `pages/`, `finance_views/`, `finance_source.py`, `scripts/` or `deal_finance/`. Commits that only touch documentation (README, docs/, notes) do not make the stamp wrong. A rebuilt snapshot is committed only if the owner-reviewed data files are unchanged (compared by sha256; run id, timings, `captured_at` and the meta stamp may differ).

## Two static panels (Phase 8)
Portfolio: a caption under the metrics says totals move with a few damaged deals (Phase 3E: +90 to +1,104 USD million against clean totals of 402 and 454); read the median and the distribution. Margin Walk and Method: "When the walk fails (an example from another synthetic world; not this run)": clean world 14.00 to 6.00, cleaned state -137.35 to -147.41, one extra purchase lot (150,000 t bought against 120,000 t sold), price -2.25 and freight -4.30 instead of -3.00 and -1.50. The numbers are in `finance_views/measured_results.json` and tied by a test to `docs/FINANCE_MODEL.md`.

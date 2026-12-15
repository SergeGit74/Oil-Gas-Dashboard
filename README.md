# Oil & Gas Morning Intelligence + Deal Finance (synthetic)

Two things in one repository, one dashboard:

1. **Morning intelligence (live code, real APIs):** a scheduler collects oil and gas news and prices, scores source trust, writes a morning brief only from verified articles and **checks the brief against its sources before publishing it**.
2. **Deal Finance (fully synthetic):** a package that cleans messy deal ledgers, links invoices, ERP postings, bank lines and trades, builds a deal P&L and a margin walk, forecasts cash-related series and flags anomalies. Everything here runs on an **invented** generator with known defects, so every result is an **upper bound** for a real ledger, not an estimate of one.

**Status: working draft.** Not financial, investment or trading advice. Demo: [TODO: demo URL]. Walkthrough: [TODO: video URL]. Screenshots:  ![Morning Intelligence dashboard: market prices and EIA weekly data](docs/images/01_morning_intelligence_prices.png)

![Morning Intelligence dashboard: sentiment charts and morning brief](docs/images/02_morning_brief_sentiment.png)

![Deal Finance, Portfolio tab](docs/images/03_deal_finance_portfolio.png)

![Deal Finance, Margin Walk tab](docs/images/04_deal_finance_margin_walk.png)

![Deal Finance, Forecast tab](docs/images/05_deal_finance_forecast.png)

## The three headline results (cleaning: 16 synthetic worlds pooled, including worlds used during development; anomalies: fresh seeds 71-73 scored once; forecasting: fresh seeds 51-53 scored once)

Rules were frozen before scoring. Only the anomaly numbers and the forecasting numbers are fresh seeds scored once; the cleaning numbers (780, 1,071 and 1,196 of 1,694; 472, 771 and 911 of 1,785) pool 16 worlds that include the worlds used while the cleaning was developed. On the fresh seeds 41-43 alone (realistic, three worlds) the cleaned plus re-link share was about 0.70 in each world on the last built day. "Within 0.25 USD/t" means the deal's margin is recovered to within 25 cents a tonne of the clean world's margin.

1. **Cleaning and linking (pooled, 16 worlds).** Share of deals whose margin is within 0.25 USD/t of the clean world, realistic profile: raw 780 of 1,694, cleaned 1,071 of 1,694, cleaned plus line re-linking 1,196 of 1,694 (stress profile: 472, 771 and 911 of 1,785).

   *Caveats:* the typical deal is right (median error 0.0 USD/t) but a few wrong deals dominate the mean; the TERM-0001 margin walk closes on cleaned data in only 3 of 32 walks (the clean-world control closes 32 of 32, so the bridge itself is exact: the failures are data damage).
2. **Anomaly detection.** Planted cases found, realistic worlds: x1000 slips 53 of 64 (0 false flags), amount vs quantity x rate 129 of 129, rate vs contract 299 of 299, wrong deal 30 of 72, wrong period 36 of 83, reallocation 64 of 71, related-party price 64 of 69; planted USD impact captured 459m of 505m = 0.91 (0.75 without the related-party rule).

   *Caveats:* **duplicates 22 of 29 did NOT meet their 0.80 line**; wrong-deal precision against the planted cases is only 0.11 because the cleaned data still carry damaged deal ids; on the stress profile x1000 slips (426 of 560), wrong period (24 of 85) and reallocation (47 of 69) fall below their lines. These are recalls of cases the generator planted, not a performance claim on real data. Flags are "investigation candidates", never findings.
3. **Forecasting.** Over a seasonal-naive baseline the selected model improves the 7-day-sum error by 4.9% on count series (needs 5%: **no claim**), 22.4% on amounts and 36.6% on bank flows.

   *Caveats:* the amount and bank gains are mostly a robust baseline (median or mean) beating a seasonal model on damaged data, not evidence that forecasting works; amount-series accuracy is bounded by data damage; no value claim is made.

All numbers above come from one file, `finance_views/measured_results.json`; a test ties them to `docs/ANOMALY_DETECTION.md`, `docs/MODEL_SELECTION.md` and `docs/FINANCE_MODEL.md`, and another to this README.

## What is synthetic, what is live, what is snapshot

- **Synthetic:** all of Deal Finance (invented counterparties, vendors, amounts). Nothing describes a real company or book.
- **Live:** the news collection, tagging, sentiment, brief and its evaluation (real APIs, your own keys and spend). The Deal Finance tabs read the latest *published* finance run when the optional finance job is on (`FINANCE_ENABLED=true`, [`docs/FINANCE_SCHEDULER.md`](docs/FINANCE_SCHEDULER.md)).
- **Snapshot:** the public demo is frozen and read-only (`demo/demo_store.db` for news, `demo/finance/` for Deal Finance) and never calls an API or runs a job.

## What to open in 10 minutes

1. `streamlit run demo_app/streamlit_app.py`, then **Deal Finance**: *Margin Walk* (read the sentence, then the "when the walk fails" example), then *Anomaly Review* (the rule table shows the misses).
2. [`docs/FINANCE_MODEL.md`](docs/FINANCE_MODEL.md) (headings only), then [`docs/KNOWN_GAPS.md`](docs/KNOWN_GAPS.md).
3. [`docs/VERIFICATION_LOG.md`](docs/VERIFICATION_LOG.md) rows 56 to 58: rules frozen with a dated row, then scored once.
4. `tests/finance/test_fin_anomaly.py`: the test that detectors never read the truth store.

## The method in one paragraph

Each rule, tolerance and acceptance number is written to a config file, pinned by a test and logged with a date **before** it is scored; fresh seeds are generated only after everything is frozen and committed and are scored **once**; detectors and analysis code never import the truth store (an import test enforces it); a result that misses its line is reported as missed; every figure is labelled an upper bound.

## Morning intelligence in short

Collect (Apify, GDELT, EIA, price providers) -> trust tier, commentary rule, injection flag -> Claude tagging of new articles -> Serper corroboration -> sentiment -> brief -> claim-level evaluation -> publish or flag for review. All spend is in the scheduler process and recorded per run; the dashboard is read-only and binds to `127.0.0.1`. The full README of the news pipeline (design table, architecture, costs, limitations) is kept in [`docs/README_NEWS_PIPELINE.md`](docs/README_NEWS_PIPELINE.md); design notes in [`docs/REFERENCE.md`](docs/REFERENCE.md); operator guide in [`USER_GUIDE.md`](USER_GUIDE.md).

## Try it

**Without keys (frozen demo):**

```powershell
pip install -r demo_app/requirements.txt
streamlit run demo_app/streamlit_app.py
```

**Run it yourself (own keys, own spend):**

```powershell
git clone https://github.com/SergeGit74/Oil-Gas-Dashboard.git
cd Oil-Gas-Dashboard
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt -c constraints.txt
copy .env.example .env          # fill in your keys
python -c "import storage"
python -m jobs.scheduler        # terminal 1
streamlit run app.py            # terminal 2
```

Deal Finance extras (tests, the refresh job): `pip install -r requirements-finance.txt -c constraints.txt`. Python 3.11.5 or newer (tested on 3.11).

## Known gaps

The full list is in [`docs/KNOWN_GAPS.md`](docs/KNOWN_GAPS.md): no OCR or scanned documents, no bank slips, no "Your book" brief section, nothing validated on a real ledger, the finance job never run under the real scheduler for days, Docker never built on the author's machine, the daily-delta fallback, item 4a switched off, the walk that closes in 3 of 32 worlds, duplicates below their line. The news side: no real Slack message or email was sent from this repo; LLM judgments are not validated against analysts.

## Repository map

```
app.py, pages/            dashboard: news, Research, Live report, Deal Finance (pages/3_Deal_Finance.py)
jobs/                     scheduler, collection, prices, evaluation, email, health, finance refresh job
deal_finance/             synthetic generator, quality, linkage, P&L, forecasting, anomaly, pipeline, evaluation
finance_source.py, finance_views/   data source choice and pure view functions for the Deal Finance page
scripts/                  snapshot builders, results file, page render, domain checks
tests/                    offline pytest suite (no network, no paid call)
docs/                     FINANCE_MODEL, MODEL_SELECTION, ANOMALY_DETECTION, FINANCE_SCHEDULER, FINANCE_DASHBOARD, DOMAIN_ASSUMPTIONS, KNOWN_GAPS, VERIFICATION_LOG
```

## Data sources and terms

EIA (free API), GDELT (free), the Apify actor `topsail/compliant-commodity-intel`, Serper, Anthropic, Voyage AI, Twelve Data or Yahoo quotes. Each source has its own terms; check them before reusing any data.

## How this was built

Built with AI-assisted development (Claude Code). Design decisions, methodology for ETL, reconciliation, anomaly detection, forecasting, review and testing are mine.

## License

Personal use only; not licensed for redistribution or commercial use. See [`LICENSE`](LICENSE). Provided as is, without a support commitment.

## Author

Serguei Preobrajenski, [https://www.linkedin.com/in/serguei-preobrajenski-2538975/](https://www.linkedin.com/in/serguei-preobrajenski-2538975/) This and other projects can be found on [https://github.com/SergeGit74](https://github.com/SergeGit74)

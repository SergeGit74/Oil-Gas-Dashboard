# Oil & Gas Morning Intelligence + Deal Finance (synthetic)

Two things in one repository, one dashboard:

1. **Morning intelligence (live code, real APIs):** a scheduler collects oil and gas news and prices, scores source trust, writes a morning brief only from verified articles and **checks the brief against its sources before publishing it**.
2. **Deal Finance (fully synthetic):** a package that cleans messy deal ledgers, links invoices, ERP postings, bank lines and trades, builds a deal P&L and a margin walk, forecasts cash-related series and flags anomalies. Everything here runs on an **invented** generator with known defects, so every result is an **upper bound** for a real ledger, not an estimate of one.

**Status: working draft.** Not financial, investment or trading advice. Demo: deal-finance-and-morning-brief.streamlit.app (frozen snapshot, read-only, no keys; Deal Finance data are synthetic). Walkthrough: [TODO: video URL].. Screenshots:  ![Morning Intelligence dashboard: market prices and EIA weekly data](docs/images/01_morning_intelligence_prices.png)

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

**Quick start (own keys, own spend):**

```powershell
git clone -b deal-finance https://github.com/SergeGit74/Oil-Gas-Dashboard.git
cd Oil-Gas-Dashboard
python -m venv venv
venv\Scripts\activate           # Windows (the only platform tested)
pip install -r requirements.txt -c constraints.txt
copy .env.example .env          # fill in your keys
python -c "import storage"
python -m jobs.scheduler        # terminal 1
streamlit run app.py            # terminal 2
```

Deal Finance extras (tests, the refresh job): `pip install -r requirements-finance.txt -c constraints.txt`. Python 3.11.5 or newer (tested on 3.11). Set FINANCE_ENABLED=true in .env to run the refresh in the scheduler.

## Run it yourself

### Four ways to run it

| Way | What you get | Keys | Cost |
|---|---|---|---|
| Hosted demo (URL not published yet) | frozen snapshot, read-only | none | none |
| Clone + demo mode (`streamlit run demo_app/streamlit_app.py`, sets `DEMO_MODE`) | the same snapshot, locally | none | none |
| Full live, `SCHEDULER_MODE=deployment` | one news run a day, no price polling | yes | your API spend |
| Full live, `SCHEDULER_MODE=local` (default) | news every 20 minutes, prices every 5 minutes in trading hours (longer if a provider quota requires it), brief 05:30 Asia/Dubai | yes | your API spend, higher |

In both live modes, Deal Finance (still synthetic) is switched on with `FINANCE_ENABLED=true`.

### Setup

Python 3.11.5 or newer (tested on 3.11).

```bash
python -m venv venv
source venv/Scripts/activate          # Git Bash on Windows
# .\venv\Scripts\Activate.ps1         # PowerShell
pip install -r requirements.txt -c constraints.txt
pip install -r requirements-finance.txt -c constraints.txt    # finance extras only
python -c "import storage"                                    # base check, creates the database
python -c "import duckdb, statsmodels, sklearn, mlflow"       # finance extras check
```

UNVERIFIED: that `constraints.txt` resolves cleanly together with the finance extras in a new environment.

### Settings in `.env`

Start from `.env.example`. Names only; never commit the file.

| Name | Used for | Default |
|---|---|---|
| `ANTHROPIC_API_KEY` | tagging, brief, evaluation (both live modes) | empty |
| `ANTHROPIC_WORKSPACE_ID` | only if the Anthropic key is organization-scoped | empty |
| `VOYAGE_API_KEY` | embeddings | empty |
| `EIA_API_KEY` | EIA data | empty |
| `SERPER_API_KEY` | corroboration search | empty |
| `APIFY_TOKEN` | news collection | empty |
| `SCHEDULER_MODE` | `local` or `deployment` | `local` |
| `DEPLOY_RUN_HOURS` | run hours; applies in deployment mode only | `6` |
| `DESK_TIMEZONE` | the desk's day and times | `Asia/Dubai` |
| `SCHEDULER_TZ` | time zone of the schedule | `DESK_TIMEZONE` |
| `FINANCE_ENABLED` | turns the finance refresh job on | `false` |
| `FINANCE_MIN_FREE_MB` | skip the finance run below this free memory (Windows) | `0` (off) |
| `FINANCE_REFRESH_TIMEOUT_MIN` | kill the finance run after this many minutes | `20` |
| `DAILY_COST_BUDGET_USD` | alert after a day exceeds it (local mode only) | `10` |
| `TWELVE_DATA_API_KEY`, `ENABLE_YAHOO_FALLBACK`, `PRICE_PROVIDERS` | optional price sources (local mode) | empty, `false`, `twelvedata,yahoo,eia` |
| `SLACK_WEBHOOK_URL` | optional alerts | empty |
| `EMAIL_ENABLED`, `EMAIL_TO`, `EMAIL_FROM`, `EMAIL_OWNER`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD` | optional brief e-mail | off |
| `DEMO_MODE` | **do not set for live runs**: everything becomes read-only and jobs refuse | off |

**There is no hard spending cap in the code.** Set limits at Anthropic, Serper, Apify and Voyage yourself.

### Start

```bash
python -m jobs.scheduler                        # terminal 1
streamlit run app.py --server.headless true     # terminal 2, then open http://127.0.0.1:8501
python -m jobs.run_finance_refresh              # optional: one finance refresh by hand (no API calls)
```

### Time, cost and memory

| Item | Value | Basis |
|---|---|---|
| Finance refresh, first run on a new machine | 836 s (of which 373 s built 119 days of history) | MEASURED 15 Dec 2026, author's Windows PC, other work running |
| Finance refresh, a later day | 471 s to the gate (batch 31 s, 1 new day) | MEASURED 16 Dec 2026, same PC |
| Finance refresh, 30-day replay | median 262 s (152 to 357) | MEASURED on the dev machine, log row 61 |
| Finance timeout | 20 minutes | setting |
| Full quality stage against its 480 s "auto" line | 234 s (15 Dec), 206 s (16 Dec) | MEASURED; above the line, daily-delta mode returns |
| News run, deployment mode | 103 s | MEASURED 15 Dec 2026, one run |
| News cycles, local mode | 112 s for the first (it included the brief), 26 to 35 s for the next five | MEASURED 16 Dec 2026, partial day |
| Cost, one deployment run | 0.129 USD (Claude 0.126, Serper 0.003, Apify 0.0002) | MEASURED 15 Dec 2026 |
| Cost, local mode | 0.223 USD over six cycles; 0.008 to 0.145 per cycle (the highest included the brief) | MEASURED 16 Dec 2026, partial day (about 1 h 40 min) |
| Cost, a full local day | cycles with new articles cost a few cents each, plus the brief with its check (about 0.07 USD per the docs) | NOT MEASURED |
| Cost, finance side | 0 (synthetic data, no network) | by design |
| Memory, finance child | peak 489 MB | MEASURED, 30-day replay, log row 61 |
| Memory, scheduler + dashboard + Chroma together | unknown | NOT MEASURED |

The author's PC has run low on memory before. `FINANCE_MIN_FREE_MB=1500` was the author's choice and is not tuned. Do not overlap heavy jobs.

### Check that it worked

- Dashboard header: recent "Last collection" and today's "Brief generated".
- Cost panel: a run with a cost.
- Deal Finance caption: "live: latest published run" (not "frozen snapshot").
- `outputs/finance/runs/<run_id>/manifest.json`: status `published`.
- The finance job publishes once per desk day. On 16 Dec 2026, with 20-minute ticks, it ran once (run `R20261216T131152`, claim attempts 1, no second run folder over the later ticks).

### Stop, and what not to do

- Press Ctrl+C in both terminals. If a finance run is in progress, wait for it to finish.
- Do not use Docker for this: it was never built or run on the author's machine.
- Do not set `DEMO_MODE` for live runs.
- Do not run two schedulers.
- Do not commit `.env`, `dashboard_store.db` or `outputs/`.

**Known quirks:** deployment mode does not poll prices, so a brief generated after a long deployment-mode gap compares today's prices with stale ones under "What changed since yesterday". The 16 Dec 2026 brief showed this (Brent 95.4 to 83.37).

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

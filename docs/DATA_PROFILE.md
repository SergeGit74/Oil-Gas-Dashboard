# Data profile: the six sample files (Phase 0)

Aggregate information only. The files are synthetic (owner-confirmed) and live in the folder named by
`FINANCE_SOURCE_DATA_DIR` (resolved through `config.get`; currently the relative path `Data`, so it depends on the
working directory: Phase 1 should resolve it against the project root). The folder is excluded from git
(`.git/info/exclude`) and was only read. Profiled 2026-12-08 with pandas 3.0.6, every column read as text first.

Window of every file: 2026-07-23 to 2026-09-22 (trade dates end 2026-09-21). All dates parse as ISO `YYYY-MM-DD`;
terminal `event_time` is `YYYY-MM-DD HH:MM:SS`. No mixed date formats and no non-standard id formats were found.

## Files

| File | Rows | Grain observed | Key columns |
|---|---|---|---|
| 01 CTRM/ETRM trades | 142 | deal line; `trade_id` is a **deal id** (21 values incl. blank, 3 to 12 lines each) | `trade_id`, `trade_date`, `trade_type`, `commodity`, `counterparty`, `quantity_mt`, `price_usd_mt`, `pricing_basis/start/end`, `incoterm`, `laytime_hours`, `status` |
| 02 ERP entries | 150 | one posting (`document_no` unique) | `document_no`, `deal_id`, `gl_account`, `cost_center`, `vendor_customer`, `currency`, `amount`, `dr_cr`, `period`, `description` |
| 03 invoices | 139 | invoice line; `invoice_no` repeats for 2 lines at most (4 blank) | `invoice_no`, `invoice_line`, `vendor`, `deal_id`, `service`, `quantity`, `unit`, `rate`, `amount_usd`, `contract_rate`, `payment_status` |
| 04 bank | 125 | one bank movement (`bank_txn_id` unique) | `bank_txn_id`, `account`, `currency`, `debit_credit`, `amount`, `counterparty`, `reference`, `deal_id` |
| 05 terminal events | 145 | one event; `voyage_id` is **unique per row** (no voyage grouping) | `voyage_id`, `deal_id`, `terminal`, `vessel`, `event`, `quantity_mt`, `laytime_allowed_hr`, `actual_operation_hr`, `status` |
| 06 price feeds | 155 | (date, benchmark, product, curve month) | `timestamp`, `benchmark`, `product`, `price_usd_bbl_or_mt`, `unit`, `source`, `assessment_type`, `curve_month`, `quality_flag` |

Referential coverage: the 20 deal ids `DL-1001..DL-1020` are the same set in all of trades, ERP, invoices, bank (18 blank)
and terminal events; no id appears in one file and not in the trades.

Vocabularies: commodities 4 (Fuel Oil 180, Naphtha, Jet A1, Diesel 10ppm); trade types 4 (Physical Purchase 56, Physical
Sale 44, Paper Hedge 22, Freight 20); pricing basis 4; incoterms FOB/CIF/DAP; 4 trading counterparties; 5 invoice
vendors; 6 GL accounts; 3 currencies (USD, EUR, AED); 4 terminals; 6 vessels; 8 terminal event types; 6 benchmarks.

## Defects found (confirmed or extended against brief section 8)

| File | Finding (counts) |
|---|---|
| 01 | 4 blank ids; 2 exact duplicate rows; `pricing_end` < `pricing_start` in 64, blank in 5; 3 quantities > 1e7 mt (scaled); 14 rows with basis `Open` but status Confirmed/Settled; Paper Hedge and Freight rows carry mt quantities and a commodity like physical trades |
| 02 | `period` differs from posting month in 98; 3 negative amounts; 3 `-REV` documents; 4 amounts under 1,000 in absolute value; EUR 30 and AED 23 rows with no FX rate anywhere in the data; D/C flags split both ways within every GL account |
| 03 | 4 blank `invoice_no`; 4 duplicate rows (same 4 numbers); 2 negative amounts; amount differs from quantity x rate by more than 1% in 136 of 139 (median ratio 1.13); rate differs from `contract_rate` by more than 20% in 84; units LS/MT/DAY occur for every service (no service uses one unit) |
| 04 | 18 blank `deal_id`; 3 blank references; 70 rows where the account currency (`USD-OPER` etc.) differs from the line currency; 2 amounts above 1e8 (scaled); references are generic (`INV settlement`, `Deal settlement`, `FX conversion`, `Transfer`, `Interest`), none carries an invoice number |
| 05 | 5 blank event times; 2 negative operation hours; 5 quantities above 1e7 (scaled); 72 events with operation hours above allowed laytime; 9 `Corrected` and 27 `Provisional` rows, no link to what they supersede; times are on a coarse grid (many at 00:00 or 12:00) |
| 06 | 9 repeated (date, benchmark, product) keys; **the USD/BBL and USD/MT medians are about equal (645 vs 656), so the unit label changes but the values do not: converting by a density factor would give nonsense**; 5 values above 1e4 (scaled); 3 benchmark `UNKNOWN`; 7 `MISSING` quality flags; every benchmark is quoted for every product (Brent for Jet A1, Dubai for Naphtha, ...), so pairs are random; `Internal snapshot` is marked `Official` in 25 of 35 rows |

Weekly pattern: trade counts by weekday (Mon..Sun) 20, 21, 28, 27, 19, 13, 14: weekend about half of a weekday.

## Realism and gaps relative to the lifecycle in brief section 4.2

The data is **row-wise plausible but not a coherent world**: magnitudes are credible (quantities median about 40,000 mt,
prices 457 to 763 USD/mt, rates 4 to 31) and ids are tidy, but the files are not tied together.

- No contract table or counterparty master; `contract_rate` on the invoice is the only contract term, and nothing links a
  trade line to a lot, cargo or voyage. Terminal quantities, vessels and laytime are independent of the trade lines
  (not tested cell by cell; the structure, with one voyage per row and random vessels, shows no linkage).
- No provisional/final invoice pairs, no `supersedes`, no late invoices, no payment terms or due dates, no claims
  lifecycle, no partial or combined payments, no related-party flag, no allocation of shared costs, no FX table.
- Bank-to-invoice linkage exists only through a `deal_id` that is blank for 18 rows; the amounts do not tie.
- Prices are not a time series per benchmark (random benchmark/product pairs), so no pricing-period average can be
  computed from them.
- Absent in the samples and required of the generator: misspelt and variant names, identifier variants and look-alike
  characters, corrupted-but-plausible ids, mixed date and number formats, near duplicates, and PDF/image scans.

## Sensitive-content scan

Regex scan over every cell for e-mail addresses, URLs, IBAN-like strings, password/token/key words: no match. Digit runs of
9 or more characters occur only in numeric amounts. Names: counterparties and vendors (Meridian Commodities, Atlas
Petroleum, Gulf Trading Co, Northstar Energy, Ocean Freight LLC, Port Services Ltd, Gulf Inspection) are generic and may
coincide with real firms I cannot rule out; terminals use real place names (Fujairah, Ras Tanura, Jebel Ali, Singapore);
`Platts`, `Argus` and `ICE` are real price-reporting and exchange names used as benchmark sources. Nothing indicates real
company data or personal data.

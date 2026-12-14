# ruff: noqa: E501
"""All fixed page wording in one place. SYNTHETIC DATA ONLY. Rule (a test greps the rendered text of every tab): the words below are never used."""

BANNED = ("fraud", "confirmed", "error found")
SYNTH = "Everything on this page is SYNTHETIC: invented counterparties, vendors and amounts. Every figure is an upper bound on what a real ledger would give."
CANDIDATE = "An anomaly is an investigation candidate, not a finding."
WITHHELD = "{n} postings withheld: suspected x1000 slip (R1); some slips may be undetected."
STATUS_DEFINITION = (
    "Each component of the walk gets one of three labels, decided only from rows that exist in this run (never from the truth, which the dashboard cannot see): "
    "'supported by a document of the right kind' (an invoice or ERP row of that kind exists on the deal; for price, a later trade version with a different price), "
    "'no supporting document found' (the component is not zero but no such row exists, or only a trade estimate), "
    "'not checkable on this data' (the component is zero and no row of that kind exists). A label is NOT a statement that the amount is right."
)
BRIDGE_VS_CLOSES = (
    "Two different statements are kept apart. 'The bridge adds up (residual X USD/t)' is arithmetic on THIS run: the steps sum to the change between the booked and the final netback. "
    "'The walk closes' is reserved for the evaluation on synthetic worlds: the residual is within 0.25 USD/t AND every step matches the clean world, which can only be known where the truth is known. "
    "This page never says that a step is right; it says whether a document of the right kind exists for it."
)
RULE_TEXT = {
    "link.L1": "link: trade lot to voyage (terminal event)",
    "link.L3": "link: invoice line to ERP posting",
    "link.L4": "link: bank line to ERP posting",
    "link.L6": "link: invoice settlement to trade",
    "names.master": "replace a name variant by its master name",
    "names.review": "name variant too close to several master names: queued for review",
    "names.not_in_master": "name not in the master list: kept as written and flagged",
    "std.date": "standardise a date",
    "std.number": "standardise a number",
    "std.id": "standardise an identifier",
    "std.id_format": "standardise the format of an identifier",
    "std.text": "standardise text (case, spacing)",
    "ids.group": "repair or derive an id by group vote",
    "ids.missing": "fill a missing id",
    "ids.no_donor": "missing id with no donor record found: flagged",
    "ids.tie": "tie between several candidate ids: flagged",
    "ids.possible_duplicate": "possible duplicate by id: flagged for review",
    "ids.review": "id proposal queued for review",
    "deals.profile": "derive a deal id from the deal's profile",
    "deals.link": "derive a deal id from a linked record",
    "deals.link_conflict": "linked records disagree on the deal id: flagged",
    "deals.conflict": "conflicting deal evidence: flagged",
    "deals.deferred": "deal decision deferred until more data arrives: flagged",
    "deals.unresolved": "no deal id could be resolved: flagged",
    "lines.deal": "repair or derive a deal id from the line's linked rows",
    "lines.scale": "repair or flag a value about 1000 times its line's level",
    "lines.relink": "re-link a trade row to its line (line key)",
    "dedupe.exact": "exact duplicate row: kept, marked, not used",
    "dedupe.near": "near-duplicate row: kept, marked, not used",
    "rule.scale": "value about 1000 times its group's usual level (scale slip)",
    "rule.sign": "negative quantity, price or amount",
    "rule.period": "ERP period set to the month of the posting date",
    "rule.unit_invoice": "invoice unit label corrected to the service's usual unit",
    "rule.unit_price": "price unit label corrected to the benchmark's unit",
    "rule.benchmark": "unknown benchmark read from the product",
    "rule.precision": "round a number to its usual decimal places",
    "rule.window": "pricing window start and end swapped back",
    "rule.snapshot": "an internal snapshot cannot be an official assessment: label set to Unverified",
    "rule.quality_flag": "quality flag cannot be recovered from the data: flagged",
    "rule.negative_hours": "negative operation hours: flagged",
    "rule.blank_time": "blank event time: flagged",
    "rule.account_ccy": "bank account and currency disagree: repaired or flagged",
}
UNKNOWN_RULE = "see docs/FINANCE_MODEL.md"
LOOKALIKES = (
    "Look-alike vendor and counterparty names (for example Cobalt Strait Shipping and Cobalt Straits Shipping, Fenwick Harbour Oil and Fenwick Harbor Oil, "
    "Merrow Harbour Agency and Merrow Harbor Agency, Corvane Port Agency and Corvane Shipping Agency) are DISTINCT entities by design: the generator's vocabulary deliberately "
    "contains pairs that differ by one letter or one word, as hard cases for the name matcher (deal_finance/config/vocabulary.yaml). They are not merged."
)
NOT_BUILT = "Not built: OCR and scanned documents, bank slips, a 'Your book' brief section, any write-back from the dashboard."
LIMITS = [
    "The cleaning was developed and scored on synthetic damage only; real ledgers will behave differently.",
    "R4 (wrong deal) precision is limited by damaged deal ids in the cleaned data; R6 (duplicates) recall missed its 0.80 line (22 of 29).",
    "Item 4a (ERP accrual pairing by content) stays off: its false pairs were 2.8% against a 2% line.",
    "Accuracy of the amount series is bounded by data damage; the forecast makes no claim of value.",
    "A daily refresh is provisional until the weekly full rebuild; the daily-delta fallback can leave duplicated one-to-one links.",
    "The default run uses the synthetic market walk, not real market data.",
]

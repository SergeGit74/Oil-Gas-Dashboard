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
NOT_BUILT = "Not built: OCR and scanned documents, bank slips, a 'Your book' brief section, any write-back from the dashboard."
LIMITS = [
    "The cleaning was developed and scored on synthetic damage only; real ledgers will behave differently.",
    "R4 (wrong deal) precision is limited by damaged deal ids in the cleaned data; R6 (duplicates) recall missed its 0.80 line (22 of 29).",
    "Item 4a (ERP accrual pairing by content) stays off: its false pairs were 2.8% against a 2% line.",
    "Accuracy of the amount series is bounded by data damage; the forecast makes no claim of value.",
    "A daily refresh is provisional until the weekly full rebuild; the daily-delta fallback can leave duplicated one-to-one links.",
    "The default run uses the synthetic market walk, not real market data.",
]

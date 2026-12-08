"""Data contracts for the six source systems (the layout of the sample files).

Column types are logical: "text", "date", "timestamp", "float", "int". Raw files are read as text first and typed
in the standardisation step, so a bad value is a finding and not a load failure.

Grain notes: in the samples `trade_id` is a deal-level id that repeats across lines, so it is not a line key; a
line-level surrogate key is created in standardisation (Phase 2B). Likewise `voyage_id` is unique per event row.
"""
from __future__ import annotations

from dataclasses import dataclass

# Added to every fact table. valid_date: when it applies in the business; recorded_at: when the system learned it.
META_COLUMNS = (
    "source_system", "source_id", "source_filename", "ingestion_timestamp", "is_synthetic", "valid_date", "recorded_at",
)


@dataclass(frozen=True)
class SourceContract:
    name: str
    filename_pattern: str          # regex that must fully match one word of the file name (case-insensitive)
    columns: tuple                 # ((column, logical type), ...) in file order
    grain: str
    key_columns: tuple             # columns that identify a row in the sample; () when the sample has no reliable key
    valid_date_column: str         # the business date used for valid_date
    optional_columns: tuple = ()   # columns the generator adds that the sample files lack (a header without them is fine)

    @property
    def column_names(self) -> tuple:
        return tuple(c for c, _ in self.columns)


SOURCE_CONTRACTS = {
    c.name: c
    for c in (
        SourceContract(
            "ctrm_etrm_trades", r"ctrm|etrm|trades?",
            (("trade_id", "text"), ("deal_id", "text"), ("trade_date", "date"), ("trade_type", "text"), ("commodity", "text"),
             ("counterparty", "text"), ("quantity_mt", "float"), ("price_usd_mt", "float"), ("pricing_basis", "text"),
             ("pricing_start", "date"), ("pricing_end", "date"), ("incoterm", "text"), ("laytime_hours", "int"),
             ("status", "text")),
            "one row per trade line; trade_id is a deal-level id that repeats, so a line surrogate key is needed",
            (), "trade_date", ("deal_id",)),
        SourceContract(
            "erp_accounting", r"erp|accounting",
            (("posting_date", "date"), ("document_no", "text"), ("deal_id", "text"), ("gl_account", "text"),
             ("cost_center", "text"), ("vendor_customer", "text"), ("currency", "text"), ("amount", "float"),
             ("dr_cr", "text"), ("period", "text"), ("description", "text")),
            "one row per accounting posting", ("document_no",), "posting_date"),
        SourceContract(
            "invoice_settlement", r"invoices?",
            (("invoice_date", "date"), ("invoice_no", "text"), ("vendor", "text"), ("deal_id", "text"),
             ("invoice_line", "int"), ("service", "text"), ("quantity", "float"), ("unit", "text"), ("rate", "float"),
             ("amount_usd", "float"), ("contract_rate", "float"), ("payment_status", "text")),
            "one row per invoice line (invoice_no + invoice_line, when both are present)", (), "invoice_date"),
        SourceContract(
            "bank_statements", r"bank",
            (("value_date", "date"), ("bank_txn_id", "text"), ("account", "text"), ("currency", "text"),
             ("debit_credit", "text"), ("amount", "float"), ("counterparty", "text"), ("reference", "text"),
             ("deal_id", "text")),
            "one row per bank movement", ("bank_txn_id",), "value_date"),
        SourceContract(
            "terminal_events", r"terminals?",
            (("event_time", "timestamp"), ("terminal", "text"), ("vessel", "text"), ("voyage_id", "text"),
             ("deal_id", "text"), ("event", "text"), ("quantity_mt", "float"), ("laytime_allowed_hr", "int"),
             ("actual_operation_hr", "float"), ("status", "text")),
            "one row per terminal event; voyage_id is unique per row in the samples (no voyage grouping)",
            (), "event_time"),
        SourceContract(
            "price_feeds", r"prices?",
            (("timestamp", "date"), ("benchmark", "text"), ("product", "text"), ("price_usd_bbl_or_mt", "float"),
             ("currency", "text"), ("unit", "text"), ("source", "text"), ("assessment_type", "text"),
             ("curve_month", "text"), ("quality_flag", "text")),
            "one row per (timestamp, benchmark, product, curve_month) assessment", (), "timestamp"),
    )
}

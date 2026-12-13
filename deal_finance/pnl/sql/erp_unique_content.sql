-- One row per document number AND content as of ? (item 4a): a repeated number with different content is two postings; only a true repeat (same content) keeps its latest recorded row.
SELECT * EXCLUDE (rn) FROM (
  SELECT e.*, row_number() OVER (PARTITION BY document_no, deal_id, description, gl_account, currency, dr_cr, posting_date, round(amount, 2) ORDER BY recorded_at DESC, source_id DESC) AS rn
  FROM erp e WHERE dq_use AND recorded_at <= ?
) WHERE rn = 1

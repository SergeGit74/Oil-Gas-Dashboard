SELECT * EXCLUDE (rn) FROM (
  SELECT i.*, row_number() OVER (PARTITION BY deal_id, service, invoice_line, invoice_date ORDER BY recorded_at ASC, source_id ASC) AS rn
  FROM invoices i WHERE dq_use AND recorded_at <= ?
) WHERE rn = 1

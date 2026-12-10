-- The latest version of every invoice line as of ?. The key does not use invoice_no (it can be blank or damaged): deal, service, line, date (not the vendor: an unresolved name variant on one version split a line in two, log row 36).
SELECT * EXCLUDE (rn) FROM (
  SELECT i.*, row_number() OVER (PARTITION BY deal_id, service, invoice_line, invoice_date ORDER BY recorded_at DESC, source_id DESC) AS rn
  FROM invoices i WHERE dq_use AND recorded_at <= ?
) WHERE rn = 1

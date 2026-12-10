-- The FIRST recorded version of every trade line as of ?  (the entry view: what was known when the line first appeared).
SELECT * EXCLUDE (rn) FROM (
  SELECT t.*, row_number() OVER (PARTITION BY trade_line_key ORDER BY recorded_at ASC, status_rank ASC, source_id ASC) AS rn
  FROM trades t WHERE dq_use AND recorded_at <= ?
) WHERE rn = 1

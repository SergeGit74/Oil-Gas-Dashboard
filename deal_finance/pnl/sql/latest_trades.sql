-- The latest recorded version of every trade line as of ?  (recorded_at <= T). Ties: higher status rank, then the later source id.
SELECT * EXCLUDE (rn) FROM (
  SELECT t.*, row_number() OVER (PARTITION BY trade_line_key ORDER BY recorded_at DESC, status_rank DESC, source_id DESC) AS rn
  FROM trades t WHERE dq_use AND recorded_at <= ?
) WHERE rn = 1

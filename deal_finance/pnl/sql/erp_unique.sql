-- One row per document number as of ? (a number the data repeats keeps its latest recorded row; the count dropped is reported by the caller).
SELECT * EXCLUDE (rn) FROM (
  SELECT e.*, row_number() OVER (PARTITION BY document_no ORDER BY recorded_at DESC, source_id DESC) AS rn
  FROM erp e WHERE dq_use AND recorded_at <= ?
) WHERE rn = 1

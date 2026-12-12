SELECT
  b.batch_id,
  b.row_count,
  (SELECT COUNT(DISTINCT r.row_key) FROM raw.rejects AS r WHERE r.batch_id = b.batch_id) AS reject_count,
  CURRENT_TIMESTAMP() AS validated_at
FROM raw.batch AS b
WHERE b.batch_id NOT IN (SELECT batch_id FROM raw.batch_validation)

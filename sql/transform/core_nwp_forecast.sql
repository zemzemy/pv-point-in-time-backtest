-- core.nwp_forecast (WRITE_TRUNCATE): validated batches only, rejected rows removed.
SELECT
  n.location_id,
  n.issue_time,
  n.valid_time,
  n.variable,
  n.value,
  n.available_at,
  n.availability_basis,
  n.batch_id
FROM raw.nwp_forecast AS n
INNER JOIN raw.batch_validation AS v
  ON n.batch_id = v.batch_id
LEFT JOIN (
  SELECT DISTINCT batch_id, row_key FROM raw.rejects WHERE source_table = 'raw.nwp_forecast'
) AS r
  ON n.batch_id = r.batch_id
  AND r.row_key = CONCAT(
    n.location_id, '|', n.variable, '|',
    FORMAT_TIMESTAMP('%Y-%m-%dT%H:%M:%SZ', n.issue_time), '|',
    FORMAT_TIMESTAMP('%Y-%m-%dT%H:%M:%SZ', n.valid_time)
  )
WHERE r.row_key IS NULL

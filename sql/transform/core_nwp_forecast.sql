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
-- Two copies of a run fetched before issue time + modelled lag count from the same instant.
-- Only the later fetch can ever be the answer to "what did we know at T", so the earlier copy
-- stays in raw and is left out here.
QUALIFY ROW_NUMBER() OVER (
  PARTITION BY n.location_id, n.issue_time, n.valid_time, n.variable, n.available_at
  ORDER BY n.fetched_at DESC, n.batch_id DESC
) = 1

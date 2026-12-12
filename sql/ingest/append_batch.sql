SELECT
  s.batch_id,
  s.feed,
  s.kind,
  s.logical_name,
  s.url,
  s.payload_sha256,
  s.status,
  s.issue_time,
  s.row_count,
  s.fetched_at,
  CURRENT_TIMESTAMP() AS ingested_at
FROM staging.batch AS s
WHERE s.batch_id NOT IN (SELECT batch_id FROM raw.batch)

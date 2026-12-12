-- One row per (bad row, rule). Appended to raw.rejects; core tables anti-join on it.
WITH candidate AS (
  SELECT
    n.*,
    CONCAT(
      n.location_id, '|', n.variable, '|',
      FORMAT_TIMESTAMP('%Y-%m-%dT%H:%M:%SZ', n.issue_time), '|',
      FORMAT_TIMESTAMP('%Y-%m-%dT%H:%M:%SZ', n.valid_time)
    ) AS row_key,
    v.min_value,
    v.max_value,
    v.variable IS NOT NULL AS variable_known,
    l.location_id IS NOT NULL AS location_known,
    r.horizon_hours
  FROM raw.nwp_forecast AS n
  LEFT JOIN ref.variable AS v ON n.variable = v.variable
  LEFT JOIN ref.location AS l ON n.location_id = l.location_id
  LEFT JOIN ref.run_schedule AS r ON EXTRACT(HOUR FROM n.issue_time) = r.run_hour_utc
  WHERE n.batch_id NOT IN (SELECT batch_id FROM raw.batch_validation)
)

SELECT batch_id, 'raw.nwp_forecast' AS source_table, row_key, 'null_value' AS rule,
  CAST(NULL AS STRING) AS detail, CURRENT_TIMESTAMP() AS rejected_at
FROM candidate WHERE value IS NULL
UNION ALL
SELECT batch_id, 'raw.nwp_forecast', row_key, 'out_of_physical_bounds',
  CONCAT(CAST(value AS STRING), ' not in [', CAST(min_value AS STRING), ', ', CAST(max_value AS STRING), ']'),
  CURRENT_TIMESTAMP()
FROM candidate WHERE value < min_value OR value > max_value
UNION ALL
SELECT batch_id, 'raw.nwp_forecast', row_key, 'unknown_variable_or_location', CAST(NULL AS STRING), CURRENT_TIMESTAMP()
FROM candidate WHERE NOT variable_known OR NOT location_known
UNION ALL
SELECT batch_id, 'raw.nwp_forecast', row_key, 'valid_time_not_after_issue_time', CAST(NULL AS STRING), CURRENT_TIMESTAMP()
FROM candidate WHERE valid_time <= issue_time
UNION ALL
SELECT batch_id, 'raw.nwp_forecast', row_key, 'beyond_run_horizon', CAST(NULL AS STRING), CURRENT_TIMESTAMP()
FROM candidate
WHERE horizon_hours IS NULL OR valid_time > TIMESTAMP_ADD(issue_time, INTERVAL horizon_hours HOUR)
UNION ALL
-- A run cannot be fetched before it is initialised; if it claims to be, the clock or the
-- parser is wrong and the row must not reach an as-of join.
SELECT batch_id, 'raw.nwp_forecast', row_key, 'issued_after_fetch', CAST(NULL AS STRING), CURRENT_TIMESTAMP()
FROM candidate WHERE issue_time > fetched_at

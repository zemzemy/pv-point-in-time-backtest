WITH candidate AS (
  SELECT
    a.*,
    CONCAT(a.area, '|', FORMAT_TIMESTAMP('%Y-%m-%dT%H:%M:%SZ', a.slot_start)) AS row_key,
    b_solar.min_value AS solar_min,
    b_solar.max_value AS solar_max,
    b_curt.max_value AS curtail_max
  FROM raw.area_actual AS a
  LEFT JOIN ref.actual_bound AS b_solar ON b_solar.measure = 'solar_mw'
  LEFT JOIN ref.actual_bound AS b_curt ON b_curt.measure = 'solar_curtailed_mw'
  WHERE a.batch_id NOT IN (SELECT batch_id FROM raw.batch_validation)
)

SELECT batch_id, 'raw.area_actual' AS source_table, row_key, 'null_solar' AS rule,
  CAST(NULL AS STRING) AS detail, CURRENT_TIMESTAMP() AS rejected_at
FROM candidate WHERE solar_mw IS NULL
UNION ALL
SELECT batch_id, 'raw.area_actual', row_key, 'solar_out_of_physical_bounds',
  CONCAT(CAST(solar_mw AS STRING), ' not in [', CAST(solar_min AS STRING), ', ', CAST(solar_max AS STRING), ']'),
  CURRENT_TIMESTAMP()
FROM candidate WHERE solar_mw < solar_min OR solar_mw > solar_max
UNION ALL
SELECT batch_id, 'raw.area_actual', row_key, 'curtailment_out_of_physical_bounds',
  CAST(solar_curtailed_mw AS STRING), CURRENT_TIMESTAMP()
FROM candidate WHERE solar_curtailed_mw < 0 OR solar_curtailed_mw > curtail_max
UNION ALL
SELECT batch_id, 'raw.area_actual', row_key, 'slot_not_on_30_minute_grid', CAST(NULL AS STRING), CURRENT_TIMESTAMP()
FROM candidate WHERE MOD(EXTRACT(MINUTE FROM slot_start), 30) != 0 OR EXTRACT(SECOND FROM slot_start) != 0
UNION ALL
-- An "actual" for a slot that had not finished when the file was fetched is not an actual.
SELECT batch_id, 'raw.area_actual', row_key, 'slot_ends_after_fetch', CAST(NULL AS STRING), CURRENT_TIMESTAMP()
FROM candidate WHERE TIMESTAMP_ADD(slot_start, INTERVAL 30 MINUTE) > fetched_at

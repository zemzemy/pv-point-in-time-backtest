-- Completeness grid: issue_time x valid_time x variable x location, per scheduled run.
--   present  = cell is in core
--   rejected = cell arrived but was quarantined
--   missing  = cell never arrived although its run did  -> the pipeline fails fast on these
-- A whole run that never arrived is lateness, not corruption: it is reported here and handled
-- by the gate fallback, because failing the pipeline at 09:59 is not a forecast.
WITH expected_run AS (
  SELECT
    TIMESTAMP_ADD(TIMESTAMP(c.calendar_date), INTERVAL s.run_hour_utc HOUR) AS issue_time,
    s.horizon_hours
  FROM ref.calendar_day AS c
  CROSS JOIN ref.run_schedule AS s
  WHERE c.calendar_date BETWEEN @first_issue_date AND @last_issue_date
),

run_batch AS (
  SELECT issue_time, status
  FROM raw.batch
  WHERE feed = 'nwp_jma_msm'
  QUALIFY ROW_NUMBER() OVER (PARTITION BY issue_time ORDER BY fetched_at DESC) = 1
),

run_status AS (
  SELECT
    e.issue_time,
    e.horizon_hours,
    COALESCE(b.status, 'never_fetched') AS run_status
  FROM expected_run AS e
  LEFT JOIN run_batch AS b ON e.issue_time = b.issue_time
),

expected_cell AS (
  SELECT
    r.issue_time,
    TIMESTAMP_ADD(r.issue_time, INTERVAL h.lead_hour HOUR) AS valid_time,
    v.variable,
    l.location_id
  FROM run_status AS r
  INNER JOIN ref.lead_hour AS h ON h.lead_hour <= r.horizon_hours
  CROSS JOIN ref.variable AS v
  CROSS JOIN ref.location AS l
  WHERE r.run_status = 'landed'
),

raw_cell AS (
  SELECT DISTINCT issue_time, valid_time, variable, location_id FROM raw.nwp_forecast
),

core_cell AS (
  SELECT DISTINCT issue_time, valid_time, variable, location_id FROM core.nwp_forecast
),

cell AS (
  SELECT
    e.issue_time,
    CASE
      WHEN c.issue_time IS NOT NULL THEN 'present'
      WHEN w.issue_time IS NOT NULL THEN 'rejected'
      ELSE 'missing'
    END AS cell_status
  FROM expected_cell AS e
  LEFT JOIN core_cell AS c
    ON e.issue_time = c.issue_time AND e.valid_time = c.valid_time
    AND e.variable = c.variable AND e.location_id = c.location_id
  LEFT JOIN raw_cell AS w
    ON e.issue_time = w.issue_time AND e.valid_time = w.valid_time
    AND e.variable = w.variable AND e.location_id = w.location_id
)

SELECT
  r.issue_time,
  r.run_status,
  COUNT(c.cell_status) AS expected_cells,
  -- COALESCE because a run with no expected cells is an all-NULL group: BigQuery's COUNTIF
  -- returns 0 there, DuckDB's returns NULL (found by tests/test_bigquery_parity.py).
  COALESCE(COUNTIF(c.cell_status = 'present'), 0) AS present_cells,
  COALESCE(COUNTIF(c.cell_status = 'rejected'), 0) AS rejected_cells,
  COALESCE(COUNTIF(c.cell_status = 'missing'), 0) AS missing_cells
FROM run_status AS r
LEFT JOIN cell AS c ON r.issue_time = c.issue_time
GROUP BY r.issue_time, r.run_status
ORDER BY r.issue_time

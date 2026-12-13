-- Size of the archive, for the labels on the pipeline diagram.
SELECT
  (SELECT COUNT(*) FROM raw.batch) AS batches,
  (SELECT COUNT(*) FROM raw.nwp_forecast) AS raw_forecast_rows,
  (SELECT COUNT(*) FROM raw.area_actual) AS raw_actual_rows,
  (SELECT COUNT(*) FROM raw.rejects) AS rejected_rows,
  (SELECT COUNT(DISTINCT issue_time) FROM core.nwp_forecast) AS forecast_runs,
  (SELECT COUNT(DISTINCT slot_start) FROM core.area_actual) AS actual_slots

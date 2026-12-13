-- Forecast runs issued in a window, each with the time it first became usable in this archive
-- (and the last time, when the same run was fetched again).
-- For drawing only: which run a gate used is asked of core.asof_features, never worked out here.
SELECT
  issue_time,
  MIN(available_at) AS available_at,
  MAX(available_at) AS last_available_at,
  MIN(availability_basis) AS availability_basis,
  COUNT(*) AS cells
FROM core.nwp_forecast
WHERE issue_time BETWEEN @first_issue AND @last_issue
GROUP BY issue_time
ORDER BY issue_time

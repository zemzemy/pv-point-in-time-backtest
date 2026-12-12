-- Is the model allowed to serve this delivery day, judged only on what was available at the gate?
SELECT
  delivery_date,
  MIN(decision_ts) AS decision_ts,
  COUNT(*) AS slots,
  COUNTIF(nwp_complete) AS slots_with_complete_nwp,
  COUNTIF(nwp_complete) = COUNT(*) AS model_ready,
  MAX(nwp_issue_time) AS freshest_run_used
FROM core.asof_features(@first_delivery_date, @last_delivery_date, @clock)
GROUP BY delivery_date
ORDER BY delivery_date

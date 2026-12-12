-- Every feature row carries the newest timestamp of anything that went into it. This counts
-- the rows where that is later than the decision: the answer has to be zero on every run.
SELECT
  COUNT(*) AS slot_rows,
  COALESCE(COUNTIF(feature_asof_max > decision_ts), 0) AS newer_than_decision
FROM core.asof_features(@first_delivery_date, @last_delivery_date, @clock)

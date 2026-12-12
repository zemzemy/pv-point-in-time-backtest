-- The most recent forecast written for one delivery day: which rung of the chain served each slot.
SELECT
  run_id,
  served_by,
  COUNT(*) AS slots,
  MAX(prediction_mw) AS peak_mw
FROM serving.prediction
WHERE STARTS_WITH(run_id, @run_prefix)
GROUP BY run_id, served_by
QUALIFY run_id = MAX(run_id) OVER ()
ORDER BY served_by

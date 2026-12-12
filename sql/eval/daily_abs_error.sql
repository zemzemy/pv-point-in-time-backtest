-- Absolute error per model, JST delivery day and hour of day, against potential output, as a
-- share of capacity. Kept per hour so the caller can keep the sun-up hours the headline metric
-- uses. The day is the unit a paired bootstrap resamples: slots inside one day share their
-- weather, so they are not independent draws.
SELECT
  p.model_name,
  CAST(TIMESTAMP_ADD(p.slot_start, INTERVAL 9 HOUR) AS DATE) AS delivery_date,
  EXTRACT(HOUR FROM TIMESTAMP_ADD(p.slot_start, INTERVAL 9 HOUR)) AS hour_jst,
  COUNT(*) AS slots,
  SUM(ABS(p.prediction_mw - l.solar_potential_mw))
  / (SELECT capacity_mw FROM ref.capacity ORDER BY as_of_date DESC LIMIT 1) AS abs_error_share_sum
FROM serving.prediction AS p
INNER JOIN core.labels_asof(@label_cutoff) AS l
  ON p.slot_start = l.slot_start
WHERE p.run_id = @run_id
GROUP BY model_name, delivery_date, hour_jst
ORDER BY model_name, delivery_date, hour_jst

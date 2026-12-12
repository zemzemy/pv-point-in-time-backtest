-- One row per (prediction, slot) joined to the label known at report time.
SELECT
  p.run_id,
  p.clock,
  p.model_name,
  p.served_by,
  p.decision_ts,
  p.slot_start,
  EXTRACT(HOUR FROM TIMESTAMP_ADD(p.slot_start, INTERVAL 9 HOUR)) AS hour_jst,
  CAST(FLOOR(TIMESTAMP_DIFF(p.slot_start, p.decision_ts, MINUTE) / 60.0) AS INT64) AS lead_hour,
  p.prediction_mw,
  l.solar_mw AS metered_mw,
  l.solar_curtailed_mw,
  l.solar_potential_mw AS label_mw,
  l.is_curtailed,
  p.prediction_mw - l.solar_potential_mw AS error_mw
FROM serving.prediction AS p
INNER JOIN core.labels_asof(@label_cutoff) AS l
  ON p.slot_start = l.slot_start
WHERE p.run_id = @run_id

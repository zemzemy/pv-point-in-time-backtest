-- Capacity-normalised error per model, per decision lead hour and hour of day. Never rolled up
-- to daily or monthly energy: day-ahead bids are per slot, and errors that cancel over a day
-- still cost imbalance in every slot.
--
-- Two views of every slot-hour, because curtailment is not a rounding error in this area:
--   *_metered   : curtailed slots masked out, scored against metered output
--   *_potential : all slots, scored against metered + curtailed output (what the weather gave)
-- The masked view drops exactly the sunniest low-demand slots, so it flatters every model.
WITH scored AS (
  SELECT
    p.model_name,
    EXTRACT(HOUR FROM TIMESTAMP_ADD(p.slot_start, INTERVAL 9 HOUR)) AS hour_jst,
    CAST(FLOOR(TIMESTAMP_DIFF(p.slot_start, p.decision_ts, MINUTE) / 60.0) AS INT64) AS lead_hour,
    p.served_by,
    l.is_curtailed,
    l.solar_potential_mw AS label_mw,
    p.prediction_mw - l.solar_potential_mw AS error_mw,
    (SELECT capacity_mw FROM ref.capacity ORDER BY as_of_date DESC LIMIT 1) AS capacity_mw
  FROM serving.prediction AS p
  INNER JOIN core.labels_asof(@label_cutoff) AS l
    ON p.slot_start = l.slot_start
  WHERE p.run_id = @run_id
)

SELECT
  model_name,
  lead_hour,
  hour_jst,
  COUNT(*) AS all_slots,
  COUNTIF(NOT is_curtailed) AS scored_slots,
  COUNTIF(is_curtailed) AS masked_curtailed_slots,
  COUNTIF(served_by != 'model' AND model_name NOT IN ('persistence', 'climatology')) AS fallback_slots,
  AVG(label_mw) / MAX(capacity_mw) AS mean_label_share,
  AVG(IF(NOT is_curtailed, ABS(error_mw), NULL)) / MAX(capacity_mw) AS nmae_metered,
  SQRT(AVG(IF(NOT is_curtailed, error_mw * error_mw, NULL))) / MAX(capacity_mw) AS nrmse_metered,
  AVG(IF(NOT is_curtailed, error_mw, NULL)) / MAX(capacity_mw) AS nbias_metered,
  AVG(ABS(error_mw)) / MAX(capacity_mw) AS nmae_potential,
  SQRT(AVG(error_mw * error_mw)) / MAX(capacity_mw) AS nrmse_potential,
  AVG(error_mw) / MAX(capacity_mw) AS nbias_potential
FROM scored
GROUP BY model_name, lead_hour, hour_jst
ORDER BY model_name, lead_hour, hour_jst

-- Every stored prediction of one backtest run, as written at the time.
SELECT
  model_name,
  slot_start,
  prediction_mw,
  served_by
FROM serving.prediction
WHERE run_id = @run_id
ORDER BY model_name, slot_start

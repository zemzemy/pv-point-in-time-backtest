-- Absolute error per slot, valued at the area day-ahead price of that slot.
-- This is a proxy for what a miss costs, not a settlement: the real charge is the imbalance
-- price minus the spot price, and imbalance prices are not ingested here.
WITH scored AS (
  SELECT
    p.model_name,
    p.slot_start,
    ABS(p.prediction_mw - l.solar_potential_mw) AS abs_error_mw,
    (SELECT capacity_mw FROM ref.capacity ORDER BY as_of_date DESC LIMIT 1) AS capacity_mw
  FROM serving.prediction AS p
  INNER JOIN core.labels_asof(@label_cutoff) AS l
    ON p.slot_start = l.slot_start
  WHERE p.run_id = @run_id
)

SELECT
  s.model_name,
  COUNT(*) AS slots,
  COUNT(m.slot_start) AS priced_slots,
  AVG(m.area_price_jpy_per_kwh) AS mean_price_jpy_per_kwh,
  -- MW x 0.5 h = MWh, x 1000 = kWh, x JPY/kWh = JPY. Whole yen per slot, summed as integers,
  -- so the total does not depend on the order a parallel engine adds floats in.
  SUM(CAST(ROUND(s.abs_error_mw * 0.5 * 1000 * m.area_price_jpy_per_kwh) AS INT64)) AS error_value_jpy,
  SUM(s.abs_error_mw * m.area_price_jpy_per_kwh)
  / (SUM(m.area_price_jpy_per_kwh) * MAX(s.capacity_mw)) AS nmae_price_weighted,
  AVG(IF(m.slot_start IS NOT NULL, s.abs_error_mw, NULL)) / MAX(s.capacity_mw) AS nmae_unweighted
FROM scored AS s
LEFT JOIN core.market_price AS m
  ON s.slot_start = m.slot_start AND m.area = @area
GROUP BY s.model_name
ORDER BY s.model_name

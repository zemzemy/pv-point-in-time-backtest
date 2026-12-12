-- Latest downloaded copy of each slot's day-ahead price. Prices are used to weight errors in
-- evaluation only; they are never a feature, so they need no as-of rule.
SELECT
  area,
  slot_start,
  area_price_jpy_per_kwh,
  system_price_jpy_per_kwh,
  fetched_at
FROM raw.market_price
WHERE area_price_jpy_per_kwh IS NOT NULL
  AND area_price_jpy_per_kwh >= 0
QUALIFY ROW_NUMBER() OVER (PARTITION BY area, slot_start ORDER BY fetched_at DESC, batch_id DESC) = 1

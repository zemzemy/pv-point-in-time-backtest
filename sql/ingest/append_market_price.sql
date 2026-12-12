-- Append-only and idempotent: a price file that is already archived is not appended twice.
SELECT
  s.batch_id,
  s.area,
  s.slot_start,
  s.area_price_jpy_per_kwh,
  s.system_price_jpy_per_kwh,
  s.url,
  s.fetched_at,
  CURRENT_TIMESTAMP() AS ingested_at
FROM staging.market_price AS s
WHERE s.batch_id NOT IN (SELECT DISTINCT batch_id FROM raw.market_price)

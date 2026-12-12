-- Appended to raw.area_actual (WRITE_APPEND). The TSO revises past values silently and keeps
-- no history, so a later copy of a slot is a new version known only from the moment we fetched
-- it. Only the first copy of an old slot, fetched during the initial download, may take the
-- modelled publication time.
WITH first_seen AS (
  SELECT
    area,
    slot_start,
    MIN(fetched_at) AS first_fetched_at
  FROM (
    SELECT area, slot_start, fetched_at FROM staging.area_actual
    UNION ALL
    SELECT area, slot_start, fetched_at FROM raw.area_actual
  )
  GROUP BY area, slot_start
)

SELECT
  s.batch_id,
  s.area,
  s.slot_start,
  s.demand_mw,
  s.solar_mw,
  s.solar_curtailed_mw,
  s.wind_mw,
  s.wind_curtailed_mw,
  CASE
    -- Published before this archive existed and fetched in the initial download: modelled as
    -- slot end + the measured lag. A first copy fetched after the backfill was not in the
    -- archive at the gates in between, so it falls through to its fetch time.
    WHEN s.fetched_at <= f.first_fetched_at
      AND TIMESTAMP_ADD(s.slot_start, INTERVAL 30 + m.modelled_lag_minutes MINUTE) < m.live_since
      AND s.fetched_at <= m.backfill_until
      THEN TIMESTAMP_ADD(s.slot_start, INTERVAL 30 + m.modelled_lag_minutes MINUTE)
    -- The archive was running, or this is a later copy: known from the moment we fetched it,
    -- but never earlier than the backfill rule, so the live gate knows the same slots that
    -- history knew at the same clock time. fetched_at keeps the observation.
    ELSE GREATEST(s.fetched_at, TIMESTAMP_ADD(s.slot_start, INTERVAL 30 + m.modelled_lag_minutes MINUTE))
  END AS known_at,
  CASE
    WHEN s.fetched_at > f.first_fetched_at THEN 'observed_refetch'
    WHEN TIMESTAMP_ADD(s.slot_start, INTERVAL 30 + m.modelled_lag_minutes MINUTE) < m.live_since
      AND s.fetched_at <= m.backfill_until THEN 'modelled'
    WHEN s.fetched_at < TIMESTAMP_ADD(s.slot_start, INTERVAL 30 + m.modelled_lag_minutes MINUTE)
      THEN 'observed_floored'
    ELSE 'observed'
  END AS knowledge_basis,
  s.source_kind,
  s.source_file,
  s.fetched_at,
  CURRENT_TIMESTAMP() AS ingested_at
FROM staging.area_actual AS s
INNER JOIN ref.availability_model AS m
  ON m.feed = 'actual_tohoku'
INNER JOIN first_seen AS f
  ON s.area = f.area AND s.slot_start = f.slot_start
WHERE s.batch_id NOT IN (SELECT DISTINCT batch_id FROM raw.area_actual)

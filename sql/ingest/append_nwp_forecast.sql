-- Appended to raw.nwp_forecast (WRITE_APPEND). available_at is stamped once, here, and never
-- recomputed: changing the latency model later must not rewrite what past decisions could see.
-- History and live operation share one rule: issue time + modelled lag is the earliest a run
-- can count, and a fetch later than that counts from the fetch.
WITH first_seen AS (
  SELECT
    issue_time,
    MIN(fetched_at) AS first_fetched_at
  FROM (
    SELECT issue_time, fetched_at FROM staging.nwp_forecast
    UNION ALL
    SELECT issue_time, fetched_at FROM raw.nwp_forecast
  )
  GROUP BY issue_time
)

SELECT
  s.batch_id,
  s.source,
  s.model,
  s.location_id,
  s.issue_time,
  s.valid_time,
  s.variable,
  s.value,
  CASE
    -- The run was already out before this archive existed (backfill): our fetch time says
    -- nothing about history, so use the measured provider lag plus margin. Only for the first
    -- copy, fetched in the initial download: an old run first fetched later was not in the
    -- archive at the gates in between.
    WHEN s.fetched_at <= f.first_fetched_at
      AND TIMESTAMP_ADD(s.issue_time, INTERVAL m.modelled_lag_minutes MINUTE) < m.live_since
      AND s.fetched_at <= m.backfill_until
      THEN TIMESTAMP_ADD(s.issue_time, INTERVAL m.modelled_lag_minutes MINUTE)
    -- The archive was running: the row is known from the moment we fetched it, however late
    -- that was. Guessing "it was probably published earlier" is how a late fetch leaks.
    -- The same holds for a second copy of a run we already hold (provider reprocessing): it is
    -- new information from its own fetch. (Found by tests/test_replay_parity.py: back-dating a
    -- re-fetch changed past features.)
    -- But never earlier than the backfill rule. A fetch can beat issue time + lag; if it
    -- counted from the fetch, the live gate could serve a run that history never serves and
    -- the model would get lead times it was not trained on. fetched_at keeps the observation.
    ELSE GREATEST(s.fetched_at, TIMESTAMP_ADD(s.issue_time, INTERVAL m.modelled_lag_minutes MINUTE))
  END AS available_at,
  CASE
    WHEN s.fetched_at > f.first_fetched_at THEN 'observed_refetch'
    WHEN TIMESTAMP_ADD(s.issue_time, INTERVAL m.modelled_lag_minutes MINUTE) < m.live_since
      AND s.fetched_at <= m.backfill_until THEN 'modelled'
    WHEN s.fetched_at < TIMESTAMP_ADD(s.issue_time, INTERVAL m.modelled_lag_minutes MINUTE) THEN 'observed_floored'
    ELSE 'observed'
  END AS availability_basis,
  s.fetched_at,
  CURRENT_TIMESTAMP() AS ingested_at
FROM staging.nwp_forecast AS s
INNER JOIN ref.availability_model AS m
  ON m.feed = 'nwp_jma_msm'
INNER JOIN first_seen AS f
  ON s.issue_time = f.issue_time
-- Idempotent: re-running the load for a batch that already landed appends nothing.
WHERE s.batch_id NOT IN (SELECT DISTINCT batch_id FROM raw.nwp_forecast)

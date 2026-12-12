-- core.asof_features(p_first_delivery_date DATE, p_last_delivery_date DATE, p_clock STRING)
--
-- The single as-of join. Training, backtest and inference all read features through this
-- function, so "what was knowable at the gate" is defined once, in SQL, and nowhere else.
--
-- Invariant (asserted by tests on every row): feature_asof_max <= decision_ts.
WITH slot AS (
  SELECT
    c.calendar_date AS delivery_date,
    s.slot_index,
    -- JST is UTC+9 with no daylight saving, so delivery day D starts at D 00:00 UTC minus 9 h.
    TIMESTAMP_ADD(
      TIMESTAMP_SUB(TIMESTAMP(c.calendar_date), INTERVAL 9 HOUR),
      INTERVAL s.slot_index * 30 MINUTE
    ) AS slot_start
  FROM ref.calendar_day AS c
  CROSS JOIN ref.delivery_slot AS s
  WHERE c.calendar_date BETWEEN p_first_delivery_date AND p_last_delivery_date
),

decision AS (
  SELECT
    delivery_date,
    slot_index,
    slot_start,
    CASE p_clock
      -- JEPX spot bids close 10:00 JST on D-1 = 01:00 UTC on D-1 = D 00:00 UTC minus 23 h.
      WHEN 'day_ahead' THEN TIMESTAMP_SUB(TIMESTAMP(delivery_date), INTERVAL 23 HOUR)
      -- JEPX intraday closes one hour before the delivery slot starts.
      WHEN 'intraday' THEN TIMESTAMP_SUB(slot_start, INTERVAL 60 MINUTE)
    END AS decision_ts
  FROM slot
),

nwp_asof AS (
  SELECT
    d.decision_ts,
    d.slot_start,
    f.location_id,
    f.variable,
    f.value,
    f.issue_time,
    f.available_at
  FROM decision AS d
  INNER JOIN core.nwp_forecast AS f
    -- Radiation stamped HH:00 is the mean of the preceding hour, so it describes the two slots
    -- starting HH-1:00 and HH-1:30. Cloud, temperature and wind are instantaneous values at
    -- HH:00, read here as the end-of-hour state for the same two slots. Both slots get the same
    -- value: the model is told the truth about NWP resolution instead of an interpolated
    -- half-hour that never existed.
    ON f.valid_time = TIMESTAMP_ADD(TIMESTAMP_TRUNC(d.slot_start, HOUR), INTERVAL 1 HOUR)
    AND f.available_at <= d.decision_ts
    -- A run older than 30 h is treated as missing: serving it silently would hide a feed outage.
    AND f.issue_time >= TIMESTAMP_SUB(d.decision_ts, INTERVAL 30 HOUR)
  QUALIFY ROW_NUMBER() OVER (
    PARTITION BY d.decision_ts, d.slot_start, f.location_id, f.variable
    ORDER BY f.issue_time DESC, f.available_at DESC, f.batch_id DESC
  ) = 1
),

nwp_wide AS (
  SELECT
    decision_ts,
    slot_start,
    -- Means are summed as scaled integers, not floats. A parallel engine adds rows in whatever
    -- order they arrive and float addition is not associative, so AVG() over the same rows can
    -- differ in the last bit between two runs. That is enough to move a tree split and change a
    -- forecast by tens of MW (measured), which would break replay. Integer sums have one answer.
    SUM(CAST(ROUND(IF(variable = 'shortwave_radiation', value, NULL) * 10000) AS INT64))
    / (10000.0 * NULLIF(COUNT(IF(variable = 'shortwave_radiation', value, NULL)), 0)) AS ghi_mean,
    MIN(IF(variable = 'shortwave_radiation', value, NULL)) AS ghi_min,
    MAX(IF(variable = 'shortwave_radiation', value, NULL)) AS ghi_max,
    MAX(IF(variable = 'shortwave_radiation' AND location_id = 'aomori', value, NULL)) AS ghi_aomori,
    MAX(IF(variable = 'shortwave_radiation' AND location_id = 'morioka', value, NULL)) AS ghi_morioka,
    MAX(IF(variable = 'shortwave_radiation' AND location_id = 'sendai', value, NULL)) AS ghi_sendai,
    MAX(IF(variable = 'shortwave_radiation' AND location_id = 'akita', value, NULL)) AS ghi_akita,
    MAX(IF(variable = 'shortwave_radiation' AND location_id = 'yamagata', value, NULL)) AS ghi_yamagata,
    MAX(IF(variable = 'shortwave_radiation' AND location_id = 'fukushima', value, NULL)) AS ghi_fukushima,
    MAX(IF(variable = 'shortwave_radiation' AND location_id = 'niigata', value, NULL)) AS ghi_niigata,
    SUM(CAST(ROUND(IF(variable = 'cloud_cover', value, NULL) * 10000) AS INT64))
    / (10000.0 * NULLIF(COUNT(IF(variable = 'cloud_cover', value, NULL)), 0)) AS cloud_mean,
    SUM(CAST(ROUND(IF(variable = 'temperature_2m', value, NULL) * 10000) AS INT64))
    / (10000.0 * NULLIF(COUNT(IF(variable = 'temperature_2m', value, NULL)), 0)) AS temp_mean,
    SUM(CAST(ROUND(IF(variable = 'wind_speed_10m', value, NULL) * 10000) AS INT64))
    / (10000.0 * NULLIF(COUNT(IF(variable = 'wind_speed_10m', value, NULL)), 0)) AS wind_mean,
    MAX(issue_time) AS nwp_issue_time,
    MAX(available_at) AS nwp_available_at,
    COUNT(*) AS nwp_cells
  FROM nwp_asof
  GROUP BY decision_ts, slot_start
),

-- Same slot on earlier days, each in the latest version known at the gate.
actual_asof AS (
  SELECT
    d.decision_ts,
    d.slot_start,
    a.slot_start AS past_slot_start,
    a.solar_potential_mw,
    a.known_at
  FROM decision AS d
  CROSS JOIN ref.lag_day AS g
  INNER JOIN core.area_actual AS a
    ON a.slot_start = TIMESTAMP_SUB(d.slot_start, INTERVAL g.lag_days * 24 HOUR)
    AND a.known_at <= d.decision_ts
  QUALIFY ROW_NUMBER() OVER (
    PARTITION BY d.decision_ts, d.slot_start, a.slot_start
    -- batch_id breaks ties: two files landed in the same second must resolve the same way
    -- on every run and on both engines.
    ORDER BY a.known_at DESC, a.batch_id DESC
  ) = 1
),

actual_ranked AS (
  SELECT
    *,
    ROW_NUMBER() OVER (PARTITION BY decision_ts, slot_start ORDER BY past_slot_start DESC) AS recency
  FROM actual_asof
),

lag_features AS (
  SELECT
    decision_ts,
    slot_start,
    -- Persistence is "the most recent same slot already published", not "yesterday": at a
    -- 10:00 gate yesterday-relative-to-delivery is still today, and most of it has not happened.
    MAX(IF(recency = 1, solar_potential_mw, NULL)) AS persistence_mw,
    MAX(IF(recency = 1, TIMESTAMP_DIFF(slot_start, past_slot_start, HOUR), NULL)) AS persistence_age_hours,
    SUM(CAST(ROUND(IF(recency <= 7, solar_potential_mw, NULL) * 10000) AS INT64))
    / (10000.0 * NULLIF(COUNT(IF(recency <= 7, solar_potential_mw, NULL)), 0)) AS same_slot_mean_7_mw,
    MAX(known_at) AS actual_known_at
  FROM actual_ranked
  GROUP BY decision_ts, slot_start
),

-- Climatology from earlier years only, and only versions known at the gate. Averaging the
-- whole dataset would put the test period's own weather into the baseline.
climatology_asof AS (
  SELECT
    d.decision_ts,
    d.slot_start,
    a.slot_start AS past_slot_start,
    a.solar_potential_mw,
    a.known_at
  FROM decision AS d
  CROSS JOIN ref.climatology_offset AS o
  INNER JOIN core.area_actual AS a
    ON a.slot_start = TIMESTAMP_SUB(d.slot_start, INTERVAL o.offset_days * 24 HOUR)
    AND a.known_at <= d.decision_ts
  QUALIFY ROW_NUMBER() OVER (
    PARTITION BY d.decision_ts, d.slot_start, a.slot_start
    -- batch_id breaks ties: two files landed in the same second must resolve the same way
    -- on every run and on both engines.
    ORDER BY a.known_at DESC, a.batch_id DESC
  ) = 1
),

climatology AS (
  SELECT
    decision_ts,
    slot_start,
    SUM(CAST(ROUND(solar_potential_mw * 10000) AS INT64))
    / (10000.0 * NULLIF(COUNT(solar_potential_mw), 0)) AS climatology_mw,
    COUNT(*) AS climatology_days,
    MAX(known_at) AS climatology_known_at
  FROM climatology_asof
  GROUP BY decision_ts, slot_start
)

SELECT
  p_clock AS clock,
  d.delivery_date,
  d.slot_index,
  d.slot_start,
  d.decision_ts,
  TIMESTAMP_DIFF(d.slot_start, d.decision_ts, MINUTE) / 60.0 AS decision_lead_hours,
  TIMESTAMP_DIFF(d.slot_start, n.nwp_issue_time, MINUTE) / 60.0 AS nwp_lead_hours,
  n.ghi_mean,
  n.ghi_min,
  n.ghi_max,
  n.ghi_aomori,
  n.ghi_morioka,
  n.ghi_sendai,
  n.ghi_akita,
  n.ghi_yamagata,
  n.ghi_fukushima,
  n.ghi_niigata,
  n.cloud_mean,
  n.temp_mean,
  n.wind_mean,
  l.persistence_mw,
  l.persistence_age_hours,
  l.same_slot_mean_7_mw,
  c.climatology_mw,
  c.climatology_days,
  n.nwp_issue_time,
  COALESCE(n.nwp_cells, 0) AS nwp_cells,
  COALESCE(n.nwp_cells, 0) = (SELECT COUNT(*) FROM ref.location) * (SELECT COUNT(*) FROM ref.variable) AS nwp_complete,
  -- Audit column: the newest piece of information behind this row.
  GREATEST(
    COALESCE(n.nwp_available_at, TIMESTAMP '1970-01-01 00:00:00+00'),
    COALESCE(l.actual_known_at, TIMESTAMP '1970-01-01 00:00:00+00'),
    COALESCE(c.climatology_known_at, TIMESTAMP '1970-01-01 00:00:00+00')
  ) AS feature_asof_max
FROM decision AS d
LEFT JOIN nwp_wide AS n
  ON d.decision_ts = n.decision_ts AND d.slot_start = n.slot_start
LEFT JOIN lag_features AS l
  ON d.decision_ts = l.decision_ts AND d.slot_start = l.slot_start
LEFT JOIN climatology AS c
  ON d.decision_ts = c.decision_ts AND d.slot_start = c.slot_start

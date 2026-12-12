-- core.area_actual (WRITE_TRUNCATE): every validated version of every slot, with its known_at
-- (one version per known_at).
SELECT
  a.area,
  a.slot_start,
  -- The preliminary feed reports values like -3 MW at night (found in the Nov 2026 files).
  -- That is metering noise, not generation, so it is floored at zero rather than rejected;
  -- anything below the physical bound in ref.actual_bound is rejected upstream.
  GREATEST(a.solar_mw, 0) AS solar_mw,
  COALESCE(a.solar_curtailed_mw, 0) AS solar_curtailed_mw,
  GREATEST(a.solar_mw, 0) + COALESCE(a.solar_curtailed_mw, 0) AS solar_potential_mw,
  COALESCE(a.solar_curtailed_mw, 0) > 0 AS is_curtailed,
  a.demand_mw,
  a.wind_mw,
  a.known_at,
  a.knowledge_basis,
  a.batch_id
FROM raw.area_actual AS a
INNER JOIN raw.batch_validation AS v
  ON a.batch_id = v.batch_id
LEFT JOIN (
  SELECT DISTINCT batch_id, row_key FROM raw.rejects WHERE source_table = 'raw.area_actual'
) AS r
  ON a.batch_id = r.batch_id
  AND r.row_key = CONCAT(a.area, '|', FORMAT_TIMESTAMP('%Y-%m-%dT%H:%M:%SZ', a.slot_start))
WHERE r.row_key IS NULL
-- Two copies of a slot fetched before slot end + modelled lag count from the same instant.
-- Only the later fetch can ever be the answer, so the earlier copy stays in raw and is left
-- out here.
QUALIFY ROW_NUMBER() OVER (
  PARTITION BY a.area, a.slot_start, a.known_at
  ORDER BY a.fetched_at DESC, a.batch_id DESC
) = 1

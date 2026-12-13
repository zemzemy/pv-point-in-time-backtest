-- The published version of every slot in a window, as of a cutoff. The page calls it twice,
-- once with the gate and once with the report time, and draws the difference.
SELECT
  slot_start,
  solar_mw,
  solar_potential_mw,
  is_curtailed,
  known_at
FROM core.labels_asof(@label_cutoff)
WHERE slot_start BETWEEN @first_slot AND @last_slot
ORDER BY slot_start

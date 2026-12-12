-- core.labels_asof(p_label_cutoff TIMESTAMP)
--
-- Labels are bitemporal too. A model trained at time T may only learn from actuals published
-- by T, so the training set calls this with the training cutoff and the evaluation calls it
-- with the report time. The embargo is this predicate, not a hand-picked number of days in Python.
SELECT
  area,
  slot_start,
  solar_mw,
  solar_curtailed_mw,
  solar_potential_mw,
  is_curtailed,
  known_at,
  knowledge_basis
FROM core.area_actual
WHERE known_at <= p_label_cutoff
QUALIFY ROW_NUMBER() OVER (PARTITION BY area, slot_start ORDER BY known_at DESC, batch_id DESC) = 1

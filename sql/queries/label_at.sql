-- The published version of one slot at a cutoff. Used by tests and for spot checks.
SELECT
  slot_start,
  solar_mw,
  solar_potential_mw,
  known_at,
  knowledge_basis
FROM core.labels_asof(@label_cutoff)
WHERE slot_start = @slot_start

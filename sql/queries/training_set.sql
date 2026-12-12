-- Features as of each row's own gate, labels as of the training cutoff. Rows whose label was
-- not yet published at the cutoff drop out of the join: that is the embargo.
SELECT
  f.*,
  l.solar_potential_mw AS label_mw,
  l.is_curtailed AS label_is_curtailed,
  l.known_at AS label_known_at
FROM core.asof_features(@first_delivery_date, @last_delivery_date, @clock) AS f
INNER JOIN core.labels_asof(@label_cutoff) AS l
  ON f.slot_start = l.slot_start

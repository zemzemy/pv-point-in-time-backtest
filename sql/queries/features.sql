SELECT * FROM core.asof_features(@first_delivery_date, @last_delivery_date, @clock)
-- Ordered because the trainer subsamples rows by position: without a fixed order two runs on
-- identical data train different models, and a replay would not reproduce its own forecast.
ORDER BY slot_start

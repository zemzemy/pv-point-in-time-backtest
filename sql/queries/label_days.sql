-- Delivery days (JST) whose 48 slots all have a published actual at the cutoff.
SELECT
  CAST(TIMESTAMP_ADD(slot_start, INTERVAL 9 HOUR) AS DATE) AS delivery_date,
  COUNT(*) AS slots,
  COUNTIF(is_curtailed) AS curtailed_slots
FROM core.labels_asof(@label_cutoff)
GROUP BY delivery_date
HAVING COUNT(*) = 48
ORDER BY delivery_date

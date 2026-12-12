# Shadow evaluation: lightgbm_l1 (challenger) vs lightgbm (champion)

```
run_id day_ahead-20261212T061812Z-656da6 | engine duckdb | clock day_ahead
test: delivery days 2026-10-17 .. 2026-12-11, 8 walk-forward fold(s)
both models trained and scored on the same frames; slice fingerprint 9b6f3d32808be608
```

## Sun-up slot-hours

| model       |   scored_slots |   masked_curtailed_slots | nMAE_metered   | nRMSE_metered   | nBias_metered   |   all_slots | nMAE_potential   | nRMSE_potential   | nBias_potential   |
|:------------|---------------:|-------------------------:|:---------------|:----------------|:----------------|------------:|:-----------------|:------------------|:------------------|
| lightgbm    |           1185 |                       47 | 4.50%          | 6.55%           | 0.24%           |        1232 | 4.57%            | 6.60%             | -0.01%            |
| lightgbm_l1 |           1185 |                       47 | 4.33%          | 6.34%           | 0.28%           |        1232 | 4.38%            | 6.38%             | 0.06%             |
| persistence |           1185 |                       47 | 13.63%         | 20.17%          | 1.48%           |        1232 | 13.70%           | 20.20%            | 0.85%             |
| climatology |           1185 |                       47 | 9.07%          | 12.89%          | 1.74%           |        1232 | 9.59%            | 13.47%            | 0.82%             |

## Decision

**promote_challenger**: nMAE gain +4.1% with absolute bias change +0.05% of capacity.

Rule: promote only if nMAE (potential view) improves by at least 2% and absolute bias does not grow by more than 0.2% of capacity.

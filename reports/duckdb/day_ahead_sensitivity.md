# Sensitivity: day_ahead, walk-forward

```
run_id day_ahead-20261212T115728Z-d463d2 | engine duckdb | clock day_ahead
train: delivery days from 2026-05-14
test : delivery days 2026-10-17 .. 2026-12-11, 8 fold(s)
ladder and bootstrap: every model trained and scored on the same frames, slice fingerprint 9b6f3d32808be608
latency what-if: same delivery days; its second row changes the slices on purpose
errors per 30-minute slot as a share of 9,960 MW, sun-up hours 06:00 to 17:00 JST
```

## Feature ladder

| model | what it may see | nMAE (potential) | nRMSE (potential) | bias (potential) |
|:--|:--|--:|--:|--:|
| lightgbm_l1 | all 24 features, trained on absolute error (the challenger) | 4.38% | 6.38% | 0.06% |
| lightgbm_no_lags | without the 4 features built from past output | 4.46% | 6.51% | -0.20% |
| lightgbm | all 24 features (the published model) | 4.57% | 6.60% | -0.01% |
| lightgbm_irradiance | forecast irradiance and sun angle only (12 features) | 5.22% | 7.27% | -2.61% |
| lightgbm_ghi_mean | mean forecast irradiance only | 6.43% | 9.05% | -4.31% |
| linear_ghi_mean | a straight line on mean forecast irradiance | 6.61% | 9.39% | -4.71% |
| climatology | no forecast: the usual output for that slot | 9.59% | 13.47% | 0.82% |
| persistence | no forecast: the newest published day | 13.70% | 20.20% | 0.85% |

Straight line fitted in the last fold: 41 MW + 8.77 MW per W/m2 of mean forecast irradiance.

## Paired day bootstrap

| first minus second | mean difference (points of capacity) | 95% interval | days first is better | resamples first is better |
|:--|--:|:--|--:|--:|
| lightgbm_l1 minus lightgbm | -0.19 | -0.37 to -0.01 | 33 of 56 | 98.1% |
| lightgbm_no_lags minus lightgbm | -0.11 | -0.28 to +0.07 | 33 of 56 | 88.9% |
| lightgbm minus linear_ghi_mean | -2.04 | -3.09 to -0.97 | 36 of 56 | 100.0% |
| lightgbm minus climatology | -5.02 | -6.60 to -3.49 | 41 of 56 | 100.0% |

Each delivery day's mean absolute error is paired across the two models, and whole days are resampled with replacement 20,000 times (seed 7). A negative difference favours the first model.

## Latency what-if

| forecast run usable after | lightgbm nMAE (potential) | share of slots on the 21 UTC run | share of slots on the 18 UTC run | share of slots on the 12 UTC run | share of slots on the 00 UTC run | model-ready slots | median forecast lead, sun-up |
|:--|--:|--:|--:|--:|--:|--:|--:|
| 4 h 30 | 4.57% | 0.0% | 71.0% | 22.3% | 4.0% | 2616 of 2688 | 32.5 h |
| 3 h 30 | 4.68% | 84.4% | 0.0% | 12.1% | 2.9% | 2670 of 2688 | 29.5 h |

The first row is the archive as published: a backfilled run counts from issue time + 4 h 30. The second row restamps a scratch copy to issue time + 3 h 30 (1,362,816 rows moved) and reruns the same backtest on the same delivery days. Second row minus first, paired by day: +0.11 points of capacity, 95% interval -0.25 to +0.52.

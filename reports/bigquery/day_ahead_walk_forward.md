# Backtest: day_ahead, walk-forward

```
run_id day_ahead-20261212T070315Z-c56e13 | engine bigquery | clock day_ahead
train: delivery days from 2026-05-14, labels limited to those published at each fold's first gate
test : delivery days 2026-10-17 .. 2026-12-11 (56 days, 8 fold(s), training rows per fold 7458..9780)
capacity for normalisation: 9,960 MW | delivery days served by the fallback chain: 3
as-of audit: 0 of 10176 feature rows carry an input newer than their decision time
```

## Overall, sun-up slot-hours only

| model       |   scored_slots |   masked_curtailed_slots | nMAE_metered   | nRMSE_metered   | nBias_metered   |   all_slots | nMAE_potential   | nRMSE_potential   | nBias_potential   |
|:------------|---------------:|-------------------------:|:---------------|:----------------|:----------------|------------:|:-----------------|:------------------|:------------------|
| lightgbm    |           1185 |                       47 | 4.50%          | 6.55%           | 0.24%           |        1232 | 4.57%            | 6.60%             | -0.01%            |
| persistence |           1185 |                       47 | 13.63%         | 20.17%          | 1.48%           |        1232 | 13.70%           | 20.20%            | 0.85%             |
| climatology |           1185 |                       47 | 9.07%          | 12.89%          | 1.74%           |        1232 | 9.59%            | 13.47%            | 0.82%             |

## Overall, all 48 slots (night included, so every number is diluted)

| model       |   scored_slots |   masked_curtailed_slots | nMAE_metered   | nRMSE_metered   | nBias_metered   |   all_slots | nMAE_potential   | nRMSE_potential   | nBias_potential   |
|:------------|---------------:|-------------------------:|:---------------|:----------------|:----------------|------------:|:-----------------|:------------------|:------------------|
| lightgbm    |           2641 |                       47 | 2.02%          | 4.39%           | 0.10%           |        2688 | 2.10%            | 4.47%             | -0.01%            |
| persistence |           2641 |                       47 | 6.12%          | 13.51%          | 0.66%           |        2688 | 6.28%            | 13.67%            | 0.39%             |
| climatology |           2641 |                       47 | 4.07%          | 8.64%           | 0.78%           |        2688 | 4.40%            | 9.12%             | 0.37%             |

## Per slot, curtailed slots masked, scored against metered output

|   lead_hour |   hour_jst | nMAE_lightgbm   | nMAE_persistence   | nMAE_climatology   | nRMSE_lightgbm   | nBias_lightgbm   |   slots |   masked | skill_vs_persistence   |
|------------:|-----------:|:----------------|:-------------------|:-------------------|:-----------------|:-----------------|--------:|---------:|:-----------------------|
|          20 |          6 | 0.60%           | 1.02%              | 0.86%              | 0.92%            | -0.27%           |     112 |        0 | 41.14%                 |
|          21 |          7 | 2.69%           | 6.22%              | 5.28%              | 3.19%            | -0.50%           |     112 |        0 | 56.71%                 |
|          22 |          8 | 4.85%           | 12.64%             | 10.00%             | 6.01%            | -0.59%           |     106 |        6 | 61.64%                 |
|          23 |          9 | 6.68%           | 20.83%             | 13.61%             | 8.29%            | 0.05%            |     106 |        6 | 67.91%                 |
|          24 |         10 | 7.39%           | 25.09%             | 16.29%             | 9.41%            | 0.92%            |     103 |        9 | 70.53%                 |
|          25 |         11 | 7.25%           | 25.46%             | 16.76%             | 9.35%            | 1.52%            |     104 |        8 | 71.53%                 |
|          26 |         12 | 6.97%           | 24.04%             | 15.02%             | 9.07%            | 1.75%            |     102 |       10 | 71.01%                 |
|          27 |         13 | 6.37%           | 19.07%             | 12.02%             | 8.18%            | 0.86%            |     106 |        6 | 66.60%                 |
|          28 |         14 | 4.88%           | 13.08%             | 8.22%              | 5.85%            | -0.31%           |     110 |        2 | 62.73%                 |
|          29 |         15 | 2.42%           | 5.37%              | 3.52%              | 3.07%            | -0.47%           |     112 |        0 | 54.96%                 |
|          30 |         16 | 0.30%           | 0.47%              | 0.33%              | 0.50%            | -0.05%           |     112 |        0 | 36.94%                 |

## Per slot, all slots, scored against potential output (metered + curtailed)

|   lead_hour |   hour_jst | nMAE_lightgbm   | nMAE_persistence   | nMAE_climatology   | nRMSE_lightgbm   | nBias_lightgbm   |   slots | skill_vs_persistence   |
|------------:|-----------:|:----------------|:-------------------|:-------------------|:-----------------|:-----------------|--------:|:-----------------------|
|          20 |          6 | 0.60%           | 1.02%              | 0.86%              | 0.92%            | -0.27%           |     112 | 41.14%                 |
|          21 |          7 | 2.69%           | 6.22%              | 5.28%              | 3.19%            | -0.50%           |     112 | 56.71%                 |
|          22 |          8 | 4.90%           | 12.21%             | 10.50%             | 6.06%            | -0.87%           |     112 | 59.83%                 |
|          23 |          9 | 6.68%           | 20.64%             | 14.10%             | 8.30%            | -0.31%           |     112 | 67.64%                 |
|          24 |         10 | 7.36%           | 24.44%             | 16.84%             | 9.33%            | 0.28%            |     112 | 69.87%                 |
|          25 |         11 | 7.06%           | 24.98%             | 17.20%             | 9.14%            | 1.08%            |     112 | 71.73%                 |
|          26 |         12 | 6.84%           | 23.26%             | 15.80%             | 8.91%            | 1.10%            |     112 | 70.58%                 |
|          27 |         13 | 6.49%           | 19.05%             | 12.55%             | 8.26%            | 0.35%            |     112 | 65.93%                 |
|          28 |         14 | 4.89%           | 12.99%             | 8.49%              | 5.86%            | -0.41%           |     112 | 62.40%                 |
|          29 |         15 | 2.42%           | 5.37%              | 3.52%              | 3.07%            | -0.47%           |     112 | 54.96%                 |
|          30 |         16 | 0.30%           | 0.47%              | 0.33%              | 0.50%            | -0.05%           |     112 | 36.94%                 |

## Absolute error valued at the Tohoku area day-ahead price (all slots)

| model_name   |   slots |   priced_slots |   mean_price_jpy_per_kwh | nmae_price_weighted   | nmae_unweighted   |   error_value_million_jpy |
|:-------------|--------:|---------------:|-------------------------:|:----------------------|:------------------|--------------------------:|
| climatology  |    2688 |           2688 |                    26.56 | 3.57%                 | 4.4%              |                   12688.3 |
| lightgbm     |    2688 |           2688 |                    26.56 | 1.62%                 | 2.1%              |                    5760.7 |
| persistence  |    2688 |           2688 |                    26.56 | 5.05%                 | 6.28%             |                   17960.8 |

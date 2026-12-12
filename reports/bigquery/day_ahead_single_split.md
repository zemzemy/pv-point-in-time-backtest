# Backtest: day_ahead, single split

```
run_id day_ahead-20261212T070244Z-51f546 | engine bigquery | clock day_ahead
train: delivery days from 2026-05-14, labels limited to those published at each fold's first gate
test : delivery days 2026-10-17 .. 2026-12-11 (56 days, 1 fold(s), training rows per fold 7458..7458)
capacity for normalisation: 9,960 MW | delivery days served by the fallback chain: 3
as-of audit: 0 of 10176 feature rows carry an input newer than their decision time
```

## Overall, sun-up slot-hours only

| model       |   scored_slots |   masked_curtailed_slots | nMAE_metered   | nRMSE_metered   | nBias_metered   |   all_slots | nMAE_potential   | nRMSE_potential   | nBias_potential   |
|:------------|---------------:|-------------------------:|:---------------|:----------------|:----------------|------------:|:-----------------|:------------------|:------------------|
| lightgbm    |           1185 |                       47 | 4.70%          | 6.65%           | -0.60%          |        1232 | 4.77%            | 6.69%             | -0.82%            |
| persistence |           1185 |                       47 | 13.63%         | 20.17%          | 1.48%           |        1232 | 13.70%           | 20.20%            | 0.85%             |
| climatology |           1185 |                       47 | 9.07%          | 12.89%          | 1.74%           |        1232 | 9.59%            | 13.47%            | 0.82%             |

## Overall, all 48 slots (night included, so every number is diluted)

| model       |   scored_slots |   masked_curtailed_slots | nMAE_metered   | nRMSE_metered   | nBias_metered   |   all_slots | nMAE_potential   | nRMSE_potential   | nBias_potential   |
|:------------|---------------:|-------------------------:|:---------------|:----------------|:----------------|------------:|:-----------------|:------------------|:------------------|
| lightgbm    |           2641 |                       47 | 2.11%          | 4.45%           | -0.27%          |        2688 | 2.19%            | 4.53%             | -0.38%            |
| persistence |           2641 |                       47 | 6.12%          | 13.51%          | 0.66%           |        2688 | 6.28%            | 13.67%            | 0.39%             |
| climatology |           2641 |                       47 | 4.07%          | 8.64%           | 0.78%           |        2688 | 4.40%            | 9.12%             | 0.37%             |

## Per slot, curtailed slots masked, scored against metered output

|   lead_hour |   hour_jst | nMAE_lightgbm   | nMAE_persistence   | nMAE_climatology   | nRMSE_lightgbm   | nBias_lightgbm   |   slots |   masked | skill_vs_persistence   |
|------------:|-----------:|:----------------|:-------------------|:-------------------|:-----------------|:-----------------|--------:|---------:|:-----------------------|
|          20 |          6 | 0.59%           | 1.02%              | 0.86%              | 0.89%            | -0.20%           |     112 |        0 | 41.84%                 |
|          21 |          7 | 2.75%           | 6.22%              | 5.28%              | 3.29%            | -0.70%           |     112 |        0 | 55.71%                 |
|          22 |          8 | 5.02%           | 12.64%             | 10.00%             | 6.09%            | -1.34%           |     106 |        6 | 60.29%                 |
|          23 |          9 | 7.06%           | 20.83%             | 13.61%             | 8.46%            | -0.97%           |     106 |        6 | 66.09%                 |
|          24 |         10 | 8.04%           | 25.09%             | 16.29%             | 9.47%            | -0.59%           |     103 |        9 | 67.97%                 |
|          25 |         11 | 8.13%           | 25.46%             | 16.76%             | 10.07%           | -0.27%           |     104 |        8 | 68.09%                 |
|          26 |         12 | 7.54%           | 24.04%             | 15.02%             | 9.14%            | -0.10%           |     102 |       10 | 68.64%                 |
|          27 |         13 | 6.29%           | 19.07%             | 12.02%             | 7.83%            | -0.67%           |     106 |        6 | 67.01%                 |
|          28 |         14 | 4.69%           | 13.08%             | 8.22%              | 5.84%            | -1.15%           |     110 |        2 | 64.13%                 |
|          29 |         15 | 2.29%           | 5.37%              | 3.52%              | 2.94%            | -0.59%           |     112 |        0 | 57.34%                 |
|          30 |         16 | 0.32%           | 0.47%              | 0.33%              | 0.55%            | 0.00%            |     112 |        0 | 31.39%                 |

## Per slot, all slots, scored against potential output (metered + curtailed)

|   lead_hour |   hour_jst | nMAE_lightgbm   | nMAE_persistence   | nMAE_climatology   | nRMSE_lightgbm   | nBias_lightgbm   |   slots | skill_vs_persistence   |
|------------:|-----------:|:----------------|:-------------------|:-------------------|:-----------------|:-----------------|--------:|:-----------------------|
|          20 |          6 | 0.59%           | 1.02%              | 0.86%              | 0.89%            | -0.20%           |     112 | 41.84%                 |
|          21 |          7 | 2.75%           | 6.22%              | 5.28%              | 3.29%            | -0.70%           |     112 | 55.71%                 |
|          22 |          8 | 5.02%           | 12.21%             | 10.50%             | 6.06%            | -1.53%           |     112 | 58.92%                 |
|          23 |          9 | 6.97%           | 20.64%             | 14.10%             | 8.36%            | -1.21%           |     112 | 66.22%                 |
|          24 |         10 | 8.09%           | 24.44%             | 16.84%             | 9.52%            | -1.23%           |     112 | 66.92%                 |
|          25 |         11 | 7.95%           | 24.98%             | 17.20%             | 9.88%            | -0.66%           |     112 | 68.17%                 |
|          26 |         12 | 7.39%           | 23.26%             | 15.80%             | 8.96%            | -0.61%           |     112 | 68.24%                 |
|          27 |         13 | 6.38%           | 19.05%             | 12.55%             | 7.90%            | -1.07%           |     112 | 66.49%                 |
|          28 |         14 | 4.71%           | 12.99%             | 8.49%              | 5.85%            | -1.22%           |     112 | 63.79%                 |
|          29 |         15 | 2.29%           | 5.37%              | 3.52%              | 2.94%            | -0.59%           |     112 | 57.34%                 |
|          30 |         16 | 0.32%           | 0.47%              | 0.33%              | 0.55%            | 0.00%            |     112 | 31.39%                 |

## Absolute error valued at the Tohoku area day-ahead price (all slots)

| model_name   |   slots |   priced_slots |   mean_price_jpy_per_kwh | nmae_price_weighted   | nmae_unweighted   |   error_value_million_jpy |
|:-------------|--------:|---------------:|-------------------------:|:----------------------|:------------------|--------------------------:|
| climatology  |    2688 |           2688 |                    26.56 | 3.57%                 | 4.4%              |                   12688.3 |
| lightgbm     |    2688 |           2688 |                    26.56 | 1.62%                 | 2.19%             |                    5744.8 |
| persistence  |    2688 |           2688 |                    26.56 | 5.05%                 | 6.28%             |                   17960.8 |

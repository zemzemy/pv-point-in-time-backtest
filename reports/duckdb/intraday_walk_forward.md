# Backtest: intraday, walk-forward

```
run_id intraday-20261212T070050Z-43fa3c | engine duckdb | clock intraday
train: delivery days from 2026-05-14, labels limited to those published at each fold's first gate
test : delivery days 2026-10-17 .. 2026-12-11 (56 days, 8 fold(s), training rows per fold 7484..9790)
capacity for normalisation: 9,960 MW | delivery days served by the fallback chain: 3
as-of audit: 0 of 10176 feature rows carry an input newer than their decision time
```

## Overall, sun-up slot-hours only

| model       |   scored_slots |   masked_curtailed_slots | nMAE_metered   | nRMSE_metered   | nBias_metered   |   all_slots | nMAE_potential   | nRMSE_potential   | nBias_potential   |
|:------------|---------------:|-------------------------:|:---------------|:----------------|:----------------|------------:|:-----------------|:------------------|:------------------|
| lightgbm    |           1185 |                       47 | 3.88%          | 5.55%           | -0.07%          |        1232 | 3.98%            | 5.66%             | -0.31%            |
| persistence |           1185 |                       47 | 11.77%         | 17.87%          | 0.84%           |        1232 | 11.68%           | 17.67%            | 0.47%             |
| climatology |           1185 |                       47 | 9.07%          | 12.89%          | 1.74%           |        1232 | 9.59%            | 13.47%            | 0.82%             |

## Overall, all 48 slots (night included, so every number is diluted)

| model       |   scored_slots |   masked_curtailed_slots | nMAE_metered   | nRMSE_metered   | nBias_metered   |   all_slots | nMAE_potential   | nRMSE_potential   | nBias_potential   |
|:------------|---------------:|-------------------------:|:---------------|:----------------|:----------------|------------:|:-----------------|:------------------|:------------------|
| lightgbm    |           2641 |                       47 | 1.75%          | 3.72%           | -0.03%          |        2688 | 1.83%            | 3.83%             | -0.15%            |
| persistence |           2641 |                       47 | 5.28%          | 11.97%          | 0.38%           |        2688 | 5.35%            | 11.96%            | 0.21%             |
| climatology |           2641 |                       47 | 4.07%          | 8.64%           | 0.78%           |        2688 | 4.40%            | 9.12%             | 0.37%             |

## Per slot, curtailed slots masked, scored against metered output

|   lead_hour |   hour_jst | nMAE_lightgbm   | nMAE_persistence   | nMAE_climatology   | nRMSE_lightgbm   | nBias_lightgbm   |   slots |   masked | skill_vs_persistence   |
|------------:|-----------:|:----------------|:-------------------|:-------------------|:-----------------|:-----------------|--------:|---------:|:-----------------------|
|           1 |          6 | 0.67%           | 1.02%              | 0.86%              | 0.99%            | -0.11%           |     112 |        0 | 34.40%                 |
|           1 |          7 | 2.93%           | 6.22%              | 5.28%              | 3.76%            | -0.12%           |     112 |        0 | 52.89%                 |
|           1 |          8 | 4.76%           | 12.64%             | 10.00%             | 6.10%            | -0.34%           |     106 |        6 | 62.37%                 |
|           1 |          9 | 5.65%           | 17.61%             | 13.61%             | 6.73%            | -0.31%           |     106 |        6 | 67.95%                 |
|           1 |         10 | 6.37%           | 21.72%             | 16.29%             | 7.92%            | -0.62%           |     103 |        9 | 70.68%                 |
|           1 |         11 | 5.76%           | 21.46%             | 16.76%             | 7.72%            | 0.22%            |     104 |        8 | 73.17%                 |
|           1 |         12 | 5.70%           | 19.44%             | 15.02%             | 7.41%            | 0.66%            |     102 |       10 | 70.67%                 |
|           1 |         13 | 5.41%           | 16.09%             | 12.02%             | 6.45%            | 0.57%            |     106 |        6 | 66.37%                 |
|           1 |         14 | 4.00%           | 10.95%             | 8.22%              | 4.96%            | -0.31%           |     110 |        2 | 63.42%                 |
|           1 |         15 | 1.92%           | 4.64%              | 3.52%              | 2.50%            | -0.33%           |     112 |        0 | 58.71%                 |
|           1 |         16 | 0.29%           | 0.39%              | 0.33%              | 0.48%            | -0.03%           |     112 |        0 | 26.64%                 |

## Per slot, all slots, scored against potential output (metered + curtailed)

|   lead_hour |   hour_jst | nMAE_lightgbm   | nMAE_persistence   | nMAE_climatology   | nRMSE_lightgbm   | nBias_lightgbm   |   slots | skill_vs_persistence   |
|------------:|-----------:|:----------------|:-------------------|:-------------------|:-----------------|:-----------------|--------:|:-----------------------|
|           1 |          6 | 0.67%           | 1.02%              | 0.86%              | 0.99%            | -0.11%           |     112 | 34.40%                 |
|           1 |          7 | 2.93%           | 6.22%              | 5.28%              | 3.76%            | -0.12%           |     112 | 52.89%                 |
|           1 |          8 | 4.75%           | 12.21%             | 10.50%             | 6.04%            | -0.58%           |     112 | 61.06%                 |
|           1 |          9 | 5.66%           | 17.01%             | 14.10%             | 6.74%            | -0.61%           |     112 | 66.73%                 |
|           1 |         10 | 6.36%           | 20.74%             | 16.84%             | 7.87%            | -1.07%           |     112 | 69.34%                 |
|           1 |         11 | 5.67%           | 20.80%             | 17.20%             | 7.66%            | -0.12%           |     112 | 72.72%                 |
|           1 |         12 | 5.95%           | 18.71%             | 15.80%             | 7.65%            | -0.16%           |     112 | 68.17%                 |
|           1 |         13 | 5.56%           | 15.72%             | 12.55%             | 6.63%            | 0.09%            |     112 | 64.61%                 |
|           1 |         14 | 4.06%           | 10.98%             | 8.49%              | 5.04%            | -0.44%           |     112 | 62.98%                 |
|           1 |         15 | 1.92%           | 4.64%              | 3.52%              | 2.50%            | -0.33%           |     112 | 58.71%                 |
|           1 |         16 | 0.29%           | 0.39%              | 0.33%              | 0.48%            | -0.03%           |     112 | 26.64%                 |

## Absolute error valued at the Tohoku area day-ahead price (all slots)

| model_name   |   slots |   priced_slots |   mean_price_jpy_per_kwh | nmae_price_weighted   | nmae_unweighted   |   error_value_million_jpy |
|:-------------|--------:|---------------:|-------------------------:|:----------------------|:------------------|--------------------------:|
| climatology  |    2688 |           2688 |                    26.56 | 3.57%                 | 4.4%              |                   12688.3 |
| lightgbm     |    2688 |           2688 |                    26.56 | 1.32%                 | 1.83%             |                    4708.9 |
| persistence  |    2688 |           2688 |                    26.56 | 4.42%                 | 5.35%             |                   15723.1 |

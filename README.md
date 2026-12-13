# pv-point-in-time-backtest

Point-in-time replay and backtest for day-ahead solar generation forecasts in the Tohoku area of Japan.

- **Problem:** a backtest that reads data which was not yet published at decision time reports an accuracy the live system cannot reach.
- **Approach:** an append-only archive that records when each value became known, and two SQL functions, one for features and one for labels, that training, backtest and the live forecast all read through.
<!-- headline:start -->
- **Result:** on 56 test days of real data (2026-10-17 to 2026-12-11), the day-ahead forecast is off by 4.6% of installed capacity per half-hour slot (nMAE, sun-up hours), against 9.6% for climatology and 13.7% for persistence.
<!-- headline:end -->
- **Status:** a personal project built in December 2026 on seven months of public data. It is not a production system; [Limitations](#limitations) says where it is weak.
- **How:** built in one day with AI coding agents. [How this was built](#how-this-was-built) says what I set, what I checked and what review caught.

Every result in this README was produced by the code in this repository; [CLAIMS.md](CLAIMS.md) says what ran where and what did not run.

**About me.** I'm an AI engineer. I have worked at the same weather company for eleven years. For ten of them I turned weather forecasts into decisions for ships and airlines, and from 2023 I automated my team's work with LLMs. Now I own the production lifecycle of five of its LLM agents as the only engineer: replaying past cases as they stood at decision time before trusting an accuracy number, shadow rollouts with measured exit bars, release pipelines, monitoring, rollback and cost, on AWS and Google Cloud. This project applies the same replay discipline to a forecasting model and puts my own hands on Airflow, BigQuery, Terraform and MLflow, on a problem I want to work on: renewable generation forecasting for the Japanese day-ahead market.


## The problem

A day-ahead bid for delivery day D must be in by 10:00 Japan time on D-1. A backtest is only honest if every feature and every training label is exactly what was available at that moment. The usual way this goes wrong is quiet: a forecast run that was issued before the gate but published after it, yesterday's actual that was not out yet, a label that was revised later. The model looks better in the backtest than it will ever be live.

So the core of this project is not the model. It is an archive that remembers *when each value became known*, and two SQL functions, one for features and one for labels, that answer "what did we know at 10:00?" for training, backtest and the live forecast alike.

```mermaid
flowchart LR
  subgraph Sources
    A["Open-Meteo Single Runs API<br/>JMA MSM, 4 runs a day"]
    B["Tohoku Electric Power Network<br/>area actuals, 30 min"]
    C["JEPX<br/>day-ahead prices"]
  end
  A --> L["Landing zone<br/>bytes, sha256, fetch time"]
  B --> L
  C --> L
  L --> R[("raw.*<br/>append-only<br/>available_at / known_at")]
  R --> V{validate}
  V -- bad rows --> Q[("raw.rejects")]
  V -- validated batches --> K[("core.*")]
  K --> G["completeness grid<br/>fail fast"]
  K --> F[["core.asof_features()<br/>core.labels_asof()"]]
  G --> D{"inputs complete<br/>at 10:00 JST?"}
  D -- yes --> T[train]
  T --> I[forecast]
  T --> BT[backtest]
  D -- no --> P[persistence fallback]
  X[forecast-path task fails] -.-> P
  F -.->|same SQL| T
  F -.->|same SQL| BT
  F -.->|same SQL| I
  I --> S[("serving.prediction")]
  P --> S
```

## Run it

```bash
make fetch   # download the public data (one to two hours, the weather API is rate limited)
make demo    # build the warehouse locally and print the backtest
make test    # leakage, calendar, replay, validation and completeness tests
make lint    # ruff, ruff format, mypy --strict
```

Needs [uv](https://docs.astral.sh/uv/) (it installs Python 3.12 and the locked dependencies). Without `make` (Windows), run the right-hand side of the target, for example `uv run pvpit demo`. Other targets: `make collect` (one pass of the live archive, meant to be scheduled hourly), `make walk-forward`, `make intraday`, `make shadow`, `make sensitivity`, `make page`, `make demo-bq`, `make test-bq`, `make tf-check`, `make airflow-demo`.

`make demo` runs on DuckDB so it needs no cloud account. The SQL is written once, in BigQuery dialect; DuckDB runs a mechanical translation of the same files. That the two agree is tested, not assumed: on simulated rows in a test, and on the real runs by matching slice fingerprints and per-slot metrics that agree within rounding (see Results).

## How it is built, in build order

### 1. Data sources and licences

All checked on 2026-12-12. No third-party data is committed to this repository; the fetch scripts reproduce it.

| Source | Used for | URL | Terms | In this repo |
|:--|:--|:--|:--|:--|
| Open-Meteo Single Runs API, model JMA MSM (Japan Meteorological Agency) | Forecast runs exactly as issued, from the run of 2026-05-12 12:00 UTC | https://single-runs-api.open-meteo.com/v1/forecast , docs https://open-meteo.com/en/docs/single-runs-api | CC BY 4.0, free for non-commercial use under 10,000 calls a day ( https://open-meteo.com/en/terms , https://open-meteo.com/en/licence ). This project made about 860 calls. Attribution: **Weather data by Open-Meteo.com**; model data by JMA. | Fetch script only |
| Tohoku Electric Power Network, area supply and demand results (エリア需給実績) | Solar output and solar curtailment per 30 minutes, from February 2024 | https://setsuden.nw.tohoku-epco.co.jp/download.html | Site terms ( https://nw.tohoku-epco.co.jp/leagal/ ) do not allow copying or redistribution without consent, except private personal use. | Fetch script only, never the files |
| Tohoku Electric Power Network, grid connection status | Installed solar capacity (8,530 / 9,330 / 9,820 / 9,960 MW at four dates) | https://nw.tohoku-epco.co.jp/consignment/system/status/ | Same site terms | Four numbers with their dates, in `src/pvpit/seeds.py` |
| JEPX spot market results | Tohoku area price per slot, to value errors | https://www.jepx.jp/electricpower/market-data/spot/ | Use with source credit ( https://www.jepx.jp/disclaimer/ ); redistribution is not addressed, so treated as not allowed. Source: JEPX. | Fetch script only |

Gate times come from the JEPX trading rules: the spot market for day D closes at 10:00 on D-1, and the intraday market closes one hour before delivery.

### 2. Landing zone and append-only raw archive

Every download is stored byte for byte with a sidecar file: URL, fetch time, HTTP status, sha256. The grid operator revises past values without keeping history, so a file is stored again whenever its bytes change. That is the only way to keep a revision history at all.

Rows are appended to `raw.*` and never updated. No SQL file in the project contains `UPDATE`, `DELETE` or `MERGE` (a test parses every file). On BigQuery each write is an append job or a truncate-and-reload of a derived table; the local engine emulates that reload by emptying the derived table first. Each row carries the time it became usable:

- `raw.nwp_forecast.available_at`: when the forecast run could be downloaded.
- `raw.area_actual.known_at`: when the actual for that slot was published.

That time is set once, in SQL, at ingest ([sql/ingest](sql/ingest)):

- Data that was already public before this archive started collecting (2026-12-12 04:00 UTC), and was downloaded in the initial backfill that day, gets a **modelled** time: run issue time plus 4 h 30 min for forecasts (3 h 30 min measured at the provider, plus a 1 h margin), slot end plus 1 h for actuals (12 to 42 min observed).
- Data collected since then counts from the **observed** fetch time, but never from earlier than the modelled time. A live fetch can beat the modelled lag. If it counted, a live gate could use a forecast run that the backfilled history never uses, and the model would get lead times it was not trained on. The observed fetch time stays in `fetched_at`, as the evidence for tuning the model later. (This rule dates from the evening of 12 December; 16 rows collected earlier that day keep their original stamp, see CLAIMS.md.)
- A later copy of something already held, or an old item first downloaded after the backfill, counts from its own fetch time under the same rule, so a late download can never be back-dated.

### 3. Validation and quarantine

[sql/validate](sql/validate) checks every new batch: nulls, physical bounds (irradiance 0 to 1,400 W/m², solar output between -1% and 105% of capacity, and so on), unknown locations or variables, valid time not after issue time, values beyond the run's horizon, timestamps later than the fetch. Bad rows go to `raw.rejects` with the rule that caught them. A batch becomes visible downstream only after its rejects are written.

On the real data this caught one thing: the provider returns the run of 2026-06-11 00:00 UTC with HTTP 200 and every value null. All 2,184 cells were quarantined and the as-of join used the previous run for those hours.

### 4. Completeness grid

[sql/checks/completeness_grid.sql](sql/checks/completeness_grid.sql) builds the grid of every cell that should exist (`issue_time × valid_time × variable × location`) from the run schedule and compares it with what arrived.

Two different things can be missing, and they get different treatment:

- **Cells missing inside a run that did arrive** means the load is corrupt. The pipeline stops.
- **A whole run that the provider never delivered** is lateness, not corruption. The pipeline carries on and the gate decides whether there is enough to run the model.

Real archive: 835 runs landed with 1,362,816 expected cells, 0 missing; 21 of 856 scheduled runs do not exist at the provider.

### 5. One as-of join, in SQL

[sql/tvf/asof_features.sql](sql/tvf/asof_features.sql) is a table function, `core.asof_features(first_day, last_day, clock)`. For each 30-minute slot it works out the decision time and then reads only rows with `available_at <= decision_ts` (forecasts) or `known_at <= decision_ts` (actuals), taking the latest forecast run that qualifies. [sql/tvf/labels_asof.sql](sql/tvf/labels_asof.sql) does the same for training labels: the latest published version of each slot at a cutoff.

Training, backtest and the live forecast all call these two functions through [sql/queries](sql/queries). There is no time filtering in Python. A pattern check fails the build if a plain comparison on `available_at` or `known_at` appears in another SQL file, or if Python code compares those columns or `decision_ts`. It is a regular expression: it catches the usual ways of writing a second copy of the rule, not every possible one.

`pvpit asof 2026-11-20` prints what the gate saw for one delivery day: the decision time, which forecast run served each slot, and how old the persistence value is.

`pvpit page` ([src/pvpit/page.py](src/pvpit/page.py)) draws the same answer for every day of the test window, in one HTML file that opens offline: a timeline of what was known at the gate, the forecast made from it against what happened, the results, and the paths the DAG takes on a bad day. It asks the two functions above and reads the report files; it is written to hold no time logic of its own. It refuses to render unless every model has 48 stored predictions for each test day and the headline daylight error of the stored run matches the report. That catches a warehouse and a report that have drifted apart; it does not compare every metric or every value. It needs the warehouse that holds the walk-forward run named in `reports/`, so run `make walk-forward` and `make sensitivity` first; `make demo` alone is not enough. The file embeds source values, so it is written to the data directory and not committed.

Each output row also carries `feature_asof_max`, the newest timestamp of anything that went into it, so "nothing is newer than the decision" can be counted on every row. The backtest command does that before it writes a report, and stops if the count is not zero. It is an audit, not the guard: the guard is the predicate inside the function.

### 6. Model and baselines

- **Model:** LightGBM, 24 features (irradiance mean, spread and per-location values from 7 grid points, cloud, temperature, wind, sun angle, clear-sky ratio, recent actuals), target = output as a share of capacity. Chosen because day-ahead solar is a tabular problem with strong interactions (irradiance × sun angle × season) that boosted trees learn from a few months of data, and it accepts missing lag features without imputation. Hyperparameters are fixed in code and were not tuned on the test window.
- **Persistence:** the most recent value of the same slot that was *already published at the gate*. For a 10:00 gate that is yesterday's value for the early morning slots and the day before yesterday's for the rest. Plain "yesterday" would use values that do not exist yet.
- **Climatology:** the mean of the same slot within ±15 days in *previous years*, as known at the gate.

The model is trained on potential output (metered + curtailed). Curtailed slots are the sunniest ones; dropping them from training would teach the model that very sunny days produce less.

### 7. Evaluation

[sql/eval/per_slot_metrics.sql](sql/eval/per_slot_metrics.sql) computes nMAE, nRMSE and bias per 30-minute slot as a share of installed capacity, grouped by lead time and hour of day. Nothing is ever summed to a daily or monthly total first, because errors that cancel over a day still cost money in each slot.

Curtailment is handled two ways, and both are reported:

- **Metered view:** slots where the operator curtailed solar (published 出力制御量 > 0) are masked, and the rest are scored against metered output.
- **Potential view:** all slots, scored against metered + curtailed output.

The area total has no outage information, so no outage masking is possible at this level; that would need plant data.

`pvpit sensitivity` ([src/pvpit/sensitivity.py](src/pvpit/sensitivity.py)) asks three questions of a backtest: what the same pipeline scores with fewer inputs, down to a straight line on forecast irradiance; whether a difference between two models survives resampling whole days; and what the one-hour margin on forecast availability costs. The last one rewrites availability stamps, which the archive never does, so the command works on a scratch copy of the DuckDB file and throws it away.

### 8. Airflow DAG with a deadline fallback

[dags/pv_pit_backtest_dag.py](dags/pv_pit_backtest_dag.py), `pv_pit_backtest_dag`, scheduled 09:20 JST:

`ingest → validate → transform → completeness_check → gate_check → train → forecast → report`, with `backtest` running beside `forecast` as a diagnostic.

There are two reasons to serve persistence, and they are kept apart:

- **Late inputs are normal.** `gate_check` is a branch. If the forecast inputs for tomorrow are not complete as of 10:00, the run skips the model, goes to `fallback_persistence`, and ends green. A source that is down at fetch time does not fail the run either: the load carries on with what the archive holds and the gate decides.
- **A failed task is not normal.** If a task on the forecast path fails or times out (a broken load, a training error), `rescue_persistence` writes a fallback forecast (persistence first, then climatology, then zero), as long as the warehouse can be read and written, and the run ends red. If only the diagnostic backtest fails, the model forecast stands and the run still ends red.

Nothing in the DAG checks the wall clock against 10:00; tasks have a 10-minute timeout per attempt and most have one retry, so a slow task can use more than 20 of the 40 minutes, and a real deadline alert is listed under production below. The DAG has no logic of its own: each task calls the `pvpit` command, which is installed in its own virtualenv in the image, and passes only the delivery date. Every cutoff is derived from that date in SQL, so re-running an old DAG run replays that day as it was.

`make airflow-demo` builds the image and runs the DAG three times on a simulated archive: a normal day, a day where the provider was down before the gate, and a day where training is made to fail. CI does this on every push to main and every pull request, and checks what served each day and that the failed run ends red.

### 9. Terraform

[infra/](infra) creates five datasets, 25 tables and the two table functions from the *same* `schemas/*.json` and `sql/tvf/*.sql` files the local engine uses, plus a pipeline service account that can run jobs and write these datasets and nothing else. A billing budget (`enable_budget_alert`) and keyless GitHub-to-GCP login (`enable_github_oidc`) are behind variables that default to off. Every BigQuery query job sets `maximum_bytes_billed`.

### 10. CI

[.github/workflows/ci.yml](.github/workflows/ci.yml): `ruff`, `mypy --strict`, `pytest`, an end-to-end run on a simulated archive, `terraform fmt -check`, `terraform init -lockfile=readonly -backend=false`, `terraform validate`, the DAG and the MLflow shadow run in Docker Compose, a gitleaks scan of the full history, and a check that the results below match the report files.

## Leakage tests

`make test` runs 106 tests on DuckDB; `make test-bq` runs 3 more on real BigQuery. The ones that matter most:

| Test | What it proves |
|:--|:--|
| `test_forecast_available_at_0959_is_used_and_1001_is_not` | Two planted forecast runs, one fetched at 09:59 JST and one at 10:01. Only the 09:59 one reaches the features. (The 10:01 run is issued too late to count before 10:30 in any case; the test two rows down pins the boundary to the second.) |
| `test_actual_known_at_0959_is_used_and_1001_is_not` | The same for actuals feeding persistence and lag features. |
| `test_forecast_available_exactly_at_the_gate_is_used` | The boundary is `<=`, on purpose, and pinned. |
| `test_persistence_takes_the_most_recent_slot_already_published` | Persistence is 24 h old for early slots and 48 h for late ones, never a value from the future. |
| `test_every_feature_row_is_older_than_its_decision` | `feature_asof_max <= decision_ts` on every row. |
| `test_training_set_only_contains_labels_published_by_the_cutoff` | The training set cannot contain a label published after the first gate of the test fold. |
| `test_features_for_a_past_gate_do_not_change_when_newer_data_arrives` | Replay parity: features for an old gate are identical before and after later data, revisions and re-downloads are loaded. |
| `test_labels_are_bitemporal` | A revised actual changes the label only for cutoffs after the revision was published. |
| `test_live_and_backfilled_archives_give_the_same_features` | The same runs and actuals, once collected live as early as they can arrive and once backfilled, give identical features. The floor stops a live gate from counting a run earlier than the modelled schedule the history used; a late fetch, a missing run or a source outage can still make a live gate differ. |
| `test_first_copy_fetched_after_the_backfill_is_not_back_dated` | An old slot or run first downloaded days later is known from its download time, not from a modelled earlier time. |
| `test_two_copies_published_at_the_same_instant_resolve_the_same_way_every_time` | Two files landed in the same second cannot make a replay pick differently. |
| `test_the_asof_audit_counts_every_row_and_finds_nothing` | The per-run audit of `feature_asof_max` works on both clocks. |
| `test_1500_utc_is_the_date_rollover`, `test_slots_and_gate_match_zoneinfo` | Slot 0 starts at 15:00 UTC on D-1; month-end, year-end and leap-day dates agree with the timezone database. |
| `test_the_asof_predicates_exist_in_exactly_one_place` | Pattern check: no second copy of the time comparison, written in one of the usual ways, in other SQL files or in Python. |
| `test_gate_boundary_holds_on_bigquery`, `test_every_query_returns_the_same_rows_on_both_engines` | The same planted-row test and a full row-by-row comparison on real BigQuery. |

Writing these tests found three real defects in my own first version, all fixed: a late re-download of an old run was back-dated to its issue time; a "fetched within 24 hours means live" rule back-dated late live fetches; and two identical backtests disagreed by up to 66 MW because parallel float sums differ in the last bit.

Before publishing I ran a second review pass over the time logic, with an AI reviewer. It found no leakage in the reported numbers, and four more defects, each now fixed with a test: an old item first downloaded after the backfill would have been back-dated; two copies with the same publication second had no tie-break; a file that reverts to earlier content was mishandled; and a failed task skipped the fallback forecast. Re-running everything after the fixes gave the same slices and the same metrics. [CLAIMS.md](CLAIMS.md) has the details.

An AI review after publishing found one more. Backfilled rows were stamped by the model and live rows by their fetch time, so the two could disagree about which forecast run makes the gate. Both now follow one rule, pinned by the parity test above.

## Results

<!-- results:start -->
Test window: delivery days **2026-10-17 to 2026-12-11** (56 days, real data). Training starts 2026-05-14. Errors are per 30-minute slot, as a share of 9,960 MW installed capacity, over the sun-up hours (06:00 to 17:00 JST, 1232 slots). **47 of those slots were curtailed** and are masked in the metered view. On 3 delivery days the forecast inputs were incomplete at the gate and the fallback chain served some or all slots; those slots are scored like any other. As-of audit of this run: 0 of 10,176 feature rows carry an input newer than their decision time.

### Summary

| run | model | nMAE (potential) | nRMSE (potential) | bias (potential) | nMAE (metered, curtailed masked) | skill vs persistence |
|:--|:--|--:|--:|--:|--:|--:|
| Day-ahead, one split (train once before the test window) | lightgbm | 4.77% | 6.69% | -0.82% | 4.70% | 65% |
|  | persistence | 13.70% | 20.20% | 0.85% | 13.63% |  |
|  | climatology | 9.59% | 13.47% | 0.82% | 9.07% | 30% |
| Day-ahead, walk-forward (retrain every 7 delivery days) | lightgbm | 4.57% | 6.60% | -0.01% | 4.50% | 67% |
|  | persistence | 13.70% | 20.20% | 0.85% | 13.63% |  |
|  | climatology | 9.59% | 13.47% | 0.82% | 9.07% | 30% |
| Intraday gate (1 h before each slot), walk-forward | lightgbm | 3.98% | 5.66% | -0.31% | 3.88% | 66% |
|  | persistence | 11.68% | 17.67% | 0.47% | 11.77% |  |
|  | climatology | 9.59% | 13.47% | 0.82% | 9.07% | 18% |

### Per slot, by lead time and hour of day (day-ahead, walk-forward, curtailed slots masked)

`lead_hour` is hours from the 10:00 JST gate to the slot. `masked` is the number of curtailed slots left out of that row.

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

The same table against potential output (nothing masked) and for the other runs is in [reports/duckdb](reports/duckdb).

### Error valued at the day-ahead price (day-ahead, walk-forward, all 48 slots)

| model_name   |   slots |   priced_slots |   mean_price_jpy_per_kwh | nmae_price_weighted   | nmae_unweighted   |   error_value_million_jpy |
|:-------------|--------:|---------------:|-------------------------:|:----------------------|:------------------|--------------------------:|
| climatology  |    2688 |           2688 |                    26.56 | 3.57%                 | 4.4%              |                   12688.3 |
| lightgbm     |    2688 |           2688 |                    26.56 | 1.62%                 | 2.1%              |                    5760.7 |
| persistence  |    2688 |           2688 |                    26.56 | 5.05%                 | 6.28%             |                   17960.8 |

### Champion versus challenger (shadow, same slices)

Challenger `lightgbm_l1` differs only by `{"objective": "regression_l1"}`. nMAE (potential): champion 4.57%, challenger 4.38%. Decision by the written rule: **promote_challenger** (nMAE gain +4.1% with absolute bias change +0.05% of capacity). Both runs carry slice fingerprint `9b6f3d32808be608` in MLflow.

### Three checks on these numbers

`pvpit sensitivity` reruns the walk-forward test on a scratch copy of the warehouse and asks three questions of the numbers above: sun-up hours, potential view. The first two were scored on the same slices (fingerprint `9b6f3d32808be608`); the third changes the slices on purpose and keeps the delivery days.

**How much of the skill is the weather forecast alone?** Each row is the same pipeline with a different model or fewer inputs.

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

A straight line on mean forecast irradiance scores 6.61%; the published model 4.57%; the published model without its 4 features built from past output 4.46%.

**Is a difference between two models more than day-to-day noise?** Whole days are resampled, each day's pair of errors kept together.

| first minus second | mean difference (points of capacity) | 95% interval | days first is better | resamples first is better |
|:--|--:|:--|--:|--:|
| lightgbm_l1 minus lightgbm | -0.19 | -0.37 to -0.01 | 33 of 56 | 98.1% |
| lightgbm_no_lags minus lightgbm | -0.11 | -0.28 to +0.07 | 33 of 56 | 88.9% |
| lightgbm minus linear_ghi_mean | -2.04 | -3.09 to -0.97 | 36 of 56 | 100.0% |
| lightgbm minus climatology | -5.02 | -6.60 to -3.49 | 41 of 56 | 100.0% |

Negative favours the first model. Challenger minus champion is -0.19 points of capacity, with an interval from -0.37 to -0.01; the challenger was the better model on 33 of 56 days.

**What does the one-hour margin on forecast availability cost?** The second row restamps the scratch copy as if a run were usable at the measured latency, with no margin.

| forecast run usable after | lightgbm nMAE (potential) | share of slots on the 21 UTC run | share of slots on the 18 UTC run | share of slots on the 12 UTC run | share of slots on the 00 UTC run | model-ready slots | median forecast lead, sun-up |
|:--|--:|--:|--:|--:|--:|--:|--:|
| 4 h 30 | 4.57% | 0.0% | 71.0% | 22.3% | 4.0% | 2616 of 2688 | 32.5 h |
| 3 h 30 | 4.68% | 84.4% | 0.0% | 12.1% | 2.9% | 2670 of 2688 | 29.5 h |

Without the margin the 21 UTC run serves 84.4% of all slots (as published: 0.0%). Second row minus first, paired by day: +0.11 points of capacity, 95% interval -0.25 to +0.52.

### Same SQL on BigQuery

The same two day-ahead runs on live BigQuery (day_ahead_single_split, day_ahead_walk_forward) were scored on the same slices (identical slice fingerprints) and every per-slot metric agrees with the DuckDB run to within 1.7e-16. A full build plus the single-split backtest took 26 query jobs and scanned 1.18 GB.
<!-- results:end -->

Read these with the Limitations below in mind. In particular: seven months of history, a test window in autumn and early winter, and availability times that are modelled for everything collected before 12 December 2026.

## Limitations

- **Short history.** True as-issued forecast runs for this model exist only from 2026-05-12. Training covers late spring to autumn; the test window is 17 October to 11 December. There is no full seasonal cycle and no snow season in training.
- **Modelled availability for the backfill.** All 835 forecast runs and every actual before 2026-12-12 04:00 UTC have a modelled availability time, not an observed one. The forecast latency model rests on one measurement plus a one-hour margin. Only data collected from now on has observed times: `pvpit collect` has run hourly on my PC since 12 December 2026 (new forecast runs and the same-day actuals every hour, everything else once a day), so the first observed rows exist, but far too few to check the model against yet. Until it is checked, the modelled time is also the earliest a live row can count, so history and live gates see forecast runs on the same schedule. The cost is freshness and some model coverage: a run that really arrives before its modelled time waits for it, and with the one-hour margin the model had 2,616 ready slots of 2,688 in the backtest, against 2,670 without it (table under Three checks on these numbers).
- **Actuals are preliminary values as of the download.** The operator's earlier revisions cannot be recovered. For the backfilled period the replay reproduces *timing*, not the revision state on the day.
- **Area total only.** No plant data, so no outage masking. "Potential" output relies on the operator's published curtailment estimate. On 10 and 11 November 2026 the source reported a flat 17 MW through the night; it is kept as published.
- **Capacity is approximate.** Four dated figures from the operator; the latest (9,960 MW) normalises the whole window, and whether it is AC or DC is not verified. Adding a newer figure changes the normalisation and the model's target scaling, so a replay is exact only for a fixed capacity table.
- **The backtest gate is the market close itself.** The decision time is 10:00:00 and the rule is `<=`. With the modelled one-hour lag, the 08:00 slot of D-1 counts as known at 09:30 and the 08:30 slot at exactly 10:00 in the backfill, so a strict 09:20 cut-off would leave out two early-morning slots a day that the backtest uses, in persistence and the lag features. The live run's 09:20 is a start time, not a data cut-off: its SQL cut-off is still 10:00, and it sees whatever its load task had fetched when it ran. A bid needs lead time as well. So under the modelled publication schedule, two morning slots a day count at 10:00 that a strict 09:20 cut-off would not have; what a live run really has also depends on when its fetch ran and on the source being up. A production system sets the data cut-off ahead of the gate, and the backtest should then use the same one; that backtest was not run here.
- **Coarse weather input.** Seven grid points at prefectural capitals, not weighted by where the panels are. Hourly forecasts are applied to both half-hour slots without interpolation: radiation is the mean of the hour, the other variables are end-of-hour values, and the clear-sky ratio divides an hourly mean by a half-hour sun position, so it is jagged at low sun.
- **Untuned point forecast.** Fixed hyperparameters, no probabilistic output. The feature ladder in Results shows no measurable benefit from the features built from past output on this window: without them the score is slightly better, and the interval of the difference includes zero. I left the published model as it is, because dropping them now would be choosing features on the test window.
- **The promotion decision used the test window.** The shadow comparison and the reported test window are the same 56 days, so those days are not an unbiased estimate for the promoted challenger. The paired day bootstrap in Results puts its lead only just clear of zero. The written rule looks at the point estimate alone; I read the result as a reason to keep the challenger in shadow on new days, and the rule should ask for the interval too.
- **Price weighting is a proxy.** Errors are valued at the day-ahead area price as if the whole area were one balancing group. Real cost depends on imbalance prices, which are not ingested.
- **The intraday run changes only the clock.** It uses the newest forecast run and same-slot history available one hour before delivery, but not the last few observed slots as features, and its persistence baseline is same-slot, not latest-observation. It understates what an intraday model can do.
- **What was not run.** Docker is not installed on my machine, so the Compose stack (Airflow, MLflow) is verified in GitHub Actions only, with `airflow dags test` on a simulated archive; the scheduler was not left running for days, and the live-fetch path inside Airflow was not run (its error handling is unit-tested). The DAG runs the DuckDB engine; the BigQuery engine was run from the command line. The Terraform budget and GitHub OIDC resources pass `validate` but were not applied.
- **Provider holes.** 21 of 856 scheduled runs are absent at the provider and one is empty. In the test window this put three delivery days partly or fully on the fallback chain: 72 of 2,688 slots were written by persistence. The results score only the sun-up hours, and 22 of those 1,232 slots are fallback slots (all of 4 December; on 10 November and 9 December the 12 fallback slots were at night). They are counted in the model's row. The backtest falls back slot by slot; the daily DAG switches the whole day when any slot is incomplete, so the headline is not an exact score of the DAG's policy.

## What I'd do in production

**Promotion ladder: backtest → shadow → live.** A candidate first has to pass the leakage tests and beat the champion in a walk-forward backtest on the as-of archive. Then it runs in shadow at every real gate for several weeks: its forecasts are stored, not served, and compared with the champion on the same slices by a rule written down in advance (here: at least 2% lower nMAE and no more than 0.2% of capacity extra absolute bias). Going live is moving the `champion` alias in the model registry; rolling back is moving it back. The shadow window must be separate from the window used to report skill.

**Lead-time drift monitoring.** Track nMAE and bias per lead hour and hour of day against a trailing reference, and alert on bias first, because a biased forecast is a standing position in the market. Next to model error, watch the inputs: how late each forecast run arrived, the share of slots served by a fallback rung, rejects per batch, and how much actuals move between revisions.

**Retraining triggers.** A weekly walk-forward retrain by schedule, plus event triggers: a weather-model upgrade at the provider (its error characteristics change, so retrain on post-upgrade runs, down-weight older ones, and re-run the backtest on the new regime only), a step in installed capacity, a sustained bias beyond a threshold, and season changes such as first snow.

**Imbalance cost weighting.** Replace the spot-price proxy with the imbalance price minus the spot price for each slot. Being short and being long cost different amounts, so the forecast should become a quantile forecast and the bid the cost-optimal quantile, not the mean.

**Deadline fallback chain.** Fresh model run → model on the previous forecast run if it is recent enough → persistence → climatology → zero. Every forecast row already records which rung served it (`served_by`). In production each non-model rung raises an alert, the DAG has an SLA ahead of the gate, and a fallback forecast is computed early so there is always something ready to submit.

**Platform.** Managed Airflow, a GCS landing zone with object versioning, partitioned tables (off here because the free sandbox expires partitions after 60 days), Terraform applied from CI through keyless OIDC, contracts on the source file formats, and a longer live collection period so availability times are observed, not modelled.

## How this was built

I built this in one day, 12 December 2026, with AI coding agents (Claude Code), which is how I work in my job. I set the design constraints, ran everything on real data and reviewed the result. The agents wrote most of the code and the first draft of these documents.

What I held fixed:

- One as-of rule, in SQL, used by training, backtest and serving, with a pattern check that fails the build if a second copy of the predicate, written in one of the usual ways, appears.
- An append-only archive that records when each value became known.
- Public data only.
- The summary line and the Results block of this README are written from the report files by a script, and CI checks that they match. Numbers elsewhere in the text were copied by hand from the same reports and from queries on the archive.

What review caught ([CLAIMS.md](CLAIMS.md) has the full list). Code defects were fixed with a test; findings about wording and about the page were fixed by correcting the text and checking the page in a browser. The reviewers were AI agents as well, run as separate passes over the finished code; no human colleague reviewed this.

- Before publishing: a late re-download that was back-dated, a label embargo that a fetch-time heuristic broke, two identical backtests that disagreed by up to 66 MW, and a failed task that left the day without a forecast.
- After publishing: history and live operation stamped availability by different rules, so a live gate could have served a forecast run that no training row used.
- Also after publishing: three questions the results could not answer (what a straight line on irradiance scores, whether the challenger's lead is more than noise, what the availability margin costs). They became `pvpit sensitivity`, and the answers are in Results.
- Added the day after, 13 December: `pvpit page`, a picture of the same answers for walking someone through the project. Two AI reviews of the page followed, the second by a different tool. They found a forecast run that could be drawn on the wrong side of the gate, a known actual drawn at a later revision's height, a day served entirely by the fallback labelled as the model's error, and sentences that said more than the evidence.

About the commit history: I worked locally and recorded the first version as eleven commits at once, so they share a timestamp. The first CI runs, including one that failed, are in the private repository I developed in. This public repository is a clean copy made the same day, because the working one held personal notes.

## Repository map

```
sql/tvf/          the as-of join (the only place time rules live)
sql/ingest/       availability stamping        sql/validate/   quarantine rules
sql/checks/       completeness grid, gate      sql/eval/       per-slot and per-day metrics, price weighting
schemas/          table definitions, shared by Terraform and the local engine
src/pvpit/        engine (DuckDB / BigQuery), ingest, features, model, backtest, shadow, sensitivity, page, CLI
dags/             the Airflow DAG              docker/         Compose stack and smoke tests
infra/            Terraform                    tests/          the test suites
reports/          outputs of the real runs     scripts/        README results renderer
```

More: [DESIGN.md](DESIGN.md) (design decisions, and where the obvious approach leaks), [CLAIMS.md](CLAIMS.md) (evidence for every claim).

Weather data by [Open-Meteo.com](https://open-meteo.com/) (CC BY 4.0), model data by the Japan Meteorological Agency. Area supply and demand data: Tohoku Electric Power Network. Market data: JEPX. Code: MIT licence.

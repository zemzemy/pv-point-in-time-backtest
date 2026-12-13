# Design

One page. Evidence for each statement is in [CLAIMS.md](CLAIMS.md).

## Design traps, and what I built instead

Before building I wrote down the obvious way to do each part and looked for where it leaks or contradicts itself. These are the places where I built something different, and why.

| The obvious approach | The trap | What I built |
|:--|:--|:--|
| Open-Meteo "Previous Runs" or "Historical Forecast" for run history | Neither is run-by-run. Previous Runs is indexed by "N days before", has no issue time, and its day-1 series contains runs issued after a 10:00 D-1 gate. Historical Forecast is a stitched best-of series. | The Single Runs API, which takes an explicit `run=` time. Cost: this model's archive starts 2026-05-12, so seven months of history. |
| Persistence baseline | "Yesterday's value" is not published yet at 10:00 for most of the day. | Most recent same slot with `known_at <= decision_ts`: 24 h old for early slots, 48 h for the rest. Chosen in SQL, not by a constant. |
| Climatology baseline | A mean over the whole dataset includes the test period. | Previous years only, ±15 days, as known at the gate. |
| As-of rule on features | Labels leak too: a training row whose actual was published after the cutoff. | `core.labels_asof(cutoff)`. The training embargo is a predicate, not a number of days. |
| Fail fast on missing cells **and** fall back if forecasts miss the gate | These contradict each other if "missing" means one thing. | Missing cells inside a landed run = corrupt load, stop. A whole run absent = lateness, branch to the fallback. |
| Mask curtailed slots | Masking alone removes the sunniest slots from training and flatters every model in scoring. | Train on potential output (metered + curtailed). Report both the masked view and the potential view. |
| Metrics by lead time and by hour of day | With one daily gate these are the same axis (lead = hour + 14). | Both columns are in the table. The second clock (intraday, lead 1 h) adds a second lead regime, not a lead-time curve. |
| One installed-capacity figure | Capacity grew from 9,820 to 9,960 MW inside the data window. | A dated capacity table with sources; the latest value normalises, and this is stated. |
| Derive availability from the fetch time | My first rules ("fetched within 24 h = live") back-dated late fetches. Tests caught it. | An explicit archive go-live time. Public before it and fetched in the initial download: modelled. Everything else: observed fetch time, including a later copy and an old item first fetched late, but never earlier than the modelled time, so history and live follow one rule. |
| Treat the BigQuery sandbox like a normal project | The sandbox has no DML and expires partitions after 60 days. | No DML anywhere: append and truncate jobs only, which also makes append-only a property of the job type. A `sandbox` Terraform variable turns partitioning off there. |
| A second SQL dialect for local runs | A second SQL dialect means a second copy of the time logic. | One set of SQL files in BigQuery dialect. DuckDB runs a sqlglot translation. Parity is tested row by row against live BigQuery. |
| Assume two identical runs give identical numbers | Two identical runs disagreed by up to 66 MW: parallel float sums differ in the last bit, and row order was not fixed. | Ordered queries, integer (fixed-point) sums in the feature SQL, and a batch-id tie-break for copies published in the same second. On the local engine a replay gives identical features and forecasts (tested). Across engines: simulated feature rows agree within 1e-9, and on the real runs the slice fingerprints match and every reported per-slot metric agrees within 1.7e-16. |
| One fallback branch for everything that goes wrong | A branch only covers late inputs. A failed load or training task would skip the branch and leave no forecast. | Two paths: the branch for late inputs (green run), and a rescue task that writes the fallback forecast when a task on the forecast path fails or cannot run (red run). The backtest runs beside the forecast, not in front of it. |

## The as-of join

`core.asof_features(first_day, last_day, clock)` is a BigQuery table function. It builds the slot grid (48 slots a day, slot 0 = 15:00 UTC on D-1), derives `decision_ts` from the clock (`day_ahead`: 01:00 UTC on D-1; `intraday`: slot start minus one hour), and joins forecasts on `available_at <= decision_ts`, keeping the latest issue time per cell and ignoring runs older than 30 hours. Actuals for persistence, lags and climatology join on `known_at <= decision_ts`. Output includes `nwp_complete` and the audit column `feature_asof_max`, which the backtest command counts against `decision_ts` before it writes a report, and requires to be clean. Training, backtest and inference read features only through this function. A pattern check fails the build if a plain as-of comparison exists anywhere else or if Python compares those columns.

## The `available_at` model

Forecast runs: issue time + 4 h 30 min (3 h 30 min measured from the provider's metadata on 2026-12-12, plus a 1 h margin; erring late costs freshness and some coverage, erring early is leakage). Actuals: slot end + 1 h (12 to 42 min observed). These apply only to data that was public before the archive went live. From then on a row counts from its fetch time or from the modelled time, whichever is later. The fetch time itself is kept, so the modelled values can be checked against observed ones as they accumulate. Changing the model is then a deliberate step: a new backtest and a retrain, not a side effect of how early a fetch happened to run. `pvpit sensitivity` runs that backtest ahead of time on a scratch copy: it restamps the forecast rows to the measured latency with no margin and scores the same delivery days (README, Results).

## Split strategy

Time-ordered only. Test = the last 56 delivery days with published actuals. Train = every earlier delivery day, with labels limited to those published by the first gate of the fold. Walk-forward retrains every 7 delivery days with an expanding window. Hyperparameters are fixed in code; nothing was tuned on the test window.

## Why Airflow, BigQuery, Terraform

- **Airflow:** the job is defined by a clock and a deadline. Scheduling before the gate, retries, a branch for late inputs, and replay of a past logical date are what Airflow is for. The DAG holds no logic; it calls a versioned CLI.
- **BigQuery:** the as-of join is a set operation over an append-only history, and a table function gives one shared definition that training and serving cannot drift from.
- **Terraform:** tables and functions are created from the same schema and SQL files the local engine uses, and a second `plan` showing no changes proves the live warehouse matches the repository.

## CI supply-chain hygiene

Python installs from `uv.lock` with `--frozen`. `terraform init -lockfile=readonly` fails if a provider checksum is not already committed (the lock file holds hashes for Linux, Windows and macOS). GitHub Actions are pinned to commit SHAs. gitleaks is downloaded by version and verified by sha256 before it scans the full history. The workflow token is read-only and there are no stored cloud keys: `infra/ci_identity.tf` defines keyless OIDC login restricted to this one repository (validated, off by default).

## Monthly cost

**$0 as built.** The warehouse is a BigQuery sandbox project with no billing account: 0.54 GB stored against a 10 GiB allowance, and a full rebuild plus backtest scans 1.2 GB against 1 TiB a month. Every job is capped by `maximum_bytes_billed` (2 GB). Airflow and MLflow run locally in Docker. With billing enabled the same daily load stays inside the BigQuery free tier; I have not verified current paid unit prices, so I do not quote any. A managed Airflow service would be the first real cost and is not used here.

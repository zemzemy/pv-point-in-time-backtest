# Claims and evidence

Every claim in the README, with what backs it, where it ran, and what did **not** run. Written 2026-12-12.

Environments:

- **Local:** Windows 11, Python 3.12.13 (uv), DuckDB 2.0.1, LightGBM 4.7.0, pandas 3.1.2, sqlglot 30.40.0, MLflow 3.18.1 (SQLite store).
- **Live BigQuery:** a personal Google Cloud project with no billing account (BigQuery sandbox), location `asia-northeast1`, created by `infra/` with Terraform 1.17.3 and google provider 8.12.0.
- **GitHub Actions:** `ubuntu-24.04` runners, workflow `ci`. Airflow 3.4.1 and the MLflow 3.18.1 server run there in Docker Compose.

## What ran where

| Claim | Evidence | Local (DuckDB) | Live BigQuery | GitHub Actions |
|:--|:--|:-:|:-:|:-:|
| Bitemporal append-only archive with `available_at` / `known_at` | `schemas/raw.*.json`, `sql/ingest/*.sql`; 1,362,816 forecast rows, 50,800 actual rows, 12,336 price rows loaded | ran, real data | ran, real data | simulated data |
| No DML anywhere | `tests/test_sql.py` parses every SQL file and rejects anything but one read-only statement; writes are load/append/truncate jobs in `src/pvpit/engine.py` | ran | ran (sandbox would refuse DML) | ran |
| Validation and quarantine to `raw.rejects` | `sql/validate/*.sql`, `tests/test_validation.py` (6 tests); on real data 2,184 cells of run 2026-06-11T00 rejected as `null_value` | ran | ran, same 2,184 | tests |
| Completeness grid fails fast on missing cells | `sql/checks/completeness_grid.sql`, `tests/test_completeness.py` (6 tests); real archive: 835 landed runs, 1,362,816 expected cells, 0 missing, 21 runs absent at the provider | ran | ran, same counts | tests |
| One canonical as-of join shared by training, backtest and inference | `sql/tvf/*.sql`, `sql/queries/*.sql`, `tests/test_sql.py::test_the_asof_predicates_exist_in_exactly_one_place` | ran | ran (functions created by Terraform) | tests |
| Gate boundary: 09:59 in, 10:01 out | `tests/test_gate_boundary.py` (8 tests); `tests/test_bigquery_parity.py::test_gate_boundary_holds_on_bigquery` | ran | ran, 3 of 3 BigQuery tests passed | DuckDB tests |
| Calendar edges: 15:00 UTC rollover, month-end, year-end, leap day | `tests/test_calendar_edges.py` (4 tests, parametrised dates) | ran | not separately | ran |
| Replay parity | `tests/test_replay_parity.py` (6 tests); `tests/test_shadow_and_prices.py` asserts two backtests give identical forecasts | ran | fingerprints and metrics equal to DuckDB | ran |
| DuckDB and BigQuery give the same rows | `tests/test_bigquery_parity.py::test_every_query_returns_the_same_rows_on_both_engines` (simulated rows: feature values within a relative tolerance of 1e-9, labels and the completeness grid exactly); full real runs agree on every per-slot metric to 1.7e-16 with identical slice fingerprints (`reports/duckdb` vs `reports/bigquery`) | ran | ran | not run (no cloud credentials in CI, by design) |
| LightGBM vs persistence vs climatology, per slot | `reports/duckdb/*.md`, `*_per_slot_metrics.csv`; run ids inside each file | ran, real data | ran, real data (single split and walk-forward) | simulated data only |
| Curtailment masking, both views | `sql/eval/per_slot_metrics.sql`, `sql/transform/core_area_actual.sql`; 574 curtailed slots since 2026-05-14, 47 in the sun-up test slots | ran | ran | tests |
| Airflow DAG `pv_pit_backtest_dag` with fallback branch | `dags/`, `docker/dag_smoke_test.sh`: three `airflow dags test` runs. Model on the normal day (48 slots `model`); persistence when inputs missed the gate (48 slots `persistence`, green run); persistence from the rescue task when training is made to fail (48 slots, red run) | **not run** (Docker is not installed on this machine) | not run | ran on every push to main and every pull request |
| The DAG's step functions | `pvpit step ...` run by hand in the same order | ran on a simulated archive | not run | ran inside Airflow |
| All GCP resources in Terraform | `infra/`: first apply created 36 resources; after adding prices, 25 tables; a following `plan` reported "No changes" | fmt, validate | **applied**: 5 datasets, 25 tables, 2 table functions, 1 service account, 6 IAM bindings; after the review fixes 1 reference table replaced and 2 functions updated, then "No changes" | fmt, `init -lockfile=readonly -backend=false`, validate |
| Budget alert and GitHub OIDC resources | `infra/budget.tf`, `infra/ci_identity.tf`, both behind variables defaulting to `false` | validate only | **ready for apply, not applied** (no billing account; CI needs no cloud access) | validate only |
| `maximum_bytes_billed` on every job | `BigQueryEngine._job_config`, cap 2 GB | n/a | ran: 26 query jobs, 1.18 GB scanned for build + single split; 31 jobs, 1.92 GB for build + walk-forward. Load jobs have no such setting | n/a |
| Walk-forward backtest (stretch 1) | `pvpit backtest --fold-days 7`, 8 folds, training rows 7,458 to 9,780 | ran | ran | simulated data |
| Feature ladder, paired day bootstrap, latency what-if | `src/pvpit/sensitivity.py`, `tests/test_sensitivity.py` (8 tests), `reports/duckdb/day_ahead_sensitivity.*`; same slice fingerprint as the walk-forward report, checked when the README is rendered | ran, real data, on a scratch copy of the 12 December archive (added after publishing) | not run: it rewrites stamps on a copy, DuckDB only | tests only, simulated data |
| Visual page of what a gate saw, the forecast and the results | `src/pvpit/page.py`, `src/pvpit/page_template.html`, `tests/test_page.py` (11 tests on the data the page is given; a pattern check keeps the obvious time comparisons with the gate out of its script, and a content security policy makes the browser block any load); refuses to render unless every model has 48 stored predictions per test day and the headline daylight error matches the walk-forward report (the headline only, not every metric) | ran, real data, on the 12 December archive; opened and checked in a browser (added 13 December, after publishing) | not run | tests only, simulated data; the page's script is not executed in CI |
| MLflow champion vs challenger (stretch 2) | `src/pvpit/shadow.py`, `reports/duckdb/day_ahead_shadow.*`; registry aliases set | ran, real data, SQLite store | not run | ran against the MLflow server container, simulated data |
| Price-weighted error (stretch 3) | `sql/eval/price_weighted.sql`, hand-arithmetic test | ran, real prices | ran | test |
| Second decision clock (stretch 4) | `p_clock = 'intraday'`, `reports/duckdb/intraday_walk_forward.*` | ran | parity test covers both clocks | tests |
| As-of audit by the backtest command, before it writes a report | `sql/checks/asof_audit.sql`, `backtest.asof_audit`: 0 of 10,176 feature rows newer than their decision, on each of the five reported runs | ran | ran | simulated data |
| A source outage does not stop the run | `daily.fetch_latest`, `tests/test_ingest.py::test_a_source_that_is_down_does_not_stop_the_fetch` | unit test only | not run | unit test only |
| Live collection with observed availability times | `pvpit collect --auto`, hourly from 2026-12-12 on my PC (Windows Task Scheduler, ends 19 December). First rows: forecast run 2026-12-12 00:00 UTC stamped `observed` at its fetch time (later than the modelled time, so the fetch counts); outcome of every pass in `data/collect_log.jsonl` | running | not fed (local only) | unit tests |
| Zero secrets | gitleaks 8.30.1 over the full history: no leaks found | ran before every push | n/a | ran |
| README numbers match the reports | `scripts/render_results.py --check` | ran | n/a | ran |

Not done at all: a multi-day run of the Airflow scheduler; the live-fetch path inside Airflow; the BigQuery engine inside the DAG; a GCS landing zone; any paid resource.

After the review fixes (below) the local warehouse was rebuilt from the landing zone, and the BigQuery raw tables were emptied and rebuilt the same way, because batch ids changed. Every reported run was repeated: same slice fingerprints, same metrics.

## Design decisions

Where I built something different from the obvious approach, and why. The short table is in [DESIGN.md](DESIGN.md); this is the full list.

1. **Forecast source.** The obvious sources are Open-Meteo "Previous Runs" or "Historical Forecast". Previous Runs is keyed by day offset, carries no issue time, and its day-1 series includes runs issued after a 10:00 D-1 gate. Historical Forecast is a stitched series. I used the Single Runs API (`run=` is explicit). Consequence: JMA MSM history starts at the 2026-05-12 12:00 UTC run (measured: the 00:00 run of that day is refused).
2. **Persistence.** Defined as the most recent same slot already published at the gate, picked by `known_at` in SQL. A fixed 24 h lag would leak for most slots.
3. **Climatology.** Previous years only (±15 days), as known at the gate.
4. **Labels are bitemporal.** `core.labels_asof(cutoff)` limits training labels to those published at the first gate of the fold.
5. **Fail fast versus fallback.** Split by cause: missing cells in a landed run stop the pipeline; an absent run is lateness and goes to the gate branch.
6. **Curtailment.** Training target is potential output; evaluation reports the masked (metered) view and the potential view. Masking alone is a selection bias toward cloudy slots.
7. **Lead time versus hour of day.** Identical axis for a single gate; the table shows both. The intraday clock adds a second regime (lead 1 h for every slot), not a lead-time curve.
8. **Capacity.** A dated table (2024-03 8,530 MW, 2025-03 9,330 MW, 2026-03 9,820 MW, 2026-10 9,960 MW) from the operator's connection-status page; the latest value normalises. AC/DC basis unverified.
9. **Availability stamping.** An explicit go-live time replaced heuristics. A modelled time is allowed only for data public before go-live *and* fetched in the initial download (a three-hour window; the real download ran 04:52 to 06:15 UTC). A later copy of anything, or an old item first fetched after that window, gets its own fetch time. Since the fix on 12 December no live row counts from earlier than the modelled time (`observed_floored`), so history and live gates follow one rule; `fetched_at` keeps the observation. The 16 rows stamped before the fix are the exception (see the defects below). Each rule exists because a test or the review found a leak without it (below).
10. **No DML.** Works in the sandbox and makes "append-only" something the job type enforces.
11. **`WRITE_TRUNCATE_DATA`, not `WRITE_TRUNCATE`.** The first BigQuery run showed that plain truncate replaces the table definition with the query's schema, dropping column descriptions and REQUIRED modes and leaving Terraform with drift. A BigQuery test now pins this.
12. **Sandbox variable in Terraform.** The sandbox forces 60-day expiry on tables and partitions. Datasets declare it (otherwise every plan shows drift) and partitioning is off there, because a partition would expire 60 days after its own date and delete backtest history.
13. **Table functions get project-qualified names at deploy time.** BigQuery refused unqualified table names inside a function created through the API. Terraform qualifies them, so the SQL text stays identical for both engines.
14. **Determinism.** Feature and training queries are ordered, and means are integer sums. Found by a test (below).
15. **Sun-up definition.** An hour counts as daylight when mean output exceeds 0.1% of capacity, not "above zero": the source reported a flat 17 MW through the night of 10 to 11 November 2026.
16. **Grid points.** Seven prefectural capitals instead of one point; still not capacity-weighted.
17. **Stale forecast limit.** A run older than 30 hours at the decision time counts as missing.
18. **Live fetch.** A run the provider has not published yet is not recorded as a hole; only a run still refused (HTTP 400 or 404) 48 hours after issue is. Any other error is retried on the next run.
19. **Two paths to persistence.** A fallback branch covers late inputs. A failed task needs its own path, or the day has no forecast: `rescue_persistence` runs when a task on the forecast path failed or could not run, and the report task turns the run red. It needs the warehouse to be readable and writable. A failure of the diagnostic backtest alone does not start it: the model forecast stands and the report still turns the run red. The backtest moved beside the forecast so a diagnostic cannot block the bid.
20. **Tie-break on equal publication time.** Fetch times are whole seconds; versions of a slot with the same `known_at` are ordered by batch id so replays and both engines agree. Copies that share a stamp because both were fetched before the modelled time are different: the later fetch is the newer version, so the clean table keeps only that one.
21. **One batch per landed copy.** The batch id includes the fetch stamp, so a file that reverts to earlier content is a new version and a rebuild cannot load a copy twice.
22. **The decision time is the market close.** Kept at 10:00:00 with `<=`, so the boundary test (09:59 in, 10:01 out) stays exact. A strict 09:20 cut-off would leave out two morning actuals a day (the 08:00 and 08:30 slots of D-1, known at 09:30 and 10:00 under the modelled lag), and the live run starts at 09:20 with whatever it has fetched, so under the modelled schedule the backtest counts two slots that a strict 09:20 cut-off would not; what a live run has also depends on fetch timing and the source. Listed as a limitation; no backtest with an earlier cut-off was run.
23. **Fallback slots are scored where they fell.** The backtest falls back slot by slot. Over whole days the fallback chain wrote 72 of 2,688 slots: 12 on 10 November, 48 on 4 December, 12 on 9 December. The headline scores the sun-up hours only, and there it is 22 of 1,232 slots, all on 4 December; the 12 slots on each of the other two days were outside the scored hours. The daily DAG switches the whole day when any slot is incomplete, so the headline is not an exact score of the DAG's policy. Counted from the stored predictions of the published run.

## Defects the tests found in my own code

| Found by | Defect | Fix |
|:--|:--|:--|
| `test_features_for_a_past_gate_do_not_change_when_newer_data_arrives` | A late re-download of an already archived forecast run was stamped `issue_time + lag`, i.e. back-dated, and changed old features. | Any later copy gets `available_at = fetched_at` (`observed_refetch`). |
| The same test and `test_training_set_only_contains_labels_published_by_the_cutoff` | "Fetched within 24 h of the event = live, else modelled" back-dated late live fetches of actuals and broke the label embargo. | Explicit `live_since` in `ref.availability_model`. |
| `test_challenger_is_scored_on_exactly_the_champions_slices` | Two identical backtests differed by up to 66 MW in a forecast. Parallel `AVG()` over floats differs in the last bit between runs, and unordered rows changed LightGBM's row sampling. | `ORDER BY` in `sql/queries`, integer sums in `sql/tvf/asof_features.sql`. Replays are bit-identical. |
| `test_every_query_returns_the_same_rows_on_both_engines` | `COUNTIF` over an empty group returns 0 on BigQuery and NULL on DuckDB. | `COALESCE` in the completeness grid. |
| First CI run of the DAG, in the private repository this was developed in (the fix is commit `d509758` here) | `airflow dags test` finished "successful" with zero tasks because the replayed date was before `start_date`. The smoke test asserts on the warehouse, so it failed. | `start_date` set to the first day the archive covers. |

Found in a second review pass before publishing, by an AI reviewer (it found no leakage in the reported numbers; all of these were latent on the real archive):

| Finding | Defect | Fix |
|:--|:--|:--|
| Fallback unreachable on failure | The fallback sat behind the branch, and the branch behind the load. A source returning 503, or a failed training task, left no forecast for the day. | Fetch errors no longer fail the load; `rescue_persistence` runs on a failure anywhere on the forecast path; the backtest runs beside the forecast. A third CI scenario injects a training failure. |
| Late first copy back-dated | "Public before go-live" alone chose the modelled time, so an old slot first fetched on 20 Dec was stamped 8 Dec. | The fetch must also fall in the initial download window. `test_first_copy_fetched_after_the_backfill_is_not_back_dated`. |
| No tie-break | Two files with the same slot, landed in the same second, got the same `known_at`; which one won was arbitrary. 0 such groups in the archive at the time; the hourly collection has since produced 33 (two files fetched in the same second on 12 December), all with identical values. | `batch_id DESC` in the three orderings. |
| Reverted file | A, B, A: the third copy shared a batch id with the first, so it was ignored incrementally and duplicated on a rebuild. | Batch id includes the fetch stamp. |
| Yen total not repeatable | The price-weighted total moved by 0.000008 yen in 5.8 billion between runs (float sum order). | Whole yen per slot, summed as integers. |
| Transient errors became holes | Any non-200 for a run older than 48 h was recorded as "provider missing" for good. | Only 400 and 404 are. |
| Docs ahead of the code | The README described a per-row audit and a DAG comment mentioned an SLA before either existed in code. | The backtest command now runs the audit before it writes a report; the comment says what the timeouts do and do not do. |

Found in an AI review after publishing:

| Finding | Defect | Fix |
|:--|:--|:--|
| History and live stamped by different rules | A backfilled forecast run counts from issue time + 4 h 30 min, a live one counted from its fetch. A fetch can beat the model (the provider publishes about 3 h 30 min after issue; an actual appears 12 to 42 min after its slot), so a live gate could have served the 21 UTC run and one more actual slot than any training row had: lead times the model never saw. Not triggered at a day-ahead gate on the real archive: the hourly collector cannot fetch the 21 UTC run before 10:20 JST. | The modelled time is the earliest any row can count; a later fetch counts from the fetch. `tests/test_availability_floor.py` compares a live and a backfilled copy of the same inputs. 16 rows of actuals collected on 12 December before the fix keep stamps up to 40 minutes earlier than the rule, because a stamp is never rewritten. A second review of the fix found that two copies fetched inside the waiting time tied and the batch id picked the winner; the clean table now keeps the later fetch, and tests cover a re-fetch before the modelled time. |

## Data sources

All accessed 2026-12-12. Nothing downloaded is committed.

| Source | URL | Licence / terms | Attribution |
|:--|:--|:--|:--|
| Open-Meteo Single Runs API, `jma_msm` | https://single-runs-api.open-meteo.com/v1/forecast (docs: https://open-meteo.com/en/docs/single-runs-api) | CC BY 4.0; free API for non-commercial use, under 10,000 calls per day (https://open-meteo.com/en/terms). About 860 calls made, paced at one per 5 seconds or slower. | Weather data by Open-Meteo.com; JMA MSM by the Japan Meteorological Agency |
| Open-Meteo model metadata (latency measurement) | https://api.open-meteo.com/data/jma_msm/static/meta.json | as above | as above |
| Tohoku Electric Power Network, エリア需給実績 | https://setsuden.nw.tohoku-epco.co.jp/download.html (monthly CSVs from 2024-02, daily archives, same-day file) | https://nw.tohoku-epco.co.jp/leagal/ : no copying or redistribution without consent except private personal use. Files stay on my disk. | Tohoku Electric Power Network Co., Inc. |
| Tohoku Electric Power Network, 系統連系状況 (capacity) | https://nw.tohoku-epco.co.jp/consignment/system/status/ | same | same |
| JEPX spot results, fiscal year 2026 | https://www.jepx.jp/electricpower/market-data/spot/ | https://www.jepx.jp/disclaimer/ : use with source credit; redistribution not addressed, so not redistributed | JEPX |
| JEPX trading rules (gate times) | https://www.jepx.jp/ (取引規程: spot closes 10:00 on D-1; intraday closes 1 h before delivery) | n/a | JEPX |

## Assumptions, with how each was resolved

- **Granularity and revisions of actuals:** checked by download. 30-minute values in MW, two header layouts (columns were added in 2026; the parser finds columns by name). Values are preliminary and are revised in place with no history; the landing zone keeps each changed copy.
- **Forecast latency:** one measurement, 3 h 30 min between run time and availability in the provider's metadata on 2026-12-12; modelled as 4 h 30 min.
- **Actuals latency:** on 2026-12-12 at 13:44 JST the same-day file (modified 13:42) had the 12:30 slot and not the 13:00 slot, so 12 to 42 minutes; modelled as 1 h after slot end.
- **Run horizons:** 00 and 12 UTC runs reach 78 h, 18 and 21 UTC runs 39 h (counted from non-null hours in the API responses).
- **Installed capacity:** the operator's connected-solar figures at four dates; whether AC or DC is not stated on the page I read.
- **Hourly forecasts to 30-minute slots:** both half-hour slots read the value stamped at the end of their hour. For radiation that is the mean of the hour; cloud, temperature and wind are instantaneous end-of-hour values. No interpolation. On the real data the correlation between that radiation value and the actuals peaks at this alignment.
- **Hourly polling:** an observed time is the time of the poll that first saw the data, so it is up to one hour later than the true publication (and the forecast fetcher does not ask for a run before issue + 3 h 30 min). Late, never early. Each hourly copy of the same-day actuals file is stored as a new version even when the values are unchanged.
- **Curtailment:** a slot is curtailed when the published solar curtailment (出力制御量) is above zero.
- **Small negative night values** in preliminary files (down to -3 MW) are floored to zero, not rejected.
- **Sandbox facts** (10 GiB storage, 1 TiB of queries a month, 60-day expiry, no DML): https://docs.cloud.google.com/bigquery/docs/sandbox , read 2026-12-12. Paid BigQuery and managed Airflow prices were not verified and are not quoted.

## Known weak points

See "Limitations" in the README. The ones that matter most for trusting the headline number: availability times for the whole backfill are modelled; the history is seven months with no full winter or annual cycle in training; the actuals are today's revision, not the revision of the day; and the backtest cut-off is the gate itself, where a live run would stop a little earlier.

Not verifiable from here: that the weather API serves each run exactly as issued, and that curtailment figures are published with the same delay as output.

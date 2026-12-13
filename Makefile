# One command each. `uv` provides Python 3.12 and the locked dependencies.
# On Windows without make, run the command on the right-hand side directly.

.PHONY: demo demo-bq test test-bq lint fetch collect walk-forward intraday shadow sensitivity page results tf-check airflow-demo secrets

demo:            ## build the warehouse from the landing zone and print the backtest table
	uv run pvpit demo

walk-forward:    ## same test window, retraining every 7 delivery days
	uv run pvpit backtest --fold-days 7

intraday:        ## second decision clock: gate one hour before each slot
	uv run pvpit backtest --clock intraday --fold-days 7

shadow:          ## champion vs challenger on identical slices, logged to MLflow
	uv run --extra mlflow pvpit shadow

sensitivity:     ## feature ladder, paired day bootstrap, latency what-if (works on a scratch copy)
	uv run pvpit sensitivity

page:            ## one self-contained HTML page: what a gate saw, the forecast, the result
	uv run pvpit page

demo-bq:         ## the same pipeline on BigQuery (needs infra/ applied and PVPIT_BQ_PROJECT)
	uv run --extra bigquery pvpit --engine bigquery demo

fetch:           ## download the public source data into data/landing (one to two hours, rate limited)
	uv run python -m pvpit.ingest.fetch_tohoku
	uv run python -m pvpit.ingest.fetch_jepx
	uv run python -m pvpit.ingest.fetch_openmeteo

test:            ## leakage, calendar, replay-parity, validation and completeness tests on DuckDB
	uv run --extra mlflow pytest -q

test-bq:         ## DuckDB-versus-BigQuery parity tests (creates and drops throwaway datasets)
	PVPIT_RUN_BQ_TESTS=1 uv run --extra bigquery pytest -q tests/test_bigquery_parity.py

lint:
	uv run ruff format --check .
	uv run ruff check .
	uv run mypy

collect:         ## one pass of the live archive (new runs, same-day actuals); schedule it hourly
	uv run pvpit collect --auto

results:         ## rewrite the README results block from reports/
	uv run python scripts/render_results.py

tf-check:        ## what CI runs for infra/
	terraform -chdir=infra fmt -check -recursive
	terraform -chdir=infra init -lockfile=readonly -backend=false -input=false
	terraform -chdir=infra validate

airflow-demo:    ## run the DAG once in Docker on a synthetic archive
	docker compose -f docker/docker-compose.yml build
	docker compose -f docker/docker-compose.yml run --rm airflow-dag-test
	docker compose -f docker/docker-compose.yml run --rm shadow-test

secrets:         ## scan the working tree and history for secrets
	gitleaks detect --redact --verbose

"""pv_pit_backtest_dag: the daily run before the JEPX day-ahead gate (10:00 JST on D-1).

    ingest -> validate -> transform -> completeness_check -> gate_check
        -> train -> backtest -> forecast          (forecast inputs made the gate)
        -> fallback_persistence                   (they did not)
    -> report

The DAG holds no business logic and no timestamps of its own. Every task shells out to the
`pvpit` CLI, which is installed in its own virtualenv so the pipeline's dependencies (pandas,
LightGBM, DuckDB) never have to agree with Airflow's. The only thing passed in is the delivery
date; every cutoff is derived from it in SQL, so re-running an old DAG run replays that day.
"""

from __future__ import annotations

import json
import os
import subprocess
from datetime import timedelta

import pendulum
from airflow.sdk import DAG, task

PVPIT_BIN = os.environ.get("PVPIT_BIN", "pvpit")
JST = pendulum.timezone("Asia/Tokyo")


def run_step(name: str, delivery_date: str) -> dict[str, object]:
    """Run one pipeline step and return the JSON object it prints on its last line."""
    completed = subprocess.run(
        [PVPIT_BIN, "step", name, "--delivery-date", delivery_date],
        capture_output=True,
        text=True,
        check=False,
    )
    print(completed.stdout)
    if completed.returncode != 0:
        print(completed.stderr)
        raise RuntimeError(f"pvpit step {name} failed with exit code {completed.returncode}")
    result: dict[str, object] = json.loads(completed.stdout.strip().splitlines()[-1])
    return result


def delivery_date_of(logical_date: pendulum.DateTime) -> str:
    """The run that starts before today's 10:00 JST gate forecasts tomorrow's delivery day."""
    return str(logical_date.in_timezone(JST).add(days=1).to_date_string())


with DAG(
    dag_id="pv_pit_backtest_dag",
    description="Point-in-time PV pipeline: ingest, validate, as-of features, train, backtest, forecast",
    # 09:20 JST leaves 40 minutes before the gate; the SLA below is what protects the bid.
    schedule="20 9 * * *",
    # The first day the forecast archive covers. Airflow creates no tasks for a logical date
    # before this, so it also bounds how far back a replay can go.
    start_date=pendulum.datetime(2026, 5, 13, tz=JST),
    catchup=False,
    max_active_runs=1,
    default_args={"retries": 1, "retry_delay": timedelta(minutes=2)},
    tags=["pv", "point-in-time"],
) as dag:

    @task
    def ingest(logical_date: pendulum.DateTime | None = None) -> dict[str, object]:
        assert logical_date is not None
        return run_step("ingest", delivery_date_of(logical_date))

    @task
    def validate(logical_date: pendulum.DateTime | None = None) -> dict[str, object]:
        assert logical_date is not None
        return run_step("validate", delivery_date_of(logical_date))

    @task
    def transform(logical_date: pendulum.DateTime | None = None) -> dict[str, object]:
        assert logical_date is not None
        return run_step("transform", delivery_date_of(logical_date))

    # No retries: missing cells in a run that did arrive mean a corrupt load, and retrying a
    # corrupt load only delays the page.
    @task(retries=0)
    def completeness_check(logical_date: pendulum.DateTime | None = None) -> dict[str, object]:
        assert logical_date is not None
        return run_step("completeness", delivery_date_of(logical_date))

    @task.branch
    def gate_check(logical_date: pendulum.DateTime | None = None) -> str:
        """Lateness is not an error. If the forecast inputs are not complete as of the gate,
        skip the model and serve persistence, so there is always a bid on time."""
        assert logical_date is not None
        result = run_step("gate", delivery_date_of(logical_date))
        return "train" if result["model_ready"] else "fallback_persistence"

    @task
    def train(logical_date: pendulum.DateTime | None = None) -> dict[str, object]:
        assert logical_date is not None
        return run_step("train", delivery_date_of(logical_date))

    @task
    def backtest(logical_date: pendulum.DateTime | None = None) -> dict[str, object]:
        assert logical_date is not None
        return run_step("backtest", delivery_date_of(logical_date))

    @task
    def forecast(logical_date: pendulum.DateTime | None = None) -> dict[str, object]:
        assert logical_date is not None
        return run_step("forecast", delivery_date_of(logical_date))

    @task
    def fallback_persistence(logical_date: pendulum.DateTime | None = None) -> dict[str, object]:
        assert logical_date is not None
        return run_step("fallback", delivery_date_of(logical_date))

    @task(trigger_rule="none_failed_min_one_success")
    def report(
        model_forecast: dict[str, object] | None = None,
        fallback_forecast: dict[str, object] | None = None,
        backtest_summary: dict[str, object] | None = None,
    ) -> dict[str, object]:
        served = model_forecast or fallback_forecast or {}
        summary: dict[str, object] = {
            "path": "model" if model_forecast else "persistence_fallback",
            "forecast": served,
            "backtest": backtest_summary,
        }
        print(json.dumps(summary, indent=2))
        return summary

    checked = ingest() >> validate() >> transform() >> completeness_check()
    branch = gate_check()
    trained = train()
    tested = backtest()
    served_by_model = forecast()
    served_by_fallback = fallback_persistence()

    checked >> branch >> [trained, served_by_fallback]
    trained >> tested >> served_by_model
    report(model_forecast=served_by_model, fallback_forecast=served_by_fallback, backtest_summary=tested)

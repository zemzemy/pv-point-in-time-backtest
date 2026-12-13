"""pv_pit_backtest_dag: the daily run before the JEPX day-ahead gate (10:00 JST on D-1).

    ingest -> validate -> transform -> completeness_check -> gate_check
        -> train -> forecast                      (forecast inputs made the gate)
                 -> backtest                      (diagnostic, never in the way of the forecast)
        -> fallback_persistence                   (they did not)
    forecast / fallback_persistence -> rescue_persistence   (only if a forecast-path task failed)
    -> report

There are two different reasons to serve persistence, and they are kept apart. Late inputs
are normal: the branch takes the fallback and the run is green. A failed task is not normal:
the rescue task writes a fallback forecast if the warehouse can still be read and the prediction
table can still be written, and the run ends red.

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


def delivery_date_of(logical_date: pendulum.DateTime | None) -> str:
    """The run that starts before today's 10:00 JST gate forecasts tomorrow's delivery day.

    Assumes Airflow 3's default for cron schedules, where the logical date is the moment the run
    is triggered (not the start of a data interval)."""
    if logical_date is None:
        raise ValueError("this DAG needs a logical date: it decides the delivery day and every cutoff")
    return str(logical_date.in_timezone(JST).add(days=1).to_date_string())


# Seconds between attempts. Overridable so the orchestration test does not sit out two minutes.
RETRY_DELAY = timedelta(seconds=int(os.environ.get("PVPIT_RETRY_DELAY_SECONDS", "120")))

with DAG(
    dag_id="pv_pit_backtest_dag",
    description="Point-in-time PV pipeline: ingest, validate, as-of features, train, backtest, forecast",
    # 09:20 JST leaves 40 minutes before the gate. The timeout below stops one stuck task from
    # eating them, and a forecast-path task that fails or times out routes to rescue_persistence. Nothing here
    # checks the clock against the gate: that alert belongs to the scheduler in production.
    schedule="20 9 * * *",
    # The first day the forecast archive covers. Airflow creates no tasks for a logical date
    # before this, so it also bounds how far back a replay can go.
    start_date=pendulum.datetime(2026, 5, 13, tz=JST),
    catchup=False,
    max_active_runs=1,
    default_args={"retries": 1, "retry_delay": RETRY_DELAY, "execution_timeout": timedelta(minutes=10)},
    tags=["pv", "point-in-time"],
) as dag:

    @task
    def ingest(logical_date: pendulum.DateTime | None = None) -> dict[str, object]:
        return run_step("ingest", delivery_date_of(logical_date))

    @task
    def validate(logical_date: pendulum.DateTime | None = None) -> dict[str, object]:
        return run_step("validate", delivery_date_of(logical_date))

    @task
    def transform(logical_date: pendulum.DateTime | None = None) -> dict[str, object]:
        return run_step("transform", delivery_date_of(logical_date))

    # No retries: missing cells in a run that did arrive mean a corrupt load, and retrying a
    # corrupt load only delays the page.
    @task(retries=0)
    def completeness_check(logical_date: pendulum.DateTime | None = None) -> dict[str, object]:
        return run_step("completeness", delivery_date_of(logical_date))

    @task.branch
    def gate_check(logical_date: pendulum.DateTime | None = None) -> str:
        """Lateness is not an error. If the forecast inputs are not complete as of the gate,
        skip the model and serve persistence, so the day still has a forecast. (The deadline itself
        is not enforced here.)"""
        result = run_step("gate", delivery_date_of(logical_date))
        return "train" if result["model_ready"] else "fallback_persistence"

    @task
    def train(logical_date: pendulum.DateTime | None = None) -> dict[str, object]:
        return run_step("train", delivery_date_of(logical_date))

    @task
    def backtest(logical_date: pendulum.DateTime | None = None) -> dict[str, object]:
        return run_step("backtest", delivery_date_of(logical_date))

    @task
    def forecast(logical_date: pendulum.DateTime | None = None) -> dict[str, object]:
        return run_step("forecast", delivery_date_of(logical_date))

    @task
    def fallback_persistence(logical_date: pendulum.DateTime | None = None) -> dict[str, object]:
        return run_step("fallback", delivery_date_of(logical_date))

    # Runs only when a forecast task failed or never got to run because something before it
    # failed (a source outage that broke the load, a training error, a timeout). It reads the
    # warehouse as the last good run left it.
    @task(trigger_rule="one_failed")
    def rescue_persistence(logical_date: pendulum.DateTime | None = None) -> dict[str, object]:
        return run_step("fallback", delivery_date_of(logical_date))

    @task(trigger_rule="all_done", retries=0)
    def report(
        model_forecast: dict[str, object] | None = None,
        fallback_forecast: dict[str, object] | None = None,
        rescue_forecast: dict[str, object] | None = None,
        backtest_summary: dict[str, object] | None = None,
    ) -> dict[str, object]:
        served = model_forecast or fallback_forecast or rescue_forecast
        if model_forecast:
            path = "model"
        elif fallback_forecast:
            path = "persistence_fallback"
        else:
            path = "persistence_after_failure"
        summary: dict[str, object] = {"path": path, "forecast": served, "backtest": backtest_summary}
        print(json.dumps(summary, indent=2))
        # This is the only leaf task, so it decides the colour of the run: a forecast written
        # by the rescue, or a missing backtest, must not look like a normal day.
        if served is None:
            raise RuntimeError("no forecast was written for this delivery day")
        if rescue_forecast and not (model_forecast or fallback_forecast):
            raise RuntimeError("a task failed: the forecast for this delivery day was written by persistence")
        if model_forecast and backtest_summary is None:
            raise RuntimeError("the forecast was served by the model, but the diagnostic backtest failed")
        return summary

    checked = ingest() >> validate() >> transform() >> completeness_check()
    branch = gate_check()
    trained = train()
    tested = backtest()
    served_by_model = forecast()
    served_by_fallback = fallback_persistence()
    rescued = rescue_persistence()

    checked >> branch >> [trained, served_by_fallback]
    # The backtest is a diagnostic: it runs beside the forecast, never in front of it.
    trained >> [served_by_model, tested]
    [served_by_model, served_by_fallback] >> rescued
    report(
        model_forecast=served_by_model,
        fallback_forecast=served_by_fallback,
        rescue_forecast=rescued,
        backtest_summary=tested,
    )

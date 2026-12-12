"""Pipeline steps. Each one is a plain function of an Engine, so the Airflow DAG, the CLI and
the tests all call the same code."""

from __future__ import annotations

from datetime import date, datetime

import pandas as pd

from pvpit.engine import Engine, sql_text
from pvpit.frames import cell, to_date
from pvpit.ingest.load import load_actuals, load_nwp, load_prices
from pvpit.seeds import seed


class CompletenessError(RuntimeError):
    """Cells are missing from runs that did arrive: the archive is corrupt, stop the pipeline."""


def step_setup(engine: Engine, live_since: datetime | None = None) -> dict[str, int]:
    engine.bootstrap()
    return seed(engine, live_since)


def step_load(engine: Engine) -> dict[str, dict[str, int]]:
    return {"nwp": load_nwp(engine), "actuals": load_actuals(engine), "prices": load_prices(engine)}


def step_validate(engine: Engine) -> dict[str, int]:
    nwp_rejects = engine.append_select("raw.rejects", sql_text("sql/validate/reject_nwp_forecast.sql"))
    actual_rejects = engine.append_select("raw.rejects", sql_text("sql/validate/reject_area_actual.sql"))
    # Recorded after the rejects are written: a batch only becomes visible to core once its
    # bad rows are already quarantined.
    validated = engine.append_select("raw.batch_validation", sql_text("sql/validate/append_batch_validation.sql"))
    return {"nwp_rejects": nwp_rejects, "actual_rejects": actual_rejects, "batches_validated": validated}


def step_transform(engine: Engine) -> dict[str, int]:
    return {
        "core.nwp_forecast": engine.replace_select(
            "core.nwp_forecast", sql_text("sql/transform/core_nwp_forecast.sql")
        ),
        "core.area_actual": engine.replace_select("core.area_actual", sql_text("sql/transform/core_area_actual.sql")),
        "core.market_price": engine.replace_select(
            "core.market_price", sql_text("sql/transform/core_market_price.sql")
        ),
    }


def archive_span(engine: Engine) -> tuple[date, date]:
    span = engine.query(
        "SELECT CAST(MIN(issue_time) AS DATE) AS first_day, CAST(MAX(issue_time) AS DATE) AS last_day "
        "FROM raw.batch WHERE feed = 'nwp_jma_msm'"
    )
    if span.empty or pd.isna(cell(span, "first_day")):
        raise CompletenessError("no NWP runs have been ingested")
    return to_date(cell(span, "first_day")), to_date(cell(span, "last_day"))


def step_completeness(engine: Engine, first: date | None = None, last: date | None = None) -> pd.DataFrame:
    if first is None or last is None:
        first, last = archive_span(engine)
    grid = engine.query(
        sql_text("sql/checks/completeness_grid.sql"), {"first_issue_date": first, "last_issue_date": last}
    )
    missing = int(grid["missing_cells"].sum())
    if missing:
        worst = grid[grid["missing_cells"] > 0].head(5)
        raise CompletenessError(f"{missing} cells missing from runs that did arrive:\n{worst.to_string(index=False)}")
    return grid


def gate_readiness(engine: Engine, first: date, last: date, clock: str = "day_ahead") -> pd.DataFrame:
    return engine.query(
        sql_text("sql/checks/gate_readiness.sql"),
        {"first_delivery_date": first, "last_delivery_date": last, "clock": clock},
    )

"""The same SQL files on real BigQuery and on DuckDB must give the same rows.

This is the evidence behind running CI and `make demo` on DuckDB: the transpiled SQL is not
assumed to be equivalent, it is compared. Needs a Google Cloud project, so it is skipped unless
PVPIT_RUN_BQ_TESTS=1 (it creates and drops its own prefixed datasets and costs nothing: every
job is capped by maximum_bytes_billed and the data is a few hundred kilobytes).
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path

import pandas as pd
import pytest

from pvpit import pipeline, synthetic
from pvpit.engine import BigQueryEngine, DuckDBEngine, Engine, load_dotenv, sql_text
from pvpit.ingest import load
from tests.helpers import features, jst, plant_nwp_run, settle, utc

pytestmark = pytest.mark.bigquery
LIVE_SINCE = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture(scope="module")
def bigquery() -> Iterator[BigQueryEngine]:
    load_dotenv()
    if os.environ.get("PVPIT_RUN_BQ_TESTS") != "1" or not os.environ.get("PVPIT_BQ_PROJECT"):
        pytest.skip("set PVPIT_RUN_BQ_TESTS=1 and PVPIT_BQ_PROJECT to run against BigQuery")
    engine = BigQueryEngine(os.environ["PVPIT_BQ_PROJECT"], dataset_prefix=f"t{uuid.uuid4().hex[:6]}_")
    try:
        pipeline.step_setup(engine, live_since=LIVE_SINCE)
        yield engine
    finally:
        engine.drop_prefixed_datasets()


def _build(engine: Engine, landing: Path) -> None:
    load.load_nwp(engine, landing)
    load.load_actuals(engine, landing)
    pipeline.step_validate(engine)
    pipeline.step_transform(engine)


def _comparable(frame: pd.DataFrame, keys: list[str]) -> pd.DataFrame:
    """Same values, engine-neutral dtypes: the two clients disagree on dtypes, not on data."""
    out = frame.sort_values(keys).reset_index(drop=True).copy()
    for column in out.columns:
        series = out[column]
        kind = str(series.dtype).lower()
        if isinstance(series.dtype, pd.DatetimeTZDtype):
            out[column] = pd.to_datetime(series, utc=True).astype("datetime64[us, UTC]")
        elif kind.startswith("datetime64") or kind == "dbdate":
            out[column] = pd.to_datetime(series).dt.strftime("%Y-%m-%d")
        elif kind in {"object", "str", "string"}:
            out[column] = series.astype(str)
        elif kind in {"boolean", "bool"}:
            out[column] = series.astype(bool)
        else:
            out[column] = pd.to_numeric(series).astype("float64")
    return out


def test_every_query_returns_the_same_rows_on_both_engines(bigquery: BigQueryEngine, tmp_path: Path) -> None:
    missing = frozenset({datetime(2026, 6, 5, 18, tzinfo=UTC)})
    synthetic.build_archive(tmp_path, date(2026, 6, 1), date(2026, 6, 7), skip_runs=missing)
    duck = DuckDBEngine(":memory:")
    pipeline.step_setup(duck, live_since=LIVE_SINCE)
    _build(duck, tmp_path)
    _build(bigquery, tmp_path)

    for clock in ("day_ahead", "intraday"):
        local = features(duck, date(2026, 6, 3), date(2026, 6, 8), clock)
        cloud = features(bigquery, date(2026, 6, 3), date(2026, 6, 8), clock)
        assert len(local) == 6 * 48
        pd.testing.assert_frame_equal(
            _comparable(local, ["slot_start"]), _comparable(cloud, ["slot_start"]), check_exact=False, rtol=1e-9
        )

    cutoff = {"label_cutoff": jst(2026, 6, 6, 10)}
    labels = (
        "SELECT slot_start, solar_mw, solar_potential_mw, is_curtailed, known_at FROM core.labels_asof(@label_cutoff)"
    )
    pd.testing.assert_frame_equal(
        _comparable(duck.query(labels, cutoff), ["slot_start"]),
        _comparable(bigquery.query(labels, cutoff), ["slot_start"]),
    )

    span = {"first_issue_date": date(2026, 6, 1), "last_issue_date": date(2026, 6, 7)}
    grid_sql = sql_text("sql/checks/completeness_grid.sql")
    local_grid, cloud_grid = duck.query(grid_sql, span), bigquery.query(grid_sql, span)
    pd.testing.assert_frame_equal(_comparable(local_grid, ["issue_time"]), _comparable(cloud_grid, ["issue_time"]))
    assert (local_grid["run_status"] == "never_fetched").sum() == 1


def test_gate_boundary_holds_on_bigquery(bigquery: BigQueryEngine) -> None:
    # August dates, so these planted rows cannot interact with the June archive above.
    plant_nwp_run(bigquery, utc(2026, 8, 8, 18), fetched_at=jst(2026, 8, 9, 9, 59), ghi=111.0)
    plant_nwp_run(bigquery, utc(2026, 8, 8, 21), fetched_at=jst(2026, 8, 9, 10, 1), ghi=999.0)
    settle(bigquery)
    frame = features(bigquery, date(2026, 8, 10))
    daylight = frame[frame["slot_index"].between(12, 30)]
    assert (daylight["ghi_mean"] == 111.0).all(), "the 10:01 run leaked into a 10:00 decision on BigQuery"
    asof = pd.to_datetime(frame["feature_asof_max"], utc=True)
    assert (asof <= pd.to_datetime(frame["decision_ts"], utc=True)).all()


def test_truncate_keeps_the_table_definition(bigquery: BigQueryEngine) -> None:
    pipeline.step_transform(bigquery)
    table = bigquery.client.get_table(bigquery._table_id("core.area_actual"))
    modes = {field.name: field.mode for field in table.schema}
    assert modes["slot_start"] == "REQUIRED" and modes["demand_mw"] == "NULLABLE"
    assert any(field.description for field in table.schema)

"""Planting helpers. Rows are planted through the real staging -> raw SQL, never written into
core directly, so a test exercises the same stamping rules as production ingest."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd

from pvpit import config, pipeline
from pvpit.engine import Engine, sql_text
from pvpit.ingest.load import _batch_frame
from pvpit.ingest.parse import batch_id

JST = ZoneInfo("Asia/Tokyo")
DEFAULT_VALUES = {"shortwave_radiation": 500.0, "cloud_cover": 40.0, "temperature_2m": 15.0, "wind_speed_10m": 10.0}


def jst(year: int, month: int, day: int, hour: int = 0, minute: int = 0, second: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, second, tzinfo=JST).astimezone(UTC)


def utc(year: int, month: int, day: int, hour: int = 0, minute: int = 0, second: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, second, tzinfo=UTC)


def _register_batch(
    engine: Engine,
    this_batch: str,
    feed: str,
    kind: str,
    name: str,
    status: str,
    issue_time: datetime | None,
    rows: int,
    fetched_at: datetime,
) -> None:
    frame = _batch_frame(
        [(this_batch, feed, kind, name, "test://planted", this_batch, status, issue_time, rows, fetched_at)]
    )
    engine.replace_rows("staging.batch", frame)
    engine.append_select("raw.batch", sql_text("sql/ingest/append_batch.sql"))


def plant_nwp_run(
    engine: Engine,
    issue_time: datetime,
    fetched_at: datetime,
    ghi: float | None = 500.0,
    overrides: dict[tuple[str, str, int], float | None] | None = None,
    drop: Iterable[tuple[str, str, int]] = (),
    tag: str = "",
) -> str:
    """A complete run (every location x variable x lead hour) unless cells are dropped.
    `overrides` and `drop` are keyed by (location_id, variable, lead_hour)."""
    dropped = set(drop)
    rows = []
    for location in config.LOCATIONS:
        for variable in config.NWP_VARIABLES:
            for lead in range(1, config.RUN_HORIZON_HOURS[issue_time.hour] + 1):
                key = (location.location_id, variable, lead)
                if key in dropped:
                    continue
                value: float | None = ghi if variable == "shortwave_radiation" else DEFAULT_VALUES[variable]
                if overrides and key in overrides:
                    value = overrides[key]
                rows.append((location.location_id, issue_time + timedelta(hours=lead), variable, value))
    this_batch = batch_id(f"run={issue_time:%Y-%m-%dT%H}{tag}", f"{fetched_at.isoformat()}{ghi}")
    frame = pd.DataFrame(rows, columns=["location_id", "valid_time", "variable", "value"])
    frame.insert(0, "batch_id", this_batch)
    frame.insert(1, "source", config.NWP_SOURCE)
    frame.insert(2, "model", config.NWP_MODEL)
    frame.insert(4, "issue_time", issue_time)
    frame["fetched_at"] = fetched_at
    for column in ("issue_time", "valid_time", "fetched_at"):
        frame[column] = pd.to_datetime(frame[column], utc=True)
    frame["value"] = frame["value"].astype("float64")
    engine.replace_rows("staging.nwp_forecast", frame)
    engine.append_select("raw.nwp_forecast", sql_text("sql/ingest/append_nwp_forecast.sql"))
    _register_batch(
        engine,
        this_batch,
        "nwp_jma_msm",
        "nwp_run",
        f"run={issue_time:%Y-%m-%dT%H}",
        "landed",
        issue_time,
        len(frame),
        fetched_at,
    )
    return this_batch


def plant_missing_run(engine: Engine, issue_time: datetime, fetched_at: datetime) -> None:
    this_batch = batch_id(f"run={issue_time:%Y-%m-%dT%H}", "missing")
    _register_batch(
        engine,
        this_batch,
        "nwp_jma_msm",
        "nwp_run",
        f"run={issue_time:%Y-%m-%dT%H}",
        "provider_missing",
        issue_time,
        0,
        fetched_at,
    )


def plant_actuals(
    engine: Engine,
    slots: Iterable[tuple[datetime, float | None]],
    fetched_at: datetime,
    curtailed: float = 0.0,
    kind: str = "realtime",
) -> str:
    rows = [
        {
            "slot_start": slot_start,
            "demand_mw": 9000.0,
            "solar_mw": solar,
            "solar_curtailed_mw": curtailed,
            "wind_mw": 500.0,
            "wind_curtailed_mw": 0.0,
        }
        for slot_start, solar in slots
    ]
    frame = pd.DataFrame(rows)
    this_batch = batch_id(
        f"actual-{kind}", f"{fetched_at.isoformat()}{len(rows)}{rows[0]['slot_start']}{rows[0]['solar_mw']}"
    )
    frame.insert(0, "batch_id", this_batch)
    frame.insert(1, "area", config.AREA)
    frame["source_kind"] = kind
    frame["source_file"] = "planted.csv"
    frame["fetched_at"] = fetched_at
    for column in ("slot_start", "fetched_at"):
        frame[column] = pd.to_datetime(frame[column], utc=True)
    for column in ("demand_mw", "solar_mw", "solar_curtailed_mw", "wind_mw", "wind_curtailed_mw"):
        frame[column] = frame[column].astype("float64")
    engine.replace_rows("staging.area_actual", frame)
    engine.append_select("raw.area_actual", sql_text("sql/ingest/append_area_actual.sql"))
    _register_batch(engine, this_batch, "actual_tohoku", kind, "planted", "landed", None, len(frame), fetched_at)
    return this_batch


def plant_actual_day(engine: Engine, day: date, solar: float, fetched_at: datetime, kind: str = "realtime") -> str:
    """All 48 slots of a JST delivery day with one constant value (easy to recognise in asserts)."""
    start = jst(day.year, day.month, day.day)
    return plant_actuals(engine, [(start + timedelta(minutes=30 * i), solar) for i in range(48)], fetched_at, kind=kind)


def settle(engine: Engine) -> None:
    pipeline.step_validate(engine)
    pipeline.step_transform(engine)


def features(engine: Engine, first: date, last: date | None = None, clock: str = "day_ahead") -> pd.DataFrame:
    frame = engine.query(
        sql_text("sql/queries/features.sql"),
        {"first_delivery_date": first, "last_delivery_date": last or first, "clock": clock},
    )
    return frame.sort_values(["delivery_date", "slot_index"]).reset_index(drop=True)

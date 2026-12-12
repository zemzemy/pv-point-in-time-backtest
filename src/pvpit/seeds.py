"""Reference tables, generated from config so a number is defined in exactly one place."""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pandas as pd

from pvpit import config
from pvpit.engine import Engine

# Grid-connected solar in the Tohoku network area, month-end, from the TSO's own connection
# statistics (see README "Data licences" for the URL). Used only to normalise errors.
CAPACITY_MW: tuple[tuple[str, float], ...] = (
    ("2024-03-31", 8530.0),
    ("2025-03-31", 9330.0),
    ("2026-03-31", 9820.0),
    ("2026-10-31", 9960.0),
)
LATEST_CAPACITY_MW = CAPACITY_MW[-1][1]
CAPACITY_SOURCE = "Tohoku Electric Power Network, renewable connection status (connected solar), accessed 2026-12-12"

# Physical bounds. Shortwave radiation cannot exceed the solar constant (about 1361 W/m2) at the
# surface by any meaningful margin; the other bounds are generous on purpose, because the job of
# this table is to stop unit mistakes and corrupt payloads, not to second-guess the weather.
VARIABLE_BOUNDS: tuple[tuple[str, str, float, float], ...] = (
    ("shortwave_radiation", "W/m2", 0.0, 1400.0),
    ("cloud_cover", "%", 0.0, 100.0),
    ("temperature_2m", "degC", -50.0, 50.0),
    ("wind_speed_10m", "km/h", 0.0, 250.0),
)


def seed_frames(live_since: datetime | None = None, backfill_until: datetime | None = None) -> dict[str, pd.DataFrame]:
    live = pd.Timestamp(live_since or config.archive_live_since())
    backfill_end = pd.Timestamp(backfill_until or config.archive_backfill_until(live.to_pydatetime()))
    first_day, last_day = date(2024, 1, 1), date(2027, 12, 31)
    days = [first_day + timedelta(days=i) for i in range((last_day - first_day).days + 1)]
    offsets = sorted(365 * year + shift for year in (1, 2) for shift in range(-15, 16))
    return {
        "ref.location": pd.DataFrame(
            [(x.location_id, x.prefecture, x.latitude, x.longitude) for x in config.LOCATIONS],
            columns=["location_id", "prefecture", "latitude", "longitude"],
        ),
        "ref.variable": pd.DataFrame(VARIABLE_BOUNDS, columns=["variable", "unit", "min_value", "max_value"]),
        "ref.actual_bound": pd.DataFrame(
            [
                # Small negatives are real in the preliminary feed (night-time metering noise).
                ("solar_mw", -0.01 * LATEST_CAPACITY_MW, 1.05 * LATEST_CAPACITY_MW),
                ("solar_curtailed_mw", 0.0, LATEST_CAPACITY_MW),
            ],
            columns=["measure", "min_value", "max_value"],
        ),
        "ref.run_schedule": pd.DataFrame(
            sorted(config.RUN_HORIZON_HOURS.items()), columns=["run_hour_utc", "horizon_hours"]
        ),
        "ref.lead_hour": pd.DataFrame({"lead_hour": range(1, max(config.RUN_HORIZON_HOURS.values()) + 1)}),
        "ref.delivery_slot": pd.DataFrame({"slot_index": range(48)}),
        "ref.calendar_day": pd.DataFrame({"calendar_date": days}),
        "ref.lag_day": pd.DataFrame({"lag_days": range(1, 10)}),
        "ref.climatology_offset": pd.DataFrame({"offset_days": offsets}),
        "ref.availability_model": pd.DataFrame(
            [
                (
                    "nwp_jma_msm",
                    int(config.NWP_MODELLED_LATENCY.total_seconds() // 60),
                    live,
                    backfill_end,
                    "Open-Meteo meta.json on 2026-12-12: run available 3h30m after initialisation; +1h margin",
                ),
                (
                    "actual_tohoku",
                    int(config.ACTUAL_MODELLED_PUBLICATION_LAG.total_seconds() // 60),
                    live,
                    backfill_end,
                    "TSO same-day file on 2026-12-12: slot published 12-42 min after it ended; modelled as 60 min",
                ),
            ],
            columns=["feed", "modelled_lag_minutes", "live_since", "backfill_until", "evidence"],
        ),
        "ref.capacity": pd.DataFrame(
            [(date.fromisoformat(d), mw, CAPACITY_SOURCE) for d, mw in CAPACITY_MW],
            columns=["as_of_date", "capacity_mw", "source"],
        ),
    }


def seed(engine: Engine, live_since: datetime | None = None, backfill_until: datetime | None = None) -> dict[str, int]:
    frames = seed_frames(live_since, backfill_until)
    return {table: engine.replace_rows(table, frame) for table, frame in frames.items()}

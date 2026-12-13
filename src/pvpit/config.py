"""Static configuration: the area, the NWP grid points, and the two availability models.

Everything a reviewer might challenge ("why 4h30m?") lives here with its source, so the SQL
and the pipeline never hard-code a number that needs defending.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

AREA = "tohoku"
# Open-Meteo area code used in the TSO's file names (eria_jukyu_YYYYMM_02.csv).
TOHOKU_AREA_CODE = "02"

NWP_SOURCE = "open-meteo-single-runs"
NWP_MODEL = "jma_msm"
NWP_VARIABLES: tuple[str, ...] = (
    "shortwave_radiation",
    "cloud_cover",
    "temperature_2m",
    "wind_speed_10m",
)

# MSM is initialised every 3 h; 00/12 UTC runs reach 78 h, the others 39 h (verified against
# the Single Runs API on 2026-12-12: non-null hours per run).
RUN_HORIZON_HOURS: dict[int, int] = {0: 78, 12: 78, 18: 39, 21: 39}
ARCHIVED_RUN_HOURS: tuple[int, ...] = tuple(sorted(RUN_HORIZON_HOURS))

# Measured once on 2026-12-12 from https://api.open-meteo.com/data/jma_msm/static/meta.json:
# last_run_availability_time - last_run_initialisation_time = 3 h 30 m. One sample is not a
# distribution, so the model adds a 1 h margin. Erring late costs freshness and some coverage; erring early
# is leakage.
NWP_MEASURED_LATENCY = timedelta(hours=3, minutes=30)
NWP_LATENCY_MARGIN = timedelta(hours=1)
NWP_MODELLED_LATENCY = NWP_MEASURED_LATENCY + NWP_LATENCY_MARGIN

# Measured on 2026-12-12 13:44 JST: the TSO's same-day file (Last-Modified 13:42 JST) had the
# 12:30-13:00 slot but not 13:00-13:30, i.e. a slot appears 12-42 min after it ends. Modelled
# as slot end + 1 h.
ACTUAL_MODELLED_PUBLICATION_LAG = timedelta(hours=1)
SLOT_MINUTES = 30

# The first fetch of this archive ran at 2026-12-12 04:52 UTC. Anything that was already public
# before this instant was backfilled, so its availability time is modelled. Anything after it is
# stamped with the time our fetcher actually received it.
ARCHIVE_LIVE_SINCE = datetime(2026, 12, 12, 4, 0, tzinfo=UTC)
# The initial download ran from 04:52 to 06:15 UTC on that day. Only fetches inside this window
# may take a modelled time: an old slot or run first fetched later was not in the archive at the
# gates in between, so back-dating it would change what those gates saw.
BACKFILL_WINDOW = timedelta(hours=3)

FIRST_ARCHIVED_RUN_DATE = "2026-05-12"
ACTUALS_FIRST_MONTH = "2024-02"


@dataclass(frozen=True)
class Location:
    location_id: str
    prefecture: str
    latitude: float
    longitude: float


# One grid point per prefecture of the Tohoku network area (six Tohoku prefectures + Niigata).
# Prefectural capitals: a transparent, reproducible choice. Capacity-weighted siting would be
# better and is listed under Limitations.
LOCATIONS: tuple[Location, ...] = (
    Location("aomori", "Aomori", 40.82, 140.74),
    Location("morioka", "Iwate", 39.70, 141.15),
    Location("sendai", "Miyagi", 38.27, 140.87),
    Location("akita", "Akita", 39.72, 140.10),
    Location("yamagata", "Yamagata", 38.24, 140.36),
    Location("fukushima", "Fukushima", 37.75, 140.47),
    Location("niigata", "Niigata", 37.90, 139.02),
)


def archive_live_since() -> datetime:
    """Overridable so a simulated archive (CI, the Airflow demo) can declare its own start."""
    override = os.environ.get("PVPIT_LIVE_SINCE")
    return datetime.fromisoformat(override) if override else ARCHIVE_LIVE_SINCE


def archive_backfill_until(live_since: datetime | None = None) -> datetime:
    override = os.environ.get("PVPIT_BACKFILL_UNTIL")
    if override:
        return datetime.fromisoformat(override)
    return (live_since or archive_live_since()) + BACKFILL_WINDOW


def repo_root() -> Path:
    """The checkout when run from source; PVPIT_HOME when installed into an image."""
    home = os.environ.get("PVPIT_HOME")
    return Path(home) if home else Path(__file__).resolve().parents[2]


def data_dir() -> Path:
    override = os.environ.get("PVPIT_DATA_DIR")
    return Path(override) if override else repo_root() / "data"


def landing_dir() -> Path:
    return data_dir() / "landing"

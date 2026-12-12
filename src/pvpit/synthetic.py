"""Synthetic landing zone in the providers' exact file formats.

Used by CI and by the Airflow end-to-end run, where the real sources must not be fetched: the
TSO's terms do not allow its files to be redistributed, and a test suite should not depend on
someone else's server. Everything downstream of the landing zone (parsers, SQL, model, report)
is the production code path. No number produced from this data appears in the README results.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from pvpit import config
from pvpit.features import SOLAR_CONSTANT, cos_zenith
from pvpit.ingest.landing import write_landing
from pvpit.seeds import LATEST_CAPACITY_MW

TOHOKU_HEADER = (
    "DATE,TIME,エリア需要,原子力,火力(LNG),火力(石炭),火力(石油),火力(その他),火力出力制御量,水力,地熱,バイオマス,"
    "バイオマス出力制御量,太陽光発電実績,太陽光出力制御量,風力発電実績,風力出力制御量,揚水,蓄電池,連系線,その他,合計"
)


def _clearness(day: date, seed: int) -> float:
    """One sky state per day, reproducible from the date alone."""
    rng = np.random.default_rng(seed * 100_003 + day.toordinal())
    return float(rng.uniform(0.25, 0.95))


def _clear_sky(times: pd.Series) -> np.ndarray:
    clear: np.ndarray = np.clip(cos_zenith(times).to_numpy(), 0.0, None) * SOLAR_CONSTANT * 0.75
    return clear


def write_run(landing: Path, issue_time: datetime, fetched_at: datetime, seed: int = 7) -> Path:
    hours = [issue_time + timedelta(hours=h) for h in range(168)]
    horizon = config.RUN_HORIZON_HOURS[issue_time.hour]
    # Radiation stamped HH:00 is the mean of the preceding hour: evaluate the sun at HH-0:30.
    mid_hour = pd.Series(pd.to_datetime([h - timedelta(minutes=30) for h in hours], utc=True))
    clear = _clear_sky(mid_hour)
    rng = np.random.default_rng(seed + int(issue_time.timestamp()) % 1_000_003)
    payload = []
    for index, location in enumerate(config.LOCATIONS):
        sky = np.array([_clearness((h + timedelta(hours=9)).date(), seed) for h in hours])
        # Forecast error grows with lead time, so fresher runs really are better.
        noise = rng.normal(0.0, 0.03 + 0.002 * np.arange(168))
        ghi = np.clip(clear * np.clip(sky + noise + 0.02 * (index - 3), 0.05, 1.0), 0.0, None).round(1)

        def series(values: np.ndarray, first_lead: int) -> list[float | None]:
            return [float(v) if first_lead <= lead <= horizon else None for lead, v in enumerate(values)]

        payload.append(
            {
                "latitude": location.latitude,
                "longitude": location.longitude,
                "hourly_units": {"time": "iso8601"},
                "hourly": {
                    "time": [h.strftime("%Y-%m-%dT%H:%M") for h in hours],
                    "shortwave_radiation": series(ghi, 1),
                    "cloud_cover": series(np.clip((1 - sky) * 110, 0, 100).round(0), 0),
                    "temperature_2m": series((12 + 8 * np.sin(np.arange(168) / 24 * 2 * np.pi)).round(1), 0),
                    "wind_speed_10m": series(np.abs(rng.normal(12, 4, 168)).round(1), 0),
                },
            }
        )
    path = landing / "openmeteo" / config.NWP_MODEL / f"run={issue_time:%Y-%m-%dT%H}" / "response.json"
    write_landing(path, json.dumps(payload).encode(), "synthetic://open-meteo", 200, "synthetic")
    _restamp(path, fetched_at)
    return path


def write_actual_day(landing: Path, day: date, fetched_at: datetime, seed: int = 7, kind: str = "daily") -> Path:
    start = datetime(day.year, day.month, day.day, tzinfo=UTC) - timedelta(hours=9)
    slots = [start + timedelta(minutes=30 * i) for i in range(48)]
    mid = pd.Series(pd.to_datetime([s + timedelta(minutes=15) for s in slots], utc=True))
    rng = np.random.default_rng(seed + day.toordinal())
    share = _clear_sky(mid) / 1000.0 * (_clearness(day, seed) + rng.normal(0, 0.03, 48)).clip(0.05, 1.0) * 0.8
    solar = (share * LATEST_CAPACITY_MW).round(0)
    lines = ["単位[MW平均],,,供給力", TOHOKU_HEADER]
    for slot, value in zip(slots, solar, strict=True):
        local = slot + timedelta(hours=9)
        # Mild curtailment at spring-like peaks keeps the masking code exercised.
        curtailed = max(0.0, value - 0.62 * LATEST_CAPACITY_MW)
        cells = [
            f"{local.year}/{local.month}/{local.day}",
            f"{local.hour}:{local.minute:02d}",
            "9000",
            "0",
            "2000",
            "3000",
            "0",
            "300",
            "0",
            "900",
            "150",
            "800",
            "0",
            f"{value - curtailed:.0f}",
            f"{curtailed:.0f}",
            "500",
            "0",
            "0",
            "0",
            "-1000",
            "5",
            "9000",
        ]
        lines.append(",".join(cells))
    name = f"realtime_jukyu_{day:%Y%m%d}"
    stamp = fetched_at.strftime("%Y%m%dT%H%M%SZ")
    path = landing / "tohoku" / kind / name / f"fetched={stamp}" / f"{name}_02.csv"
    write_landing(path, "\r\n".join(lines).encode("cp932"), "synthetic://tohoku", 200, "synthetic")
    _restamp(path, fetched_at)
    return path


def _restamp(path: Path, fetched_at: datetime) -> None:
    """The landing writer stamps the wall clock; a simulated history needs simulated fetch times."""
    sidecar = path.with_name(path.name + ".fetch.json")
    record = json.loads(sidecar.read_text(encoding="utf-8"))
    record["fetched_at"] = fetched_at.isoformat(timespec="seconds")
    sidecar.write_text(json.dumps(record, indent=2), encoding="utf-8")


def build_archive(
    landing: Path, first: date, last: date, seed: int = 7, skip_runs: frozenset[datetime] = frozenset()
) -> int:
    """A live-looking history: each run fetched 4 h after initialisation, each day's actuals
    fetched at 01:00 JST the next day."""
    files = 0
    day = first
    while day <= last:
        for hour in config.ARCHIVED_RUN_HOURS:
            issue_time = datetime(day.year, day.month, day.day, hour, tzinfo=UTC)
            if issue_time in skip_runs:
                continue
            write_run(landing, issue_time, issue_time + timedelta(hours=4), seed)
            files += 1
        published = datetime(day.year, day.month, day.day, 16, tzinfo=UTC)  # 01:00 JST next day
        write_actual_day(landing, day, published, seed)
        files += 1
        day += timedelta(days=1)
    return files

"""Feature access. The only way features reach Python is `core.asof_features` (SQL). This
module adds columns that are pure functions of the slot's own timestamp (sun position), which
cannot leak because they need no data at all."""

from __future__ import annotations

from datetime import date, datetime

import numpy as np
import pandas as pd

from pvpit.engine import Engine, sql_text

# Rough centre of the network area; only used for sun geometry.
AREA_LATITUDE = 38.9
AREA_LONGITUDE = 140.4
SOLAR_CONSTANT = 1361.0

FEATURE_COLUMNS: tuple[str, ...] = (
    "slot_index",
    "decision_lead_hours",
    "nwp_lead_hours",
    "ghi_mean",
    "ghi_min",
    "ghi_max",
    "ghi_aomori",
    "ghi_morioka",
    "ghi_sendai",
    "ghi_akita",
    "ghi_yamagata",
    "ghi_fukushima",
    "ghi_niigata",
    "cloud_mean",
    "temp_mean",
    "wind_mean",
    "persistence_mw",
    "persistence_age_hours",
    "same_slot_mean_7_mw",
    "climatology_mw",
    "cos_zenith",
    "clearness",
    "doy_sin",
    "doy_cos",
)


def cos_zenith(when_utc: pd.Series, latitude: float = AREA_LATITUDE, longitude: float = AREA_LONGITUDE) -> pd.Series:
    """Cosine of the solar zenith angle (Spencer 1971 series, accurate to a fraction of a degree)."""
    doy = when_utc.dt.day_of_year.to_numpy(dtype="float64")
    minutes = (when_utc.dt.hour * 60 + when_utc.dt.minute).to_numpy(dtype="float64")
    gamma = 2 * np.pi / 365.0 * (doy - 1 + (minutes / 60.0 - 12) / 24.0)
    equation_of_time = 229.18 * (
        0.000075
        + 0.001868 * np.cos(gamma)
        - 0.032077 * np.sin(gamma)
        - 0.014615 * np.cos(2 * gamma)
        - 0.040849 * np.sin(2 * gamma)
    )
    declination = (
        0.006918
        - 0.399912 * np.cos(gamma)
        + 0.070257 * np.sin(gamma)
        - 0.006758 * np.cos(2 * gamma)
        + 0.000907 * np.sin(2 * gamma)
        - 0.002697 * np.cos(3 * gamma)
        + 0.00148 * np.sin(3 * gamma)
    )
    true_solar_minutes = minutes + equation_of_time + 4.0 * longitude
    hour_angle = np.radians(true_solar_minutes / 4.0 - 180.0)
    lat = np.radians(latitude)
    value = np.sin(lat) * np.sin(declination) + np.cos(lat) * np.cos(declination) * np.cos(hour_angle)
    return pd.Series(value, index=when_utc.index)


def add_time_features(frame: pd.DataFrame) -> pd.DataFrame:
    out = frame.copy()
    slot_start = pd.to_datetime(out["slot_start"], utc=True)
    out["cos_zenith"] = cos_zenith(slot_start + pd.Timedelta(minutes=15)).clip(lower=0.0)
    top_of_atmosphere = SOLAR_CONSTANT * out["cos_zenith"]
    # Forecast irradiance as a share of what a clear, airless sky would give: separates
    # "cloudy noon" from "clear late afternoon", which raw W/m2 cannot.
    out["clearness"] = (out["ghi_mean"] / top_of_atmosphere.where(top_of_atmosphere > 50.0)).clip(upper=1.5)
    angle = 2 * np.pi * slot_start.dt.day_of_year / 365.25
    out["doy_sin"] = np.sin(angle)
    out["doy_cos"] = np.cos(angle)
    return out


def load_features(engine: Engine, first: date, last: date, clock: str) -> pd.DataFrame:
    frame = engine.query(
        sql_text("sql/queries/features.sql"),
        {"first_delivery_date": first, "last_delivery_date": last, "clock": clock},
    )
    return add_time_features(frame)


def load_training_set(engine: Engine, first: date, last: date, clock: str, label_cutoff: datetime) -> pd.DataFrame:
    frame = engine.query(
        sql_text("sql/queries/training_set.sql"),
        {"first_delivery_date": first, "last_delivery_date": last, "clock": clock, "label_cutoff": label_cutoff},
    )
    return add_time_features(frame)

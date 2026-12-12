"""The SQL clock against Python's zoneinfo, at the places calendars break."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta

import pandas as pd
import pytest

from pvpit.engine import Engine
from tests.helpers import JST, features, plant_nwp_run, settle, utc

EDGE_DAYS = [
    date(2026, 6, 1),  # month start: slot 0 is 15:00 UTC on 31 May
    date(2026, 6, 30),  # month end
    date(2026, 12, 31),  # year end
    date(2027, 1, 1),  # new year: the gate is on 31 Dec, slot 0 is 15:00 UTC on 31 Dec
    date(2024, 2, 29),  # leap day
    date(2024, 3, 1),  # day after a leap day: the gate is on 29 Feb
]


@pytest.mark.parametrize("delivery", EDGE_DAYS)
def test_slots_and_gate_match_zoneinfo(engine: Engine, delivery: date) -> None:
    frame = features(engine, delivery)
    assert len(frame) == 48
    midnight_jst = datetime.combine(delivery, time(0), tzinfo=JST)
    expected_slots = [(midnight_jst + timedelta(minutes=30 * i)).astimezone(UTC) for i in range(48)]
    expected_gate = datetime.combine(delivery - timedelta(days=1), time(10), tzinfo=JST).astimezone(UTC)
    assert list(pd.to_datetime(frame["slot_start"], utc=True)) == expected_slots
    assert (pd.to_datetime(frame["decision_ts"], utc=True) == expected_gate).all()
    assert frame["decision_lead_hours"].min() == 14.0 and frame["decision_lead_hours"].max() == 37.5


def test_1500_utc_is_the_date_rollover(engine: Engine) -> None:
    """14:30 UTC is the last slot of one JST day, 15:00 UTC the first slot of the next."""
    frame = features(engine, date(2026, 12, 31), date(2027, 1, 1))
    slot = pd.to_datetime(frame["slot_start"], utc=True)
    last_of_year = frame[slot == utc(2026, 12, 31, 14, 30)].iloc[0]
    first_of_year = frame[slot == utc(2026, 12, 31, 15, 0)].iloc[0]
    assert (str(last_of_year["delivery_date"])[:10], last_of_year["slot_index"]) == ("2026-12-31", 47)
    assert (str(first_of_year["delivery_date"])[:10], first_of_year["slot_index"]) == ("2027-01-01", 0)
    # Half an hour apart in time, a full day apart in decision time.
    assert first_of_year["decision_ts"] - last_of_year["decision_ts"] == timedelta(days=1)


def test_both_half_hour_slots_read_the_same_hourly_forecast(engine: Engine) -> None:
    issue = utc(2026, 6, 8, 18)
    # Lead 9 is valid 03:00 UTC = the mean over 02:00-03:00 UTC = slots 11:00 and 11:30 JST.
    plant_nwp_run(
        engine,
        issue,
        fetched_at=utc(2026, 6, 8, 22),
        ghi=100.0,
        overrides={
            (loc, "shortwave_radiation", 9 + 24): 640.0
            for loc in ("aomori", "morioka", "sendai", "akita", "yamagata", "fukushima", "niigata")
        },
    )
    settle(engine)
    frame = features(engine, date(2026, 6, 10)).set_index("slot_index")
    assert frame.loc[22, "ghi_mean"] == 640.0 and frame.loc[23, "ghi_mean"] == 640.0
    assert frame.loc[21, "ghi_mean"] == 100.0 and frame.loc[24, "ghi_mean"] == 100.0


def test_intraday_clock_closes_one_hour_before_each_slot(engine: Engine) -> None:
    frame = features(engine, date(2026, 12, 31), clock="intraday")
    lead = pd.to_datetime(frame["slot_start"], utc=True) - pd.to_datetime(frame["decision_ts"], utc=True)
    assert (lead == timedelta(hours=1)).all()

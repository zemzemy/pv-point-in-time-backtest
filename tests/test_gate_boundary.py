"""Leakage tests at the gate: 09:59 JST is in, 10:01 JST is out, for forecasts and for actuals."""

from __future__ import annotations

from datetime import date, timedelta

import pandas as pd

from pvpit.engine import Engine
from pvpit.seeds import seed
from tests.helpers import features, jst, plant_actual_day, plant_actuals, plant_nwp_run, settle, utc

DELIVERY = date(2026, 6, 10)
GATE = jst(2026, 6, 9, 10, 0)  # 10:00 JST on D-1


def test_gate_is_0100_utc_on_the_previous_day() -> None:
    assert utc(2026, 6, 9, 1, 0) == GATE


def test_forecast_available_at_0959_is_used_and_1001_is_not(engine: Engine) -> None:
    # The archive is live, so a row counts from its fetch time, or from the modelled time if that
    # is later. The second run is fetched at 10:01 and its modelled time is 10:30; the exact
    # boundary is pinned by the next test.
    plant_nwp_run(engine, utc(2026, 6, 8, 18), fetched_at=jst(2026, 6, 9, 9, 59), ghi=111.0)
    plant_nwp_run(engine, utc(2026, 6, 8, 21), fetched_at=jst(2026, 6, 9, 10, 1), ghi=999.0)
    settle(engine)
    frame = features(engine, DELIVERY)
    daylight = frame[frame["slot_index"].between(12, 30)]
    assert (daylight["ghi_mean"] == 111.0).all(), "the 10:01 run leaked into a 10:00 decision"
    assert (pd.to_datetime(daylight["nwp_issue_time"], utc=True) == utc(2026, 6, 8, 18)).all()


def test_forecast_available_exactly_at_the_gate_is_used(engine: Engine) -> None:
    plant_nwp_run(engine, utc(2026, 6, 8, 12), fetched_at=jst(2026, 6, 9, 9, 0), ghi=111.0)
    plant_nwp_run(engine, utc(2026, 6, 8, 18), fetched_at=jst(2026, 6, 9, 10, 0, 0), ghi=222.0)
    # The provider reprocessed the same run and we fetched the new copy one second after the gate.
    plant_nwp_run(engine, utc(2026, 6, 8, 18), fetched_at=jst(2026, 6, 9, 10, 0, 1), ghi=999.0, tag="reprocessed")
    settle(engine)
    frame = features(engine, DELIVERY)
    # The 18 UTC run reaches 18:00 JST on D: every daylight slot takes the copy that arrived at 10:00:00.
    assert (frame[frame["slot_index"].between(12, 30)]["ghi_mean"] == 222.0).all()
    assert 999.0 not in set(frame["ghi_mean"].dropna())


def test_backfilled_run_uses_modelled_latency_not_fetch_time(engine: Engine) -> None:
    # The archive only went live in December; these June runs were public long before that, so
    # the fetch time says nothing and issue_time + 4h30m applies.
    seed(engine, live_since=utc(2026, 12, 12, 4))
    backfill = utc(2026, 12, 12, 5)
    plant_nwp_run(engine, utc(2026, 6, 8, 18), fetched_at=backfill, ghi=111.0)  # available 22:30 UTC -> in
    plant_nwp_run(engine, utc(2026, 6, 8, 21), fetched_at=backfill, ghi=999.0)  # available 01:30 UTC -> out
    settle(engine)
    frame = features(engine, DELIVERY)
    assert set(frame["ghi_mean"].dropna()) == {111.0}
    raw = engine.query("SELECT DISTINCT issue_time, available_at, availability_basis FROM raw.nwp_forecast ORDER BY 1")
    assert list(raw["availability_basis"]) == ["modelled", "modelled"]
    lag = pd.to_datetime(raw["available_at"], utc=True) - pd.to_datetime(raw["issue_time"], utc=True)
    assert (lag == timedelta(hours=4, minutes=30)).all()


def test_actual_known_at_0959_is_used_and_1001_is_not(engine: Engine) -> None:
    plant_nwp_run(engine, utc(2026, 6, 8, 18), fetched_at=jst(2026, 6, 9, 9, 0))
    # 13:00 JST slot two days before delivery, first seen at 09:59 on D-1 ...
    slot_d2 = jst(2026, 6, 8, 13, 0)
    plant_actuals(engine, [(slot_d2, 4000.0)], fetched_at=jst(2026, 6, 9, 9, 59))
    # ... and a revision of the same slot that only arrived at 10:01.
    plant_actuals(engine, [(slot_d2, 7777.0)], fetched_at=jst(2026, 6, 9, 10, 1))
    settle(engine)
    row = features(engine, DELIVERY).set_index("slot_index").loc[26]
    assert row["persistence_mw"] == 4000.0, "a revision published after the gate leaked into persistence"
    assert row["persistence_age_hours"] == 48


def test_persistence_takes_the_most_recent_slot_already_published(engine: Engine) -> None:
    plant_nwp_run(engine, utc(2026, 6, 8, 18), fetched_at=jst(2026, 6, 9, 9, 0))
    plant_actual_day(engine, date(2026, 6, 8), solar=2000.0, fetched_at=jst(2026, 6, 9, 0, 30))
    # D-1 itself, but only the slots that have finished and been published before the gate.
    morning = [(jst(2026, 6, 9) + timedelta(minutes=30 * i), 3000.0) for i in range(17)]  # 00:00 .. 08:00
    plant_actuals(engine, morning, fetched_at=jst(2026, 6, 9, 9, 30))
    settle(engine)
    frame = features(engine, DELIVERY).set_index("slot_index")
    assert frame.loc[10, "persistence_mw"] == 3000.0 and frame.loc[10, "persistence_age_hours"] == 24
    assert frame.loc[26, "persistence_mw"] == 2000.0 and frame.loc[26, "persistence_age_hours"] == 48


def test_every_feature_row_is_older_than_its_decision(engine: Engine) -> None:
    for day in range(5, 10):
        plant_nwp_run(engine, utc(2026, 6, day, 12), fetched_at=utc(2026, 6, day, 16))
        plant_nwp_run(engine, utc(2026, 6, day, 18), fetched_at=utc(2026, 6, day, 22))
        plant_nwp_run(engine, utc(2026, 6, day, 21), fetched_at=utc(2026, 6, day + 1, 1, 30))
        plant_actual_day(engine, date(2026, 6, day), solar=100.0 * day, fetched_at=jst(2026, 6, day + 1, 1))
    settle(engine)
    for clock in ("day_ahead", "intraday"):
        frame = features(engine, date(2026, 6, 7), date(2026, 6, 11), clock)
        assert len(frame) == 5 * 48
        asof = pd.to_datetime(frame["feature_asof_max"], utc=True)
        decision = pd.to_datetime(frame["decision_ts"], utc=True)
        assert (asof <= decision).all()


def test_stale_run_counts_as_missing(engine: Engine) -> None:
    # The only run is 37 h old at the gate: older than the 30 h limit, so the model is not ready.
    plant_nwp_run(engine, utc(2026, 6, 7, 12), fetched_at=utc(2026, 6, 7, 16))
    settle(engine)
    frame = features(engine, DELIVERY)
    assert not frame["nwp_complete"].any()
    assert frame["ghi_mean"].isna().all()

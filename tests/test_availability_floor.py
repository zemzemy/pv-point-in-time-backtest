"""History and live operation must stamp availability by the same rule.

The backfill gives a forecast run issue time + 4 h 30 min and an actual slot end + 1 h. A live
fetch can arrive earlier than that. If the live row took its fetch time, the live gate could
serve a forecast run that no training row ever used, and the model would get lead times it
never saw. So a live row is never available earlier than the backfill rule says. A fetch that
arrives later than the rule still counts from the fetch: that is real lateness.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pandas as pd

from pvpit import pipeline
from pvpit.engine import DuckDBEngine, Engine
from tests.helpers import features, jst, plant_actuals, plant_nwp_run, settle, utc

DELIVERY = date(2026, 6, 10)
RUN_18 = utc(2026, 6, 8, 18)  # 03:00 JST on D-1
RUN_21 = utc(2026, 6, 8, 21)  # 06:00 JST on D-1


def test_live_run_fetched_before_the_gate_but_inside_the_modelled_lag_is_not_used(engine: Engine) -> None:
    plant_nwp_run(engine, RUN_18, fetched_at=jst(2026, 6, 9, 7, 30), ghi=111.0)
    # Fetched 3 h 40 min after issue, twenty minutes before the gate. History says 10:30.
    plant_nwp_run(engine, RUN_21, fetched_at=jst(2026, 6, 9, 9, 40), ghi=999.0)
    settle(engine)
    frame = features(engine, DELIVERY)
    assert set(frame["ghi_mean"].dropna()) == {111.0}, "a run the backfill never serves was served live"
    raw = engine.query(
        "SELECT DISTINCT issue_time, fetched_at, available_at, availability_basis FROM raw.nwp_forecast ORDER BY 1"
    )
    assert list(raw["availability_basis"]) == ["observed", "observed_floored"]
    assert list(pd.to_datetime(raw["available_at"], utc=True)) == [jst(2026, 6, 9, 7, 30), jst(2026, 6, 9, 10, 30)]
    # The observed fetch time stays in the archive: it is the evidence for tuning the rule later.
    assert pd.to_datetime(raw["fetched_at"], utc=True)[1] == jst(2026, 6, 9, 9, 40)


def test_live_actual_fetched_early_is_known_at_the_modelled_time(engine: Engine) -> None:
    early = jst(2026, 6, 9, 9, 0)  # ends 09:30, fetched 20 min later
    late = jst(2026, 6, 9, 8, 0)  # ends 08:30, fetched at 11:00
    plant_actuals(engine, [(early, 3000.0)], fetched_at=jst(2026, 6, 9, 9, 50))
    plant_actuals(engine, [(late, 2000.0)], fetched_at=jst(2026, 6, 9, 11, 0))
    raw = engine.query("SELECT slot_start, known_at, knowledge_basis FROM raw.area_actual ORDER BY slot_start")
    assert list(raw["knowledge_basis"]) == ["observed", "observed_floored"]
    assert list(pd.to_datetime(raw["known_at"], utc=True)) == [jst(2026, 6, 9, 11, 0), jst(2026, 6, 9, 10, 30)]


def _plant_same_inputs(target: Engine, run_fetch: timedelta | datetime, slot_fetch: timedelta | datetime) -> None:
    """Two runs and the morning actuals of D-2 and D-1. A timedelta is a lag after issue time or
    slot end (live); a datetime is one download for everything (backfill)."""
    for issue, ghi in ((RUN_18, 111.0), (RUN_21, 222.0)):
        fetched = issue + run_fetch if isinstance(run_fetch, timedelta) else run_fetch
        plant_nwp_run(target, issue, fetched_at=fetched, ghi=ghi)
    for day in (8, 9):
        for index in range(14, 20):  # slots starting 07:00 .. 09:30 JST
            start = jst(2026, 6, day) + timedelta(minutes=30 * index)
            end = start + timedelta(minutes=30)
            fetched = end + slot_fetch if isinstance(slot_fetch, timedelta) else slot_fetch
            plant_actuals(target, [(start, 1000.0 * day + index)], fetched_at=fetched)
    settle(target)


def test_live_and_backfilled_archives_give_the_same_features(engine: Engine) -> None:
    # Live: every run arrives 3 h 35 min after issue and every slot 15 min after it ends, so the
    # 21 UTC run and the 09:00 slot of D-1 are both in hand before the 10:00 gate.
    _plant_same_inputs(engine, run_fetch=timedelta(hours=3, minutes=35), slot_fetch=timedelta(minutes=15))
    backfilled = DuckDBEngine(":memory:")
    try:
        pipeline.step_setup(backfilled, live_since=utc(2026, 12, 12, 4))
        _plant_same_inputs(backfilled, run_fetch=utc(2026, 12, 12, 5), slot_fetch=utc(2026, 12, 12, 5))
        pd.testing.assert_frame_equal(features(engine, DELIVERY), features(backfilled, DELIVERY))
    finally:
        backfilled.con.close()


def test_second_copy_fetched_before_the_modelled_time_waits_too_and_then_wins(engine: Engine) -> None:
    plant_nwp_run(engine, RUN_18, fetched_at=jst(2026, 6, 9, 7, 30), ghi=111.0)
    plant_nwp_run(engine, RUN_21, fetched_at=jst(2026, 6, 9, 9, 35), ghi=222.0)
    # The provider reprocessed the run; the new copy was fetched at 09:50, still before the gate.
    plant_nwp_run(engine, RUN_21, fetched_at=jst(2026, 6, 9, 9, 50), ghi=333.0, tag="reprocessed")
    settle(engine)
    day_ahead = features(engine, DELIVERY)
    assert set(day_ahead["ghi_mean"].dropna()) == {111.0}, "a re-fetch counted before the first copy of its run did"
    # Both copies count from 10:30. Only the later fetch can ever be the answer, so it alone is kept.
    kept = engine.query(
        "SELECT DISTINCT value FROM core.nwp_forecast WHERE variable = 'shortwave_radiation' AND value != 111.0"
    )
    assert list(kept["value"]) == [333.0]
    intraday = features(engine, DELIVERY, clock="intraday")
    assert (intraday[intraday["slot_index"].between(12, 24)]["ghi_mean"] == 333.0).all()


def test_two_copies_of_a_slot_inside_the_modelled_lag_resolve_to_the_later_fetch(engine: Engine) -> None:
    plant_nwp_run(engine, RUN_18, fetched_at=jst(2026, 6, 9, 7, 30))
    at_the_gate = jst(2026, 6, 9, 8, 30)  # ends 09:00, counts from 10:00
    plant_actuals(engine, [(at_the_gate, 3000.0)], fetched_at=jst(2026, 6, 9, 9, 15))
    plant_actuals(engine, [(at_the_gate, 3100.0)], fetched_at=jst(2026, 6, 9, 9, 45))
    after_the_gate = jst(2026, 6, 9, 9, 0)  # ends 09:30, counts from 10:30
    plant_actuals(engine, [(after_the_gate, 5000.0)], fetched_at=jst(2026, 6, 9, 9, 40))
    plant_actuals(engine, [(after_the_gate, 5100.0)], fetched_at=jst(2026, 6, 9, 9, 55))
    settle(engine)
    frame = features(engine, DELIVERY).set_index("slot_index")
    assert frame.loc[17, "persistence_mw"] == 3100.0
    assert frame.loc[17, "persistence_age_hours"] == 24
    assert pd.isna(frame.loc[18, "persistence_mw"]), "a re-fetch counted before the first copy of its slot did"
    kept = engine.query("SELECT solar_mw FROM core.area_actual ORDER BY slot_start")
    assert list(kept["solar_mw"]) == [3100.0, 5100.0]

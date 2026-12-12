"""Replaying a past decision must give the same features no matter what arrived afterwards."""

from __future__ import annotations

from datetime import date, timedelta

import pandas as pd

from pvpit import backtest, model
from pvpit.engine import Engine, sql_text
from pvpit.features import add_time_features, load_training_set
from pvpit.seeds import seed
from tests.helpers import features, jst, plant_actual_day, plant_actuals, plant_nwp_run, settle, utc


def _plant_day(engine: Engine, day: int, ghi: float) -> None:
    plant_nwp_run(engine, utc(2026, 6, day, 12), fetched_at=utc(2026, 6, day, 16), ghi=ghi)
    plant_nwp_run(engine, utc(2026, 6, day, 18), fetched_at=utc(2026, 6, day, 22), ghi=ghi + 5)
    plant_actual_day(engine, date(2026, 6, day), solar=10.0 * ghi, fetched_at=jst(2026, 6, day + 1, 1))


def test_features_for_a_past_gate_do_not_change_when_newer_data_arrives(engine: Engine) -> None:
    for day in range(1, 9):
        _plant_day(engine, day, ghi=300.0 + 10 * day)
    settle(engine)
    delivery = date(2026, 6, 10)  # gate 10:00 JST on 9 June
    at_decision_time = features(engine, delivery)

    # Everything below happens after that gate.
    _plant_day(engine, 9, ghi=800.0)
    _plant_day(engine, 10, ghi=900.0)
    plant_nwp_run(engine, utc(2026, 6, 8, 21), fetched_at=utc(2026, 6, 9, 1, 30), ghi=999.0)
    # The TSO silently revises a day that the original decision used for persistence.
    plant_actual_day(engine, date(2026, 6, 8), solar=1.0, fetched_at=jst(2026, 6, 20, 9), kind="monthly")
    # A late re-fetch of a run the decision used, with different numbers.
    plant_nwp_run(engine, utc(2026, 6, 8, 18), fetched_at=utc(2026, 7, 1), ghi=1.0, tag="-refetch")
    settle(engine)

    replayed = features(engine, delivery)
    pd.testing.assert_frame_equal(at_decision_time, replayed)
    assert set(at_decision_time["persistence_mw"].dropna()) <= {3800.0, 3700.0}


def test_labels_are_bitemporal(engine: Engine) -> None:
    slot = jst(2026, 6, 8, 12, 0)
    plant_actuals(engine, [(slot, 5000.0)], fetched_at=jst(2026, 6, 8, 13, 30))
    plant_actuals(engine, [(slot, 5200.0)], fetched_at=jst(2026, 7, 26, 9, 0), kind="monthly")
    settle(engine)

    def label_at(cutoff: object) -> float:
        frame = engine.query("SELECT solar_potential_mw FROM core.labels_asof(@cutoff)", {"cutoff": cutoff})  # type: ignore[dict-item]
        return float(frame.loc[0, "solar_potential_mw"])

    assert label_at(jst(2026, 6, 9, 10)) == 5000.0
    assert label_at(jst(2026, 7, 27, 10)) == 5200.0
    versions = engine.query("SELECT solar_mw, knowledge_basis FROM raw.area_actual ORDER BY known_at")
    assert list(versions["solar_mw"]) == [5000.0, 5200.0], "the superseded version must stay in raw"
    assert list(versions["knowledge_basis"]) == ["observed", "observed_refetch"]


def test_training_set_only_contains_labels_published_by_the_cutoff(engine: Engine) -> None:
    for day in range(1, 9):
        _plant_day(engine, day, ghi=300.0 + 10 * day)
    settle(engine)
    cutoff = backtest.first_gate(engine, date(2026, 6, 8), "day_ahead")  # 10:00 JST on 7 June
    training = load_training_set(engine, date(2026, 6, 3), date(2026, 6, 7), "day_ahead", cutoff)
    assert (pd.to_datetime(training["label_known_at"], utc=True) <= cutoff).all()
    # 6 June was published at 01:00 on the 7th (in); 7 June had not been published yet (out).
    days = set(pd.to_datetime(training["delivery_date"]).dt.date)
    assert date(2026, 6, 6) in days and date(2026, 6, 7) not in days


def test_training_and_prediction_are_repeatable(engine: Engine) -> None:
    for day in range(1, 29):
        _plant_day(engine, day, ghi=200.0 + 20 * (day % 7))
    settle(engine)
    cutoff = backtest.first_gate(engine, date(2026, 6, 25), "day_ahead")
    training = load_training_set(engine, date(2026, 6, 3), date(2026, 6, 24), "day_ahead", cutoff)
    test = add_time_features(features(engine, date(2026, 6, 25), date(2026, 6, 27)))
    first = model.predict(model.train(training), test)
    second = model.predict(model.train(training), test)
    pd.testing.assert_series_equal(first, second)
    assert first.between(0, 9960).all()
    assert training["delivery_date"].nunique() >= 20


def test_first_copy_fetched_after_the_backfill_is_not_back_dated(engine: Engine) -> None:
    # Found in review: "public before go-live" alone decided the modelled stamp, so an old slot
    # or run first downloaded days later was back-dated into gates that never had it.
    seed(engine, live_since=utc(2026, 12, 12, 4))
    old_slot = jst(2026, 12, 8, 13, 0)
    plant_actuals(engine, [(old_slot, 4000.0)], fetched_at=utc(2026, 12, 12, 5))  # in the backfill
    late = utc(2026, 12, 20, 0, 30)
    plant_actuals(engine, [(old_slot + timedelta(minutes=30), 7777.0)], fetched_at=late)
    plant_nwp_run(engine, utc(2026, 12, 8, 21), fetched_at=utc(2026, 12, 25))
    actual = engine.query("SELECT solar_mw, known_at, knowledge_basis FROM raw.area_actual ORDER BY slot_start")
    assert list(actual["knowledge_basis"]) == ["modelled", "observed"]
    assert pd.Timestamp(actual["known_at"].iloc[1]) == late
    run = engine.query("SELECT DISTINCT available_at, availability_basis FROM raw.nwp_forecast")
    assert list(run["availability_basis"]) == ["observed"]
    assert pd.Timestamp(run["available_at"].iloc[0]) == utc(2026, 12, 25)
    settle(engine)
    labels = engine.query(
        sql_text("sql/queries/label_at.sql"), {"label_cutoff": utc(2026, 12, 9, 1), "slot_start": old_slot}
    )
    assert list(labels["solar_mw"]) == [4000.0], "a slot first fetched on 20 Dec leaked into the 9 Dec cutoff"


def test_two_copies_published_at_the_same_instant_resolve_the_same_way_every_time(engine: Engine) -> None:
    # Fetch times are whole seconds: two files holding the same slot can land in the same one.
    slot = jst(2026, 6, 8, 12, 0)
    same_second = jst(2026, 6, 8, 14, 0)
    first = plant_actuals(engine, [(slot, 4000.0)], fetched_at=same_second, kind="monthly")
    second = plant_actuals(engine, [(slot, 4100.0)], fetched_at=same_second, kind="daily")
    settle(engine)
    expected = 4100.0 if second > first else 4000.0
    for _ in range(3):
        label = engine.query(
            sql_text("sql/queries/label_at.sql"), {"label_cutoff": jst(2026, 6, 9, 10), "slot_start": slot}
        )
        assert list(label["solar_mw"]) == [expected]
    # Noon on 10 June is decided at 10:00 on the 9th: the newest published noon is the 8th.
    frame = features(engine, date(2026, 6, 10))
    noon = frame[pd.to_datetime(frame["slot_start"], utc=True) == slot + timedelta(days=2)].iloc[0]
    assert noon["persistence_mw"] == expected

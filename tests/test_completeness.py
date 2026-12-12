"""Completeness grid and the deadline fallback."""

from __future__ import annotations

from datetime import date

import pandas as pd
import pytest

from pvpit import backtest, model, pipeline
from pvpit.engine import Engine
from pvpit.features import add_time_features, load_training_set
from tests.helpers import features, jst, plant_actual_day, plant_missing_run, plant_nwp_run, settle, utc

DAY = date(2026, 6, 8)


def test_complete_archive_passes(engine: Engine) -> None:
    for hour in (0, 12, 18, 21):
        plant_nwp_run(engine, utc(2026, 6, 8, hour), fetched_at=utc(2026, 6, 9, 3))
    settle(engine)
    grid = pipeline.step_completeness(engine, DAY, DAY)
    assert list(grid["run_status"]) == ["landed"] * 4
    assert list(grid["expected_cells"]) == [78 * 28, 78 * 28, 39 * 28, 39 * 28]
    assert int(grid["missing_cells"].sum()) == 0 and int(grid["rejected_cells"].sum()) == 0


def test_missing_cells_in_a_landed_run_fail_fast(engine: Engine) -> None:
    plant_nwp_run(
        engine,
        utc(2026, 6, 8, 18),
        fetched_at=utc(2026, 6, 8, 22),
        drop=[("sendai", "shortwave_radiation", 5), ("akita", "cloud_cover", 6)],
    )
    settle(engine)
    with pytest.raises(pipeline.CompletenessError, match="2 cells missing"):
        pipeline.step_completeness(engine, DAY, DAY)


def test_rejected_cells_are_reported_but_do_not_fail(engine: Engine) -> None:
    plant_nwp_run(
        engine,
        utc(2026, 6, 8, 18),
        fetched_at=utc(2026, 6, 8, 22),
        overrides={("sendai", "shortwave_radiation", 5): 9999.0},
    )
    settle(engine)
    grid = pipeline.step_completeness(engine, DAY, DAY).set_index("issue_time")
    row = grid.loc[pd.Timestamp(utc(2026, 6, 8, 18))]
    assert (row["rejected_cells"], row["missing_cells"]) == (1, 0)


def test_a_run_the_provider_never_delivered_is_lateness_not_corruption(engine: Engine) -> None:
    plant_nwp_run(engine, utc(2026, 6, 8, 12), fetched_at=utc(2026, 6, 8, 16))
    plant_missing_run(engine, utc(2026, 6, 8, 18), fetched_at=utc(2026, 6, 8, 23))
    settle(engine)
    grid = pipeline.step_completeness(engine, DAY, DAY).set_index("issue_time")
    assert grid.loc[pd.Timestamp(utc(2026, 6, 8, 18)), "run_status"] == "provider_missing"
    assert grid.loc[pd.Timestamp(utc(2026, 6, 8, 21)), "run_status"] == "never_fetched"
    # The decision still has the 12 UTC run, so the model stays ready.
    ready = pipeline.gate_readiness(engine, date(2026, 6, 10), date(2026, 6, 10))
    assert bool(ready.loc[0, "model_ready"])


def test_gate_fallback_serves_persistence_when_nwp_misses_the_deadline(engine: Engine) -> None:
    # Three weeks with forecasts, so a model can be trained.
    for day in range(1, 22):
        plant_nwp_run(engine, utc(2026, 6, day, 12), fetched_at=utc(2026, 6, day, 16), ghi=300.0 + 15 * (day % 5))
        plant_actual_day(
            engine, date(2026, 6, day), solar=1000.0 + 100 * (day % 5), fetched_at=jst(2026, 6, day + 1, 1)
        )
    # 22 June: actuals keep arriving, but the only forecast lands at 10:01 JST on the 23rd.
    plant_actual_day(engine, date(2026, 6, 22), solar=4321.0, fetched_at=jst(2026, 6, 23, 1))
    plant_nwp_run(engine, utc(2026, 6, 22, 18), fetched_at=jst(2026, 6, 23, 10, 1), ghi=700.0)
    settle(engine)

    delivery = date(2026, 6, 24)  # gate 10:00 JST on 23 June
    ready = pipeline.gate_readiness(engine, delivery, delivery)
    assert not bool(ready.loc[0, "model_ready"]) and int(ready.loc[0, "slots_with_complete_nwp"]) == 0

    cutoff = backtest.first_gate(engine, delivery, "day_ahead")
    training = load_training_set(engine, date(2026, 6, 3), date(2026, 6, 23), "day_ahead", cutoff)
    predictions = backtest.predict_fold(model.train(training), add_time_features(features(engine, delivery)))
    served = predictions[predictions["model_name"] == "lightgbm"]
    assert set(served["served_by"]) == {"persistence"}, "the model must not serve without its inputs"
    assert set(served["prediction_mw"]) == {4321.0}

    # One minute earlier and the same run would have made the gate.
    plant_nwp_run(engine, utc(2026, 6, 22, 12), fetched_at=jst(2026, 6, 23, 9, 59), ghi=700.0)
    settle(engine)
    assert bool(pipeline.gate_readiness(engine, delivery, delivery).loc[0, "model_ready"])
    predictions = backtest.predict_fold(model.train(training), add_time_features(features(engine, delivery)))
    assert set(predictions[predictions["model_name"] == "lightgbm"]["served_by"]) == {"model"}


def test_fallback_chain_ends_in_climatology_then_zero(engine: Engine) -> None:
    frame = pd.DataFrame({"persistence_mw": [10.0, None, None], "climatology_mw": [5.0, 5.0, None]})
    value, rung = model.fallback_chain(frame)
    assert list(value) == [10.0, 5.0, 0.0]
    assert list(rung) == ["persistence", "climatology", "zero"]

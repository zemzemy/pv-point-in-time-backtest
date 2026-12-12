"""Physical-bound checks: bad rows go to raw.rejects, stay in raw as evidence, never reach core."""

from __future__ import annotations

from datetime import date

from pvpit import pipeline
from pvpit.engine import Engine
from tests.helpers import features, jst, plant_actuals, plant_nwp_run, settle, utc

ISSUE = utc(2026, 6, 8, 18)


def _rules(engine: Engine) -> dict[str, int]:
    frame = engine.query("SELECT rule, COUNT(*) AS n FROM raw.rejects GROUP BY rule")
    return dict(zip(frame["rule"], frame["n"].astype(int), strict=True))


def test_bad_forecast_cells_are_quarantined(engine: Engine) -> None:
    plant_nwp_run(
        engine,
        ISSUE,
        fetched_at=utc(2026, 6, 8, 22),
        overrides={
            ("sendai", "shortwave_radiation", 30): 1500.0,  # above the solar constant
            ("sendai", "shortwave_radiation", 31): -5.0,
            ("akita", "cloud_cover", 30): 140.0,
            ("niigata", "temperature_2m", 30): None,
        },
    )
    settle(engine)
    assert _rules(engine) == {"out_of_physical_bounds": 3, "null_value": 1}
    raw = int(engine.query("SELECT COUNT(*) AS n FROM raw.nwp_forecast").loc[0, "n"])
    core = int(engine.query("SELECT COUNT(*) AS n FROM core.nwp_forecast").loc[0, "n"])
    assert raw - core == 4, "rejected rows stay in raw as evidence and are absent from core"
    bad = engine.query("SELECT COUNT(*) AS n FROM core.nwp_forecast WHERE value > 1400 OR value < -50 OR value IS NULL")
    assert int(bad.loc[0, "n"]) == 0


def test_a_slot_with_a_rejected_cell_is_not_model_ready(engine: Engine) -> None:
    # Lead 30 of the 18 UTC run is valid 00:00 UTC on D = slots 08:00 and 08:30 JST.
    plant_nwp_run(
        engine, ISSUE, fetched_at=utc(2026, 6, 8, 22), overrides={("sendai", "shortwave_radiation", 30): 1500.0}
    )
    settle(engine)
    frame = features(engine, date(2026, 6, 10)).set_index("slot_index")
    assert not frame.loc[16, "nwp_complete"] and not frame.loc[17, "nwp_complete"]
    assert frame.loc[18, "nwp_complete"]
    assert frame.loc[16, "nwp_cells"] == 27


def test_bad_actuals_are_quarantined(engine: Engine) -> None:
    fetched = jst(2026, 6, 9, 9, 0)
    plant_actuals(engine, [(jst(2026, 6, 8, 12, 0), 4000.0)], fetched)
    plant_actuals(engine, [(jst(2026, 6, 8, 12, 30), 50_000.0)], fetched)  # five times the installed capacity
    plant_actuals(engine, [(jst(2026, 6, 8, 13, 0), -900.0)], fetched)
    plant_actuals(engine, [(jst(2026, 6, 8, 13, 10), 4000.0)], fetched)  # not on the 30-minute grid
    plant_actuals(engine, [(jst(2026, 6, 9, 12, 0), 4000.0)], fetched)  # a slot that had not happened yet
    plant_actuals(engine, [(jst(2026, 6, 8, 14, 0), None)], fetched)
    settle(engine)
    assert _rules(engine) == {
        "solar_out_of_physical_bounds": 2,
        "slot_not_on_30_minute_grid": 1,
        "slot_ends_after_fetch": 1,
        "null_solar": 1,
    }
    core = engine.query("SELECT solar_mw FROM core.area_actual")
    assert list(core["solar_mw"]) == [4000.0]


def test_small_negative_night_values_are_floored_not_rejected(engine: Engine) -> None:
    plant_actuals(engine, [(jst(2026, 6, 8, 23, 0), -3.0)], jst(2026, 6, 9, 9, 0))
    settle(engine)
    assert _rules(engine) == {}
    assert float(engine.query("SELECT solar_mw FROM core.area_actual").loc[0, "solar_mw"]) == 0.0
    assert float(engine.query("SELECT solar_mw FROM raw.area_actual").loc[0, "solar_mw"]) == -3.0


def test_validation_is_idempotent(engine: Engine) -> None:
    plant_nwp_run(
        engine, ISSUE, fetched_at=utc(2026, 6, 8, 22), overrides={("sendai", "shortwave_radiation", 30): 1500.0}
    )
    first = pipeline.step_validate(engine)
    second = pipeline.step_validate(engine)
    assert first["nwp_rejects"] == 1 and first["batches_validated"] == 1
    assert second == {"nwp_rejects": 0, "actual_rejects": 0, "batches_validated": 0}


def test_unvalidated_batches_are_invisible_downstream(engine: Engine) -> None:
    plant_nwp_run(engine, ISSUE, fetched_at=utc(2026, 6, 8, 22))
    pipeline.step_transform(engine)  # transform without validate
    assert int(engine.query("SELECT COUNT(*) AS n FROM core.nwp_forecast").loc[0, "n"]) == 0

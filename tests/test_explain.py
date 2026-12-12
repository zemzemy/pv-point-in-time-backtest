"""`pvpit asof` must describe exactly what the as-of function returned, nothing it worked out itself."""

from __future__ import annotations

from datetime import date

from pvpit import explain
from pvpit.engine import Engine
from tests.helpers import jst, plant_nwp_run, settle, utc

DELIVERY = date(2026, 6, 10)


def test_asof_report_names_the_run_the_gate_used_and_not_the_later_one(engine: Engine) -> None:
    plant_nwp_run(engine, utc(2026, 6, 8, 18), fetched_at=jst(2026, 6, 9, 9, 59))
    plant_nwp_run(engine, utc(2026, 6, 8, 21), fetched_at=jst(2026, 6, 9, 10, 1))
    settle(engine)
    text = explain.describe(engine, DELIVERY, "day_ahead")
    assert "decision time      2026-06-09 10:00" in text
    assert "run issued 2026-06-09 03:00" in text, "the 18 UTC run was available at 09:59 and must be named"
    assert "run issued 2026-06-09 06:00" not in text, "the 21 UTC run arrived at 10:01 and must not appear"
    assert "nothing published yet" in text  # no actuals were planted, so there is no persistence value
    assert "newer than their decision: 0 of 48" in text

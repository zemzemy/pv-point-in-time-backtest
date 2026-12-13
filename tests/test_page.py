"""`pvpit page` draws what the as-of functions answered and what the reports say. It may not
work out what a gate saw by itself, may not disagree with the published numbers, and may not
write to the warehouse or load anything from the network."""

from __future__ import annotations

import json
import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from pvpit import backtest, page, pipeline, report, synthetic
from pvpit.engine import DuckDBEngine, Engine
from pvpit.ingest import load
from tests.helpers import features, jst, plant_actual_day, plant_actuals, plant_nwp_run, settle, utc

DELIVERY = date(2026, 6, 10)
GATE = jst(2026, 6, 9, 10)
RUN_18 = utc(2026, 6, 8, 18)
RUN_21 = utc(2026, 6, 8, 21)
REPORT_TIME = jst(2026, 6, 12)
WINDOW = (date(2026, 6, 3), date(2026, 6, 24), date(2026, 6, 29))


def _iso(moment: datetime) -> str:
    return pd.Timestamp(moment).tz_convert("UTC").isoformat()


def test_the_gate_view_marks_the_run_the_function_used_and_not_the_later_one(engine: Engine) -> None:
    plant_nwp_run(engine, RUN_18, fetched_at=jst(2026, 6, 9, 9, 59))
    plant_nwp_run(engine, RUN_21, fetched_at=jst(2026, 6, 9, 10, 1))
    settle(engine)
    view = page.gate_view(engine, DELIVERY, REPORT_TIME)
    assert view["gate"] == _iso(GATE)
    runs = {row["issue_time"]: row for row in view["runs"]}
    assert set(runs) == {_iso(RUN_18), _iso(RUN_21)}
    # The 18 UTC run reaches 39 hours ahead: 18:00 on the delivery day, so 36 of its 48 slots.
    assert runs[_iso(RUN_18)]["used_slots"] == 36
    assert runs[_iso(RUN_21)]["used_slots"] == 0, "it arrived at 10:01: the function never returned it"
    # Stamps are drawn as the archive holds them: the later of the fetch and issue time + 4 h 30.
    assert runs[_iso(RUN_18)]["available_at"] == _iso(jst(2026, 6, 9, 9, 59))
    assert runs[_iso(RUN_21)]["available_at"] == _iso(jst(2026, 6, 9, 10, 30))
    asked = {_iso(value) for value in features(engine, DELIVERY)["nwp_issue_time"].dropna()}
    assert {issue for issue, row in runs.items() if row["used_slots"]} == asked


def test_a_run_fetched_again_after_the_gate_is_still_drawn_where_it_first_became_usable(engine: Engine) -> None:
    plant_nwp_run(engine, RUN_18, fetched_at=jst(2026, 6, 9, 9, 59))
    plant_nwp_run(engine, RUN_18, fetched_at=jst(2026, 6, 9, 12, 0), tag="again")
    settle(engine)
    view = page.gate_view(engine, DELIVERY, REPORT_TIME)
    (run,) = view["runs"]
    assert run["used_slots"] == 36
    assert run["available_at"] == _iso(jst(2026, 6, 9, 9, 59)), "a used run must never be drawn after the gate"
    assert run["last_available_at"] == _iso(jst(2026, 6, 9, 12, 0))


def test_every_run_the_function_can_return_is_inside_the_drawn_window(engine: Engine) -> None:
    # The as-of function ignores runs issued more than 30 h before the gate; the timeline starts 34 h before it.
    oldest_usable = utc(2026, 6, 8, 0)  # 09:00 JST on 8 June, 25 h before the gate
    plant_nwp_run(engine, oldest_usable, fetched_at=oldest_usable + timedelta(hours=4, minutes=30))
    settle(engine)
    view = page.gate_view(engine, DELIVERY, REPORT_TIME)
    assert [run["issue_time"] for run in view["runs"]] == [_iso(oldest_usable)]
    assert view["runs"][0]["used_slots"] > 0
    assert pd.Timestamp(view["window_start"]) <= pd.Timestamp(view["runs"][0]["issue_time"])
    assert pd.Timestamp(view["window_start"]) == pd.Timestamp(jst(2026, 6, 8))


def test_the_gate_view_takes_known_actuals_from_the_label_function(engine: Engine) -> None:
    plant_nwp_run(engine, RUN_18, fetched_at=jst(2026, 6, 9, 9, 59))
    plant_actual_day(engine, date(2026, 6, 8), 1000.0, fetched_at=jst(2026, 6, 9, 1))
    morning = [(jst(2026, 6, 9, 6) + timedelta(minutes=30 * i), 2000.0) for i in range(4)]  # 06:00 to 07:30
    plant_actuals(engine, morning, fetched_at=jst(2026, 6, 9, 9, 30))
    plant_actual_day(engine, date(2026, 6, 9), 3000.0, fetched_at=jst(2026, 6, 10, 1))
    settle(engine)
    view = page.gate_view(engine, DELIVERY, REPORT_TIME)
    slots = {row["slot_start"]: row for row in view["actuals"]}
    at_gate = {start for start, row in slots.items() if row["at_gate"]}
    asked = engine.query("SELECT slot_start FROM core.labels_asof(@label_cutoff)", {"label_cutoff": GATE})
    assert at_gate == {_iso(value) for value in asked["slot_start"]}
    assert len(at_gate) == 48 + 4
    early = slots[_iso(jst(2026, 6, 9, 6))]
    assert (early["at_gate"], early["gate_mw"], early["final_mw"]) == (True, 2000.0, 3000.0), "revised after the gate"
    late = slots[_iso(jst(2026, 6, 9, 12))]
    assert (late["at_gate"], late["gate_mw"], late["final_mw"]) == (False, None, 3000.0)
    # What is drawn for a slot the gate knew is the gate's version, never a later revision.
    assert (early["shown_mw"], late["shown_mw"]) == (2000.0, 3000.0)
    assert view["persistence_age_hours"] == [24, 48], "the four morning slots have a 24 h old value"


@pytest.fixture(scope="module")
def archive(tmp_path_factory: pytest.TempPathFactory) -> DuckDBEngine:
    landing = tmp_path_factory.mktemp("landing")
    synthetic.build_archive(landing, date(2026, 6, 1), date(2026, 6, 30))
    engine = DuckDBEngine(":memory:")
    pipeline.step_setup(engine, live_since=datetime(2026, 1, 1, tzinfo=UTC))
    load.load_nwp(engine, landing)
    load.load_actuals(engine, landing)
    pipeline.step_validate(engine)
    pipeline.step_transform(engine)
    return engine


@pytest.fixture(scope="module")
def published(archive: DuckDBEngine) -> dict[str, Any]:
    """A walk-forward report as `pvpit backtest` writes it, for a run stored in the warehouse."""
    result = backtest.run_backtest(archive, "day_ahead", *WINDOW, fold_days=3)
    metrics = backtest.per_slot_metrics(archive, result.run_id)
    return {
        "run_id": result.run_id,
        "engine": "duckdb",
        "clock": "day_ahead",
        "test_first": str(WINDOW[1]),
        "test_last": str(WINDOW[2]),
        "test_days": 6,
        "capacity_mw": 9960.0,
        "sun_up_hours_jst": report.sun_up_hours(metrics),
        "slice_fingerprint": result.slice_fingerprint,
        "asof_audit": backtest.asof_audit(archive, "day_ahead", WINDOW[0], WINDOW[2]),
        "overall_sun_up": json.loads(report.overall(metrics, sun_up_only=True).to_json(orient="records")),
    }


def _counts(engine: DuckDBEngine) -> list[int]:
    tables = ("raw.batch", "raw.nwp_forecast", "raw.area_actual", "core.nwp_forecast", "serving.prediction")
    return [int(engine.query(f"SELECT COUNT(*) AS n FROM {table}")["n"].iloc[0]) for table in tables]


def test_the_page_shows_the_stored_predictions_and_agrees_with_the_report(
    archive: DuckDBEngine, published: dict[str, Any]
) -> None:
    before = _counts(archive)
    data = page.collect(archive, published, sensitivity=None)
    assert _counts(archive) == before, "the page only reads"
    assert [day["delivery_date"] for day in data["days"]] == [str(WINDOW[1] + timedelta(days=i)) for i in range(6)]
    stored = archive.query(
        "SELECT slot_start, prediction_mw FROM serving.prediction "
        "WHERE run_id = @run_id AND model_name = 'lightgbm' ORDER BY slot_start",
        {"run_id": published["run_id"]},
    )
    shown = [slot["lightgbm_mw"] for day in data["days"] for slot in day["slots"]]
    assert shown == pytest.approx(stored["prediction_mw"].tolist(), abs=0.05)
    assert all(len(day["slots"]) == 48 and len(day["gate"]["runs"]) > 0 for day in data["days"])
    headline = {row["model"]: row["nMAE_potential"] for row in published["overall_sun_up"]}
    for name in ("lightgbm", "persistence", "climatology"):
        daily = [day["nmae"][name] for day in data["days"]]
        assert sum(daily) / len(daily) == pytest.approx(headline[name], abs=1e-9)
    assert data["meta"]["run_id"] == published["run_id"]
    assert data["archive"]["forecast_runs"] == 120


def test_fallback_slots_are_counted_over_the_whole_day_and_over_the_scored_hours() -> None:
    """The headline error counts only the sun-up hours, so a fallback slot at night is not in it."""
    hours = list(range(6, 17))
    night_only = [{"slot": index, "served_by": "persistence" if index < 12 else "model"} for index in range(48)]
    whole, scored = page.served_counts(night_only, hours)
    assert whole == {"persistence": 12, "model": 36}
    assert scored == {"model": 22}
    all_day = [{"slot": index, "served_by": "persistence"} for index in range(48)]
    assert page.served_counts(all_day, hours) == ({"persistence": 48}, {"persistence": 22})


def test_the_page_refuses_numbers_that_differ_from_the_report(archive: DuckDBEngine, published: dict[str, Any]) -> None:
    tampered = json.loads(json.dumps(published))
    tampered["overall_sun_up"][0]["nMAE_potential"] += 0.001
    with pytest.raises(RuntimeError, match="disagree"):
        page.collect(archive, tampered, sensitivity=None)
    without_headline = json.loads(json.dumps(published))
    without_headline["overall_sun_up"] = []
    with pytest.raises(RuntimeError, match="headline"):
        page.collect(archive, without_headline, sensitivity=None)
    with pytest.raises(RuntimeError, match="slices"):
        page.collect(archive, published, sensitivity={"slice_fingerprint": "another-set-of-slices"})
    # A test day whose actuals are not all published at the report time: say so, do not blame a revision.
    with pytest.raises(RuntimeError, match="published"):
        page.collect(archive, published, sensitivity=None, report_time=utc(2026, 6, 29, 3))
    unknown = {**published, "run_id": "day_ahead-not-in-this-warehouse"}
    with pytest.raises(RuntimeError, match="no predictions"):
        page.collect(archive, unknown, sensitivity=None)


def test_the_page_refuses_a_run_with_missing_or_doubled_predictions(
    archive: DuckDBEngine, published: dict[str, Any]
) -> None:
    stored = archive.query(
        "SELECT model_name, slot_start FROM serving.prediction WHERE run_id = @run_id ORDER BY model_name, slot_start",
        {"run_id": published["run_id"]},
    )
    stored["slot_start"] = pd.to_datetime(stored["slot_start"], utc=True)
    days = [WINDOW[1] + timedelta(days=i) for i in range(6)]
    page.check_coverage(stored, days)
    with pytest.raises(RuntimeError, match="48"):
        page.check_coverage(stored.drop(index=stored.index[0]), days)  # one midnight slot gone
    with pytest.raises(RuntimeError, match="48"):
        page.check_coverage(pd.concat([stored, stored.iloc[[5]]]), days)  # one slot twice
    with pytest.raises(RuntimeError, match="48"):
        page.check_coverage(stored[stored["model_name"] != "climatology"], days)  # a whole model gone


def test_the_rendered_page_is_one_file_that_loads_nothing(
    archive: DuckDBEngine, published: dict[str, Any], tmp_path: Path
) -> None:
    report_dir = tmp_path / "reports"
    report_dir.mkdir()
    (report_dir / "day_ahead_walk_forward.json").write_text(json.dumps(published), encoding="utf-8")
    outcome = page.write(archive, report_dir, tmp_path / "out" / "page.html")
    assert outcome["days"] == 6
    html = (tmp_path / "out" / "page.html").read_text(encoding="utf-8")
    assert html.lstrip().lower().startswith("<!doctype html>")
    for loader in ("<script src", "<link", "@import", "url(http", "fetch(", "XMLHttpRequest", "<iframe", "<img"):
        assert loader not in html, f"{loader} would make the page depend on something outside the file"
    assert "innerHTML" not in html, "values are written as text, never parsed as markup"
    # The string checks above are a tripwire. The browser enforces it: no load or connection is allowed at all.
    policy = re.search(r'<meta http-equiv="Content-Security-Policy" content="([^"]+)">', html)
    assert policy is not None
    assert "default-src 'none'" in policy.group(1)
    assert "http" not in policy.group(1).replace("http-equiv", "")
    embedded = re.search(r'<script id="pvpit-data" type="application/json">(.*?)</script>', html, re.DOTALL)
    assert embedded is not None
    assert json.loads(embedded.group(1))["meta"]["run_id"] == published["run_id"]


def test_text_in_the_data_cannot_close_the_script_block() -> None:
    hostile = {"note": "</script><script>alert(1)</script><!--<script"}
    html = page.render(hostile)
    embedded = re.search(r'<script id="pvpit-data" type="application/json">(.*?)</script>', html, re.DOTALL)
    assert embedded is not None
    assert "<" not in embedded.group(1)
    assert json.loads(embedded.group(1)) == hostile


TIME_COMPARISON = re.compile(
    r"\b(gate|usable|issued|available_at|known_at|at_gate|newest_input)\b\s*(<=|>=|<|>)(?!=)"
    r"|(?<![=<>-])(<=|>=|<|>)\s*\(?(ms\()?\s*\w*\.?(gate|usable|issued|available_at|known_at)\b"
)


def test_the_script_in_the_page_compares_no_time_with_the_gate() -> None:
    """The same rule as for SQL and Python: what a gate saw is asked of the as-of functions.
    The script may place marks on a time axis; it may not sort them into before and after.
    This is a pattern check on the obvious spellings, a tripwire and not a proof: the script is
    not executed here. What it draws is decided by the fields the tests above pin."""
    template = page.TEMPLATE.read_text(encoding="utf-8")
    script = template[template.rindex("<script>") :]
    assert TIME_COMPARISON.search("if (usable <= gate) fill = green;"), "the pattern must catch the obvious case"
    assert TIME_COMPARISON.search("const late = t > ms(view.gate);")
    found = [match.group(0) for match in TIME_COMPARISON.finditer(script)]
    assert found == []

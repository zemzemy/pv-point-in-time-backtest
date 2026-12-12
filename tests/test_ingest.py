"""Parsers and the landing zone -> raw path, on synthetic files in the providers' formats."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest

from pvpit import pipeline, synthetic
from pvpit.engine import Engine
from pvpit.ingest import load
from pvpit.ingest.parse import parse_openmeteo_run, parse_tohoku_csv

OLD_HEADER = (
    "DATE,TIME,エリア需要,原子力,火力(LNG),水力,太陽光発電実績,太陽光出力制御量,風力発電実績,風力出力制御量,合計"
)
NEW_HEADER = (
    "DATE,TIME,エリア需要,原子力,火力(LNG),火力出力制御量,水力,バイオマス出力制御量,"
    "太陽光発電実績,太陽光出力制御量,風力発電実績,風力出力制御量,合計"
)


def _csv(header: str, rows: list[str]) -> bytes:
    return "\r\n".join(["単位[MW平均],,,供給力", header, *rows]).encode("cp932")


def test_tohoku_columns_are_found_by_name_in_both_layouts() -> None:
    old, _ = parse_tohoku_csv(_csv(OLD_HEADER, ["2024/2/1,12:00,9000,0,1,2,3456,78,900,0,9000"]))
    new, _ = parse_tohoku_csv(_csv(NEW_HEADER, ["2026/10/1,12:00,9000,0,1,0,2,0,3456,78,900,0,9000"]))
    for row in (old[0], new[0]):
        assert (row["solar_mw"], row["solar_curtailed_mw"], row["wind_mw"]) == (3456.0, 78.0, 900.0)
    assert old[0]["slot_start"] == datetime(2024, 2, 1, 3, 0, tzinfo=UTC), "12:00 JST is 03:00 UTC"


def test_midnight_jst_belongs_to_the_previous_utc_day() -> None:
    rows, _ = parse_tohoku_csv(_csv(NEW_HEADER, ["2027/1/1,0:00,9000,0,1,0,2,0,0,0,900,0,9000"]))
    assert rows[0]["slot_start"] == datetime(2026, 12, 31, 15, 0, tzinfo=UTC)


def test_unpublished_slots_are_skipped_and_garbage_is_rejected() -> None:
    rows, rejects = parse_tohoku_csv(
        _csv(
            NEW_HEADER,
            [
                "2026/12/12,12:30,9544,791,1,0,2,0,935,0,400,0,9544",
                "2026/12/12,13:00,,,,,,,,,,,",  # not published yet: not an error
                "2026/12/12,13:30,9000,0,1,0,2,0,n/a,0,400,0,9000",
            ],
        )
    )
    assert len(rows) == 1
    assert [(r.rule, r.row_key) for r in rejects] == [("unparseable_row", "2026/12/12 13:30")]


def test_a_file_that_lost_the_solar_column_stops_the_load() -> None:
    with pytest.raises(ValueError, match="lost expected columns"):
        parse_tohoku_csv(_csv("DATE,TIME,エリア需要,合計", ["2026/12/12,12:30,9544,9544"]))


def test_openmeteo_run_keeps_lead_1_to_horizon(tmp_path: Path) -> None:
    issue = datetime(2026, 6, 8, 18, tzinfo=UTC)
    path = synthetic.write_run(tmp_path, issue, issue + timedelta(hours=4))
    rows = parse_openmeteo_run(path.read_bytes(), issue)
    frame = pd.DataFrame(rows, columns=["location_id", "valid_time", "variable", "value"])
    assert len(frame) == 7 * 4 * 39
    assert frame["valid_time"].min() == issue + timedelta(hours=1)
    assert frame["valid_time"].max() == issue + timedelta(hours=39)
    with pytest.raises(ValueError, match="one result per requested location"):
        parse_openmeteo_run(b'{"error": true}', issue)


def test_loading_the_same_landing_zone_twice_appends_nothing(engine: Engine, tmp_path: Path) -> None:
    synthetic.build_archive(tmp_path, date(2026, 6, 1), date(2026, 6, 3))
    first = {"nwp": load.load_nwp(engine, tmp_path), "actuals": load.load_actuals(engine, tmp_path)}
    counts = engine.query(
        "SELECT (SELECT COUNT(*) FROM raw.nwp_forecast) AS nwp, (SELECT COUNT(*) FROM raw.area_actual) AS act"
    )
    second = {"nwp": load.load_nwp(engine, tmp_path), "actuals": load.load_actuals(engine, tmp_path)}
    again = engine.query(
        "SELECT (SELECT COUNT(*) FROM raw.nwp_forecast) AS nwp, (SELECT COUNT(*) FROM raw.area_actual) AS act"
    )
    assert first["nwp"]["batches"] == 12 and first["actuals"]["rows"] == 3 * 48
    assert second["nwp"]["batches"] == 0 and second["actuals"]["batches"] == 0
    pd.testing.assert_frame_equal(counts, again)


def test_synthetic_archive_runs_through_the_whole_pipeline(engine: Engine, tmp_path: Path) -> None:
    missing = frozenset({datetime(2026, 6, 20, 12, tzinfo=UTC), datetime(2026, 6, 20, 18, tzinfo=UTC)})
    synthetic.build_archive(tmp_path, date(2026, 5, 20), date(2026, 6, 28), skip_runs=missing)
    load.load_nwp(engine, tmp_path)
    load.load_actuals(engine, tmp_path)
    pipeline.step_validate(engine)
    pipeline.step_transform(engine)
    grid = pipeline.step_completeness(engine)
    assert int(grid["missing_cells"].sum()) == 0
    assert (grid["run_status"] == "never_fetched").sum() == 2

    from pvpit import backtest

    result = backtest.run_backtest(
        engine, "day_ahead", date(2026, 5, 22), date(2026, 6, 18), date(2026, 6, 27), fold_days=5
    )
    assert len(result.folds) == 2 and result.predictions == 10 * 48 * 3
    metrics = backtest.per_slot_metrics(engine, result.run_id)
    noon = metrics[metrics["hour_jst"] == 12].set_index("model_name")
    # On data where the forecast genuinely carries the signal, the model must beat both baselines.
    assert noon.loc["lightgbm", "nmae_potential"] < noon.loc["persistence", "nmae_potential"]
    assert noon.loc["lightgbm", "nmae_potential"] < noon.loc["climatology", "nmae_potential"] or pd.isna(
        noon.loc["climatology", "nmae_potential"]
    )
    assert set(metrics["lead_hour"]) == set(range(14, 38))


def test_a_file_that_reverts_is_a_third_version_and_never_a_duplicate(engine: Engine, tmp_path: Path) -> None:
    # Found in review: the batch id was (name, content), so the third copy of A, B, A shared an
    # id with the first. An incremental load ignored it; a rebuild loaded it twice.
    day = date(2026, 6, 2)
    for hour, seed_value in ((1, 7), (2, 8), (3, 7)):
        synthetic.write_actual_day(tmp_path, day, datetime(2026, 6, 3, hour, tzinfo=UTC), seed=seed_value)
    assert load.load_actuals(engine, tmp_path)["batches"] == 3
    assert load.load_actuals(engine, tmp_path)["batches"] == 0
    noon = "TIMESTAMP '2026-06-02 03:00:00+00'"
    versions = engine.query(
        f"SELECT solar_mw, knowledge_basis FROM raw.area_actual WHERE slot_start = {noon} ORDER BY known_at"
    )
    assert list(versions["knowledge_basis"]) == ["observed", "observed_refetch", "observed_refetch"]
    values = list(versions["solar_mw"])
    assert values[0] == values[2] != values[1], "the reverted copy must be the latest version again"
    assert engine.query("SELECT COUNT(*) AS n FROM raw.batch")["n"].iloc[0] == 3


def test_a_source_that_is_down_does_not_stop_the_fetch(monkeypatch: pytest.MonkeyPatch) -> None:
    # Found in review: one 503 from the price site failed the ingest task, and with it every
    # task after it, including the fallback forecast.
    import httpx

    from pvpit import daily
    from pvpit.ingest import fetch_jepx, fetch_openmeteo, fetch_tohoku

    def down(*_: object) -> dict[str, int]:
        raise httpx.ConnectError("503 from the price site")

    monkeypatch.setattr(fetch_jepx, "fetch_all", down)
    monkeypatch.setattr(fetch_tohoku, "fetch_all", lambda *_: {"files": 1})
    monkeypatch.setattr(fetch_openmeteo, "fetch_runs", lambda *_: (2, 0, 0))
    result = daily.fetch_latest()
    assert result["actuals"] == {"files": 1}
    assert result["nwp"] == {"fetched": 2, "provider_missing": 0}
    assert "503" in result["prices"]["error"]


def test_the_asof_audit_counts_every_row_and_finds_nothing(engine: Engine, tmp_path: Path) -> None:
    from pvpit import backtest

    synthetic.build_archive(tmp_path, date(2026, 6, 1), date(2026, 6, 5))
    load.load_nwp(engine, tmp_path)
    load.load_actuals(engine, tmp_path)
    pipeline.step_validate(engine)
    pipeline.step_transform(engine)
    for clock in ("day_ahead", "intraday"):
        assert backtest.asof_audit(engine, clock, date(2026, 6, 3), date(2026, 6, 5)) == {
            "slot_rows": 144,
            "newer_than_decision": 0,
        }


def test_one_full_fetch_per_jst_day_and_not_before_nine(tmp_path: Path) -> None:
    from pvpit import daily

    state = tmp_path / "collect_last_full.txt"
    morning = datetime(2026, 12, 13, 0, 20, tzinfo=UTC)  # 09:20 JST on the 13th
    assert not daily.full_fetch_due(datetime(2026, 12, 12, 23, 20, tzinfo=UTC), state)  # 08:20 JST
    assert daily.full_fetch_due(morning, state)
    state.write_text("2026-12-13\n", encoding="utf-8")
    assert not daily.full_fetch_due(morning + timedelta(hours=5), state)
    assert daily.full_fetch_due(morning + timedelta(days=1), state)


def test_the_hourly_fetch_asks_only_for_what_changes_within_the_hour(monkeypatch: pytest.MonkeyPatch) -> None:
    from pvpit import daily
    from pvpit.ingest import fetch_jepx, fetch_openmeteo, fetch_tohoku

    asked: list[str] = []

    def never(*_: object) -> dict[str, int]:
        raise AssertionError("the hourly fetch must not download the monthly files or the prices")

    def record(jobs: object) -> dict[str, int]:
        asked.extend(job[0] for job in jobs)  # type: ignore[attr-defined]
        return {"files": 2}

    monkeypatch.setattr(fetch_tohoku, "_fetch", record)
    monkeypatch.setattr(fetch_tohoku, "fetch_all", never)
    monkeypatch.setattr(fetch_jepx, "fetch_all", never)
    monkeypatch.setattr(fetch_openmeteo, "fetch_runs", lambda *_: (1, 15, 0))
    result = daily.fetch_recent()
    assert asked == ["realtime", "realtime"]
    assert result == {"actuals": {"files": 2}, "nwp": {"fetched": 1, "provider_missing": 0}}

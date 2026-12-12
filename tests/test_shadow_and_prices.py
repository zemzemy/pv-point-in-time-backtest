"""Champion and challenger must be compared on the same slices, and price weighting must be
plain arithmetic that can be checked by hand."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

import pandas as pd
import pytest

from pvpit import backtest, pipeline, shadow, synthetic
from pvpit import model as model_lib
from pvpit.engine import DuckDBEngine
from pvpit.ingest import load
from pvpit.ingest.parse import parse_jepx_spot

LIVE_SINCE = datetime(2026, 1, 1, tzinfo=UTC)
WINDOW = (date(2026, 6, 3), date(2026, 6, 24), date(2026, 6, 29))

JEPX_HEADER = (
    "受渡日,時刻コード,売り入札量(kWh),買い入札量(kWh),約定総量(kWh),システムプライス(円/kWh),"
    "エリアプライス北海道(円/kWh),エリアプライス東北(円/kWh),エリアプライス東京(円/kWh)"
)


@pytest.fixture(scope="module")
def archive(tmp_path_factory: pytest.TempPathFactory) -> DuckDBEngine:
    landing = tmp_path_factory.mktemp("landing")
    synthetic.build_archive(landing, date(2026, 6, 1), date(2026, 6, 30))
    engine = DuckDBEngine(":memory:")
    pipeline.step_setup(engine, live_since=LIVE_SINCE)
    load.load_nwp(engine, landing)
    load.load_actuals(engine, landing)
    pipeline.step_validate(engine)
    pipeline.step_transform(engine)
    return engine


def test_challenger_is_scored_on_exactly_the_champions_slices(archive: DuckDBEngine) -> None:
    specs = (model_lib.CHAMPION, model_lib.CHALLENGER)
    result = backtest.run_backtest(archive, "day_ahead", *WINDOW, fold_days=3, specs=specs)
    rows = archive.query(
        "SELECT model_name, slot_start, decision_ts, train_cutoff FROM serving.prediction WHERE run_id = @run_id",
        {"run_id": result.run_id},
    )
    slices = {
        name: part.drop(columns="model_name").sort_values("slot_start").reset_index(drop=True)
        for name, part in rows.groupby("model_name")
    }
    assert set(slices) == {"lightgbm", "lightgbm_l1", "persistence", "climatology"}
    pd.testing.assert_frame_equal(slices["lightgbm"], slices["lightgbm_l1"])
    assert len(slices["lightgbm"]) == 6 * 48
    assert set(result.last_fold_models) == {"lightgbm", "lightgbm_l1"}

    replay = backtest.run_backtest(archive, "day_ahead", *WINDOW, fold_days=3, specs=specs)
    assert replay.slice_fingerprint == result.slice_fingerprint, "same inputs must give the same slices"
    forecasts = archive.query(
        "SELECT run_id, model_name, slot_start, prediction_mw FROM serving.prediction "
        "WHERE run_id IN (@first, @second) ORDER BY model_name, slot_start, run_id",
        {"first": result.run_id, "second": replay.run_id},
    )
    by_run = forecasts.pivot(index=["model_name", "slot_start"], columns="run_id", values="prediction_mw")
    assert (by_run[result.run_id] == by_run[replay.run_id]).all(), "a replayed backtest must reproduce its forecasts"
    shorter = backtest.run_backtest(archive, "day_ahead", WINDOW[0], WINDOW[1], date(2026, 6, 28), fold_days=3)
    assert shorter.slice_fingerprint != result.slice_fingerprint


def test_promotion_needs_a_real_gain_and_no_extra_bias() -> None:
    champion = {"nMAE_potential": 0.050, "nBias_potential": 0.001}
    assert shadow.decide(champion, {"nMAE_potential": 0.0495, "nBias_potential": 0.001})[0] == "keep_champion"
    assert shadow.decide(champion, {"nMAE_potential": 0.045, "nBias_potential": -0.006})[0] == "keep_champion"
    assert shadow.decide(champion, {"nMAE_potential": 0.045, "nBias_potential": -0.002})[0] == "promote_challenger"


def test_shadow_run_is_recorded_in_the_mlflow_registry(
    archive: DuckDBEngine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mlflow = pytest.importorskip("mlflow")
    monkeypatch.setenv("PVPIT_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("MLFLOW_TRACKING_URI", raising=False)
    outcome = shadow.run_shadow(archive, "day_ahead", *WINDOW, fold_days=3)
    registry = outcome.summary["mlflow"]
    assert isinstance(registry, dict)
    client = mlflow.MlflowClient(tracking_uri=shadow.tracking_uri())
    name = shadow.registered_model_name("day_ahead")
    champion = client.get_model_version_by_alias(name, "champion")
    challenger = client.get_model_version_by_alias(name, "challenger")
    assert str(challenger.version) == registry["versions"]["challenger"]
    expected = "challenger" if outcome.summary["decision"] == "promote_challenger" else "champion"
    assert str(champion.version) == registry["versions"][expected]
    runs = mlflow.search_runs(experiment_names=[shadow.EXPERIMENT], output_format="list")
    assert {run.data.tags["slice_fingerprint"] for run in runs} == {outcome.summary["slice_fingerprint"]}
    assert {run.data.tags["role"] for run in runs} == {"champion", "challenger"}


def test_jepx_slot_codes_map_to_japan_time() -> None:
    body = "\r\n".join(
        [JEPX_HEADER, "2026/06/01,1,1,1,1,10.00,11.00,12.50,13.00", "2026/06/01,48,1,1,1,20.00,21.00,,23.00"]
    ).encode("cp932")
    rows = parse_jepx_spot(body, "tohoku")
    assert rows[0] == (datetime(2026, 5, 31, 15, 0, tzinfo=UTC), 12.5, 10.0)
    assert rows[1] == (datetime(2026, 6, 1, 14, 30, tzinfo=UTC), None, 20.0)


def test_price_weighted_error_matches_hand_arithmetic(archive: DuckDBEngine) -> None:
    slots = [datetime(2026, 6, 10, 2, 0, tzinfo=UTC), datetime(2026, 6, 10, 2, 30, tzinfo=UTC)]
    labels = archive.query(
        "SELECT slot_start, solar_potential_mw FROM core.area_actual WHERE slot_start IN (@a, @b) ORDER BY slot_start",
        {"a": slots[0], "b": slots[1]},
    )["solar_potential_mw"].tolist()
    now = pd.Timestamp(datetime.now(UTC))
    predictions = pd.DataFrame(
        {
            "run_id": "price-test",
            "clock": "day_ahead",
            "model_name": "lightgbm",
            "decision_ts": pd.Timestamp(datetime(2026, 6, 9, 1, 0, tzinfo=UTC)),
            "slot_start": pd.to_datetime(slots, utc=True),
            "prediction_mw": [labels[0] + 100.0, labels[1] - 300.0],
            "served_by": "model",
            "train_cutoff": now,
            "created_at": now,
        }
    )
    archive.append_rows("serving.prediction", predictions[backtest.PREDICTION_COLUMNS])
    prices = pd.DataFrame(
        {
            "area": "tohoku",
            "slot_start": pd.to_datetime(slots, utc=True),
            "area_price_jpy_per_kwh": [10.0, 30.0],
            "system_price_jpy_per_kwh": [9.0, 9.0],
            "fetched_at": now,
        }
    )
    archive.replace_rows("core.market_price", prices)
    row = backtest.price_weighted(archive, "price-test").iloc[0]
    assert (row["slots"], row["priced_slots"]) == (2, 2)
    # 100 MW x 0.5 h x 1000 x 10 JPY + 300 MW x 0.5 h x 1000 x 30 JPY
    assert row["error_value_jpy"] == pytest.approx(500_000 + 4_500_000)
    assert row["nmae_price_weighted"] == pytest.approx((100 * 10 + 300 * 30) / 40 / 9960)
    assert row["nmae_unweighted"] == pytest.approx(200 / 9960)

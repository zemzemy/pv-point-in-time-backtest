"""Three questions a reviewer asks of a backtest, answered on the published slices:
how much of the skill is irradiance alone, is a small win more than day-to-day noise, and what
does the safety margin on forecast availability cost. The what-if rewrites availability stamps,
so it may only ever touch a copy of the warehouse."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import lightgbm as lgb
import numpy as np
import pandas as pd
import pytest

from pvpit import backtest, pipeline, report, sensitivity, synthetic
from pvpit import model as model_lib
from pvpit.engine import DuckDBEngine, Engine
from pvpit.features import FEATURE_COLUMNS, load_training_set
from pvpit.ingest import load
from pvpit.seeds import LATEST_CAPACITY_MW
from tests.helpers import features, jst, plant_nwp_run, settle, utc

DELIVERY = date(2026, 6, 10)
RUN_18 = utc(2026, 6, 8, 18)  # 03:00 JST on D-1
RUN_21 = utc(2026, 6, 8, 21)  # 06:00 JST on D-1: issue + 4 h 30 misses the gate, issue + 3 h 30 makes it
WINDOW = (date(2026, 6, 3), date(2026, 6, 24), date(2026, 6, 29))
MEASURED = timedelta(hours=3, minutes=30)


def test_paired_day_bootstrap_is_repeatable_and_brackets_the_mean_difference() -> None:
    first = np.array([0.040, 0.050, 0.030, 0.060, 0.050, 0.040])
    second = first + np.array([0.010, 0.020, -0.001, 0.010, 0.030, 0.010])
    once = sensitivity.paired_day_bootstrap(first, second)
    assert once == sensitivity.paired_day_bootstrap(first, second), "same days, same seed, same interval"
    assert once["days"] == 6
    assert once["days_first_better"] == 5
    assert once["mean_difference"] == pytest.approx(-0.079 / 6)
    assert once["ci95_low"] < once["mean_difference"] < once["ci95_high"] < 0


def test_a_difference_that_flips_sign_every_day_is_not_a_win() -> None:
    first = np.full(20, 0.05)
    second = first + np.tile([0.01, -0.01], 10)
    outcome = sensitivity.paired_day_bootstrap(first, second)
    assert outcome["ci95_low"] < 0 < outcome["ci95_high"]
    assert 0.3 < outcome["share_of_draws_first_better"] < 0.7


def _training_frame() -> pd.DataFrame:
    ghi = np.linspace(0.0, 900.0, 300)
    return pd.DataFrame(
        {
            "ghi_mean": ghi,
            "cos_zenith": 0.5,
            "nwp_complete": True,
            "label_mw": 40.0 + 8.0 * ghi,
            "persistence_mw": 123.0,  # a column neither spec below asked for
        }
    )


def test_a_spec_trains_and_predicts_on_its_own_columns_only() -> None:
    frame = _training_frame()
    linear = model_lib.fit(frame, model_lib.ModelSpec("linear_ghi_mean", features=("ghi_mean",), kind="linear"))
    assert linear.feature_name() == ["ghi_mean"]
    np.testing.assert_allclose(model_lib.predict(linear, frame).to_numpy(), frame["label_mw"].to_numpy(), atol=1e-6)
    booster = model_lib.fit(frame, model_lib.ModelSpec("lightgbm_ghi_mean", features=("ghi_mean",)))
    assert booster.feature_name() == ["ghi_mean"]
    predicted = model_lib.predict(booster, frame.drop(columns="persistence_mw"))
    assert len(predicted) == len(frame)
    assert predicted.between(0.0, LATEST_CAPACITY_MW).all()


def test_the_ladder_changes_one_thing_per_rung() -> None:
    by_name = {spec.name: spec for spec in sensitivity.LADDER}
    assert by_name["lightgbm"] == model_lib.CHAMPION
    assert by_name["lightgbm_l1"] == model_lib.CHALLENGER
    assert set(model_lib.CHAMPION.features) - set(by_name["lightgbm_no_lags"].features) == set(sensitivity.LAG_FEATURES)
    assert by_name["lightgbm_ghi_mean"].features == by_name["linear_ghi_mean"].features == ("ghi_mean",)
    assert {spec.kind for spec in sensitivity.LADDER} == {"lightgbm", "linear"}
    assert all(spec.params == model_lib.CHAMPION.params for spec in sensitivity.LADDER if spec.name != "lightgbm_l1")


def _ghi(engine: Engine) -> set[float]:
    return set(features(engine, DELIVERY)["ghi_mean"].dropna())


def test_a_shorter_modelled_latency_shows_the_gate_a_newer_run_on_the_copy_only(tmp_path: Path) -> None:
    source_path = tmp_path / "source" / "pvpit.duckdb"
    source = DuckDBEngine(str(source_path))
    pipeline.step_setup(source, live_since=utc(2026, 12, 12, 4))
    for issue, ghi in ((RUN_18, 111.0), (RUN_21, 222.0)):
        plant_nwp_run(source, issue, fetched_at=utc(2026, 12, 12, 5), ghi=ghi)  # one backfill download
    settle(source)
    assert _ghi(source) == {111.0}
    source.con.close()

    scratch = sensitivity.scratch_copy(source_path, tmp_path / "scratch")
    try:
        assert _ghi(scratch) == {111.0}
        assert sensitivity.restamp_forecast_latency(scratch, MEASURED) > 0
        assert _ghi(scratch) == {222.0}
    finally:
        scratch.con.close()

    untouched = DuckDBEngine(str(source_path))
    try:
        assert _ghi(untouched) == {111.0}
        with pytest.raises(RuntimeError, match="not a copy"):
            sensitivity.restamp_forecast_latency(untouched, MEASURED)
        stamps = untouched.query("SELECT DISTINCT issue_time, available_at FROM raw.nwp_forecast ORDER BY 1")
        assert list(pd.to_datetime(stamps["available_at"], utc=True)) == [
            RUN_18 + timedelta(hours=4, minutes=30),
            RUN_21 + timedelta(hours=4, minutes=30),
        ]
    finally:
        untouched.con.close()


def test_the_what_if_never_counts_a_live_row_from_before_its_fetch(engine: Engine) -> None:
    plant_nwp_run(engine, RUN_18, fetched_at=jst(2026, 6, 9, 7, 30), ghi=111.0)
    plant_nwp_run(engine, RUN_21, fetched_at=jst(2026, 6, 9, 9, 40), ghi=222.0)  # 3 h 40 after issue
    late = utc(2026, 6, 9, 0)  # 09:00 JST, fetched 5 h after issue: real lateness, after the gate
    plant_nwp_run(engine, late, fetched_at=jst(2026, 6, 9, 14, 0), ghi=999.0)
    settle(engine)
    assert _ghi(engine) == {111.0}
    sensitivity.restamp_forecast_latency(engine, MEASURED)
    assert _ghi(engine) == {222.0}
    stamps = engine.query("SELECT DISTINCT issue_time, available_at FROM raw.nwp_forecast ORDER BY 1")
    assert list(pd.to_datetime(stamps["available_at"], utc=True)) == [
        jst(2026, 6, 9, 7, 30),
        jst(2026, 6, 9, 9, 40),
        jst(2026, 6, 9, 14, 0),
    ]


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


def test_the_published_model_is_still_trained_by_the_original_recipe(archive: DuckDBEngine) -> None:
    # Written out independently of model.py: all columns in their fixed order, the fixed
    # parameters, the target as a share of capacity. A spec mechanism must not move any of it.
    training = load_training_set(archive, WINDOW[0], date(2026, 6, 23), "day_ahead", utc(2026, 6, 23, 1))
    usable = training[training["nwp_complete"].astype(bool)]
    assert len(usable) > 500
    dataset = lgb.Dataset(
        usable.loc[:, list(FEATURE_COLUMNS)].astype("float64"),
        label=usable["label_mw"].astype("float64") / LATEST_CAPACITY_MW,
    )
    original = lgb.train(model_lib.PARAMS, dataset, num_boost_round=model_lib.BOOSTING_ROUNDS)
    assert model_lib.CHAMPION.features == FEATURE_COLUMNS
    assert model_lib.train(training, model_lib.CHAMPION).model_to_string() == original.model_to_string()


def test_every_variant_is_scored_on_the_slices_of_the_plain_backtest(archive: DuckDBEngine) -> None:
    plain = backtest.run_backtest(archive, "day_ahead", *WINDOW, fold_days=3)
    plain_nmae = float(
        report.overall(backtest.per_slot_metrics(archive, plain.run_id), sun_up_only=True).iloc[0]["nMAE_potential"]
    )
    outcome = sensitivity.run(archive, "day_ahead", *WINDOW, fold_days=3, what_if_lag=MEASURED)
    summary = outcome.summary

    assert summary["slice_fingerprint"] == plain.slice_fingerprint
    ladder = {row["model"]: row for row in summary["ladder"]}
    assert list(ladder) == [*(spec.name for spec in sensitivity.LADDER), "climatology", "persistence"]
    assert ladder["lightgbm"]["nMAE_potential"] == plain_nmae

    comparisons = summary["paired_day_bootstrap"]["comparisons"]
    assert [(c["first"], c["second"]) for c in comparisons] == list(sensitivity.COMPARISONS)
    for comparison in comparisons:
        assert comparison["days"] == 6
        # Every day has the same sun-up slots, so the mean of daily means is the published metric.
        expected = ladder[comparison["first"]]["nMAE_potential"] - ladder[comparison["second"]]["nMAE_potential"]
        assert comparison["mean_difference"] == pytest.approx(expected, abs=1e-12)

    as_published, what_if = summary["latency_what_if"]["scenarios"]
    assert as_published["slice_fingerprint"] == plain.slice_fingerprint
    assert as_published["nMAE_potential"]["lightgbm"] == plain_nmae
    assert (as_published["lag_minutes"], what_if["lag_minutes"]) == (270, 210)
    assert sum(what_if["run_hour_utc_share"].values()) == pytest.approx(what_if["model_ready_slots"] / 288)
    assert what_if["slots"] == 288
    difference = summary["latency_what_if"]["what_if_minus_published"]
    assert difference["days"] == 6
    assert difference["mean_difference"] == pytest.approx(
        what_if["nMAE_potential"]["lightgbm"] - as_published["nMAE_potential"]["lightgbm"], abs=1e-12
    )
    assert "## Paired day bootstrap" in outcome.report_markdown

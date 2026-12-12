"""Three checks on a backtest, all scored on the slices of the published walk-forward run.

1. Feature ladder: the same model with fewer inputs, down to a straight line on forecast
   irradiance. Says how much of the skill is the weather forecast alone.
2. Paired day bootstrap: is a difference between two models more than day-to-day noise.
3. Latency what-if: the backfill assumes a forecast run is usable 4 h 30 min after issue
   (3 h 30 measured plus 1 h of margin). What would the same backtest score without the margin.

The what-if rewrites availability stamps, which the archive never does. So this module is only
ever given a scratch copy of the DuckDB file: `pvpit sensitivity` makes one and throws it away.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from pvpit import backtest, config, pipeline, report
from pvpit import model as model_lib
from pvpit.engine import DuckDBEngine, sql_text
from pvpit.features import FEATURE_COLUMNS, load_features
from pvpit.model import ModelSpec
from pvpit.seeds import LATEST_CAPACITY_MW

LAG_FEATURES: tuple[str, ...] = ("persistence_mw", "persistence_age_hours", "same_slot_mean_7_mw", "climatology_mw")
IRRADIANCE_FEATURES: tuple[str, ...] = (
    *(name for name in FEATURE_COLUMNS if name.startswith("ghi_")),
    "cos_zenith",
    "clearness",
)
# Every rung shares the backtest loop, the folds and the frames with the published model.
# WHAT_IT_SEES states how each one differs.
LADDER: tuple[ModelSpec, ...] = (
    model_lib.CHAMPION,
    model_lib.CHALLENGER,
    ModelSpec("lightgbm_no_lags", features=tuple(name for name in FEATURE_COLUMNS if name not in LAG_FEATURES)),
    ModelSpec("lightgbm_irradiance", features=IRRADIANCE_FEATURES),
    ModelSpec("lightgbm_ghi_mean", features=("ghi_mean",)),
    ModelSpec("linear_ghi_mean", features=("ghi_mean",), kind="linear"),
)
WHAT_IT_SEES: dict[str, str] = {
    "lightgbm": f"all {len(FEATURE_COLUMNS)} features (the published model)",
    "lightgbm_l1": f"all {len(FEATURE_COLUMNS)} features, trained on absolute error (the challenger)",
    "lightgbm_no_lags": f"without the {len(LAG_FEATURES)} features built from past output",
    "lightgbm_irradiance": f"forecast irradiance and sun angle only ({len(IRRADIANCE_FEATURES)} features)",
    "lightgbm_ghi_mean": "mean forecast irradiance only",
    "linear_ghi_mean": "a straight line on mean forecast irradiance",
    "climatology": "no forecast: the usual output for that slot",
    "persistence": "no forecast: the newest published day",
}
# (first, second): the bootstrap reports first minus second, so a negative number favours first.
COMPARISONS: tuple[tuple[str, str], ...] = (
    ("lightgbm_l1", "lightgbm"),
    ("lightgbm_no_lags", "lightgbm"),
    ("lightgbm", "linear_ghi_mean"),
    ("lightgbm", "climatology"),
)
BOOTSTRAP_DRAWS = 20_000
BOOTSTRAP_SEED = 7
# Files made by scratch_copy in this process: the only file-backed warehouses a what-if may touch.
_SCRATCH_FILES: set[str] = set()


@dataclass(frozen=True)
class SensitivityOutcome:
    summary: dict[str, Any]
    report_markdown: str


def scratch_copy(source: Path, directory: Path) -> DuckDBEngine:
    """Open a private copy of a DuckDB warehouse file. The source is read once and never opened."""
    if not source.is_file():
        raise FileNotFoundError(f"no DuckDB warehouse at {source}: run `pvpit build` first")
    directory.mkdir(parents=True, exist_ok=True)
    try:
        for path in (source, source.with_name(source.name + ".wal")):
            if path.is_file():
                shutil.copy2(path, directory / path.name)
    except PermissionError as exc:
        raise RuntimeError(f"{source} is in use by another process (a collection pass?): try again") from exc
    target = str(directory / source.name)
    _SCRATCH_FILES.add(target)
    engine = DuckDBEngine(target)
    engine.bootstrap()  # the SQL functions of this checkout, not the ones saved in the file
    return engine


def restamp_forecast_latency(engine: DuckDBEngine, lag: timedelta) -> int:
    """What-if: restamp every forecast row as if the modelled latency were `lag`, by the same
    rule ingest uses (backfilled rows at issue time + lag; every other row at its fetch time,
    never earlier than issue time + lag). Returns the number of rows whose stamp moved.

    Only for a scratch copy: in the archive a stamp is set once and never rewritten. A row that
    is already live keeps its fetch time even where a shorter lag would have made it a backfill
    row, which errs late, never early."""
    if engine.path != ":memory:" and engine.path not in _SCRATCH_FILES:
        raise RuntimeError(f"refusing to restamp {engine.path}: not a copy made by scratch_copy")
    minutes = int(lag.total_seconds() // 60)
    restamped = (
        "CASE WHEN availability_basis = 'modelled' THEN issue_time + to_minutes($1) "
        "ELSE GREATEST(fetched_at, issue_time + to_minutes($1)) END"
    )
    row = engine.con.execute(
        f"SELECT COUNT(*) FROM raw.nwp_forecast WHERE available_at != {restamped}", [minutes]
    ).fetchone()
    engine.con.execute(f"UPDATE raw.nwp_forecast SET available_at = {restamped}", [minutes])
    pipeline.step_transform(engine)
    return int(row[0]) if row else 0


def paired_day_bootstrap(
    first: np.ndarray, second: np.ndarray, draws: int = BOOTSTRAP_DRAWS, seed: int = BOOTSTRAP_SEED
) -> dict[str, float | int]:
    """Resample whole days with replacement, keeping each day's pair of errors together.
    Negative numbers favour `first`. Days, not slots: slots of one day share their weather."""
    difference = np.asarray(first, dtype="float64") - np.asarray(second, dtype="float64")
    picks = np.random.default_rng(seed).integers(0, len(difference), size=(draws, len(difference)))
    means = difference[picks].mean(axis=1)
    low, high = np.percentile(means, [2.5, 97.5])
    return {
        "days": len(difference),
        "mean_difference": float(difference.mean()),
        "ci95_low": float(low),
        "ci95_high": float(high),
        "days_first_better": int((difference < 0).sum()),
        "share_of_draws_first_better": float((means < 0).mean()),
    }


def daily_errors(engine: DuckDBEngine, run_id: str, hours: list[int], label_cutoff: datetime) -> pd.DataFrame:
    """Mean absolute error per delivery day (rows) and model (columns), over the given hours of
    day, as a share of capacity."""
    frame = engine.query(sql_text("sql/eval/daily_abs_error.sql"), {"run_id": run_id, "label_cutoff": label_cutoff})
    kept = frame[frame["hour_jst"].astype("int64").isin(hours)]
    totals = kept.groupby(["delivery_date", "model_name"])[["abs_error_share_sum", "slots"]].sum()
    return (totals["abs_error_share_sum"] / totals["slots"]).unstack("model_name")


def _sun_up_nmae(engine: DuckDBEngine, run_id: str, names: tuple[str, ...], label_cutoff: datetime) -> pd.DataFrame:
    metrics = backtest.per_slot_metrics(engine, run_id, label_cutoff)
    return report.overall(metrics, sun_up_only=True, models=names)


def _scenario(
    engine: DuckDBEngine,
    result: backtest.BacktestResult,
    lag: timedelta,
    window: tuple[date, date],
    hours: list[int],
    label_cutoff: datetime,
) -> dict[str, Any]:
    """One row of the latency table: the score, and which forecast run each slot was served."""
    table = _sun_up_nmae(engine, result.run_id, report.MODELS, label_cutoff)
    features = load_features(engine, window[0], window[1], result.clock)
    # Shares of all slots: the ones with no run in hand at the gate are the remainder.
    run_hour = pd.to_datetime(features["nwp_issue_time"], utc=True).dt.hour.dropna().astype("int64")
    local_hour = (pd.to_datetime(features["slot_start"], utc=True) + pd.Timedelta(hours=9)).dt.hour
    lead = features.loc[local_hour.isin(hours), "nwp_lead_hours"].astype("float64")
    return {
        "lag_minutes": int(lag.total_seconds() // 60),
        "slice_fingerprint": result.slice_fingerprint,
        "nMAE_potential": {str(row["model"]): float(row["nMAE_potential"]) for row in table.to_dict(orient="records")},
        "run_hour_utc_share": {
            f"{hour:02d}": float(count) / len(features) for hour, count in run_hour.value_counts().sort_index().items()
        },
        "slots": len(features),
        "model_ready_slots": int(features["nwp_complete"].astype(bool).sum()),
        "median_nwp_lead_hours_sun_up": float(lead.median()),
    }


def run(
    engine: DuckDBEngine,
    clock: str,
    train_first: date,
    test_first: date,
    test_last: date,
    fold_days: int | None,
    what_if_lag: timedelta = config.NWP_MEASURED_LATENCY,
) -> SensitivityOutcome:
    """`engine` must be a scratch copy: the last step restamps forecast availability on it."""
    label_cutoff = datetime.now(UTC)
    window = (test_first, test_last)
    ladder_run = backtest.run_backtest(engine, clock, train_first, test_first, test_last, fold_days, LADDER)
    names = (*(spec.name for spec in LADDER), "climatology", "persistence")
    table = _sun_up_nmae(engine, ladder_run.run_id, names, label_cutoff)
    hours = report.sun_up_hours(backtest.per_slot_metrics(engine, ladder_run.run_id, label_cutoff))
    daily = daily_errors(engine, ladder_run.run_id, hours, label_cutoff)
    comparisons = [
        {"first": first, "second": second, **paired_day_bootstrap(daily[first].to_numpy(), daily[second].to_numpy())}
        for first, second in COMPARISONS
    ]
    line = ladder_run.last_fold_models["linear_ghi_mean"]
    assert isinstance(line, model_lib.LinearModel)

    as_published = _scenario(engine, ladder_run, config.NWP_MODELLED_LATENCY, window, hours, label_cutoff)
    restamped_rows = restamp_forecast_latency(engine, what_if_lag)
    what_if_run = backtest.run_backtest(engine, clock, train_first, test_first, test_last, fold_days)
    what_if = _scenario(engine, what_if_run, what_if_lag, window, hours, label_cutoff)
    what_if_daily = daily_errors(engine, what_if_run.run_id, hours, label_cutoff)
    # Same model, same days, two availability rules: paired by day like the comparisons above.
    latency_difference = paired_day_bootstrap(
        what_if_daily[model_lib.MODEL_NAME].to_numpy(), daily[model_lib.MODEL_NAME].to_numpy()
    )

    summary: dict[str, Any] = {
        "run_id": ladder_run.run_id,
        "engine": engine.name,
        "clock": clock,
        "train_first": str(train_first),
        "test_first": str(test_first),
        "test_last": str(test_last),
        "folds": len(ladder_run.folds),
        "fold_days": fold_days,
        "capacity_mw": LATEST_CAPACITY_MW,
        "sun_up_hours_jst": hours,
        "slice_fingerprint": ladder_run.slice_fingerprint,
        "ladder": [
            {
                "model": str(row["model"]),
                "sees": WHAT_IT_SEES[str(row["model"])],
                **{key: float(row[key]) for key in ("nMAE_potential", "nRMSE_potential", "nBias_potential")},
            }
            for row in table.to_dict(orient="records")
        ],
        "linear_fit_last_fold": {
            "intercept_mw": line.intercept * LATEST_CAPACITY_MW,
            "slope_mw_per_w_m2": line.coefficients[0] * LATEST_CAPACITY_MW,
        },
        "paired_day_bootstrap": {"draws": BOOTSTRAP_DRAWS, "seed": BOOTSTRAP_SEED, "comparisons": comparisons},
        "latency_what_if": {
            "restamped_rows": restamped_rows,
            "scenarios": [as_published, what_if],
            "what_if_minus_published": latency_difference,
        },
    }
    return SensitivityOutcome(summary, render(summary))


def _pct(value: float, digits: int = 2) -> str:
    return f"{value * 100:.{digits}f}%"


def _points(value: float) -> str:
    return f"{value * 100:+.2f}"


def _hours_minutes(minutes: int) -> str:
    return f"{minutes // 60} h {minutes % 60:02d}"


def ladder_table(summary: dict[str, Any]) -> str:
    rows = [
        "| model | what it may see | nMAE (potential) | nRMSE (potential) | bias (potential) |",
        "|:--|:--|--:|--:|--:|",
    ]
    for row in sorted(summary["ladder"], key=lambda item: float(item["nMAE_potential"])):
        rows.append(
            f"| {row['model']} | {row['sees']} | {_pct(row['nMAE_potential'])} | {_pct(row['nRMSE_potential'])} | "
            f"{_pct(row['nBias_potential'])} |"
        )
    return "\n".join(rows)


def bootstrap_table(summary: dict[str, Any]) -> str:
    rows = [
        "| first minus second | mean difference (points of capacity) | 95% interval | days first is better | "
        "resamples first is better |",
        "|:--|--:|:--|--:|--:|",
    ]
    for item in summary["paired_day_bootstrap"]["comparisons"]:
        rows.append(
            f"| {item['first']} minus {item['second']} | {_points(item['mean_difference'])} | "
            f"{_points(item['ci95_low'])} to {_points(item['ci95_high'])} | "
            f"{item['days_first_better']} of {item['days']} | {_pct(item['share_of_draws_first_better'], 1)} |"
        )
    return "\n".join(rows)


def latency_table(summary: dict[str, Any]) -> str:
    scenarios = summary["latency_what_if"]["scenarios"]
    run_hours = sorted({hour for scenario in scenarios for hour in scenario["run_hour_utc_share"]}, reverse=True)
    rows = [
        "| forecast run usable after | lightgbm nMAE (potential) | "
        + " | ".join(f"share of slots on the {hour} UTC run" for hour in run_hours)
        + " | model-ready slots | median forecast lead, sun-up |",
        "|:--|--:|" + "--:|" * len(run_hours) + "--:|--:|",
    ]
    for scenario in scenarios:
        shares = " | ".join(_pct(scenario["run_hour_utc_share"].get(hour, 0.0), 1) for hour in run_hours)
        cells = [
            _hours_minutes(scenario["lag_minutes"]),
            _pct(scenario["nMAE_potential"]["lightgbm"]),
            shares,
            f"{scenario['model_ready_slots']} of {scenario['slots']}",
            f"{scenario['median_nwp_lead_hours_sun_up']:.1f} h",
        ]
        rows.append("| " + " | ".join(cells) + " |")
    return "\n".join(rows)


def latency_sentence(summary: dict[str, Any]) -> str:
    difference = summary["latency_what_if"]["what_if_minus_published"]
    return (
        f"Second row minus first, paired by day: {_points(difference['mean_difference'])} points of capacity, "
        f"95% interval {_points(difference['ci95_low'])} to {_points(difference['ci95_high'])}."
    )


def render(summary: dict[str, Any]) -> str:
    bootstrap = summary["paired_day_bootstrap"]
    published, what_if = summary["latency_what_if"]["scenarios"]
    hours = summary["sun_up_hours_jst"]
    return "\n\n".join(
        [
            f"# Sensitivity: {summary['clock']}, walk-forward",
            f"```\nrun_id {summary['run_id']} | engine {summary['engine']} | clock {summary['clock']}\n"
            f"train: delivery days from {summary['train_first']}\n"
            f"test : delivery days {summary['test_first']} .. {summary['test_last']}, {summary['folds']} fold(s)\n"
            f"ladder and bootstrap: every model trained and scored on the same frames, slice fingerprint "
            f"{summary['slice_fingerprint']}\n"
            f"latency what-if: same delivery days; its second row changes the slices on purpose\n"
            f"errors per 30-minute slot as a share of {summary['capacity_mw']:,.0f} MW, sun-up hours "
            f"{hours[0]:02d}:00 to {hours[-1] + 1:02d}:00 JST\n```",
            "## Feature ladder\n\n" + ladder_table(summary),
            f"Straight line fitted in the last fold: {summary['linear_fit_last_fold']['intercept_mw']:.0f} MW + "
            f"{summary['linear_fit_last_fold']['slope_mw_per_w_m2']:.2f} MW per W/m2 of mean forecast irradiance.",
            "## Paired day bootstrap\n\n" + bootstrap_table(summary),
            f"Each delivery day's mean absolute error is paired across the two models, and whole days are "
            f"resampled with replacement {bootstrap['draws']:,} times (seed {bootstrap['seed']}). "
            f"A negative difference favours the first model.",
            "## Latency what-if\n\n" + latency_table(summary),
            f"The first row is the archive as published: a backfilled run counts from issue time + "
            f"{_hours_minutes(published['lag_minutes'])}. The second row restamps a scratch copy to issue time + "
            f"{_hours_minutes(what_if['lag_minutes'])} ({summary['latency_what_if']['restamped_rows']:,} rows moved) "
            f"and reruns the same backtest on the same delivery days. {latency_sentence(summary)}",
        ]
    )

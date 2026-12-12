"""Champion versus challenger, in shadow.

Both models are trained and scored by one call to the backtest, fold by fold, on the same
training frame and the same feature frame (the same as-of slices). The challenger never serves:
its predictions are stored next to the champion's and compared. Runs, metrics, models and the
decision are recorded in MLflow; the registry aliases `champion` and `challenger` say which
model version holds which role.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date
from typing import Any

import lightgbm as lgb

from pvpit import backtest, report
from pvpit import model as model_lib
from pvpit.config import data_dir
from pvpit.engine import Engine

EXPERIMENT = "pv_pit_shadow"
# Promotion needs a gain that is unlikely to be fold noise, and must not buy it with bias:
# a biased forecast is a systematic imbalance position, which a lower average error can hide.
MIN_RELATIVE_GAIN = 0.02
MAX_EXTRA_ABS_BIAS = 0.002


@dataclass(frozen=True)
class ShadowOutcome:
    summary: dict[str, object]
    table_markdown: str
    report_markdown: str


def registered_model_name(clock: str) -> str:
    return f"pv_tohoku_{clock}"


def tracking_uri() -> str:
    """A server if one is configured (the Docker Compose stack), else a local SQLite file."""
    return os.environ.get("MLFLOW_TRACKING_URI") or f"sqlite:///{(data_dir() / 'mlflow.db').as_posix()}"


def decide(champion: dict[str, float], challenger: dict[str, float]) -> tuple[str, str]:
    gain = 1.0 - challenger["nMAE_potential"] / champion["nMAE_potential"]
    extra_bias = abs(challenger["nBias_potential"]) - abs(champion["nBias_potential"])
    if gain < MIN_RELATIVE_GAIN:
        return "keep_champion", f"nMAE gain {gain:+.1%} is below the {MIN_RELATIVE_GAIN:.0%} bar"
    if extra_bias > MAX_EXTRA_ABS_BIAS:
        return "keep_champion", f"nMAE gain {gain:+.1%} but absolute bias grows by {extra_bias:.2%} of capacity"
    return "promote_challenger", f"nMAE gain {gain:+.1%} with absolute bias change {extra_bias:+.2%} of capacity"


def _log_to_mlflow(
    result: backtest.BacktestResult,
    specs: tuple[model_lib.ModelSpec, ...],
    metrics_by_model: dict[str, dict[str, float]],
    window: dict[str, object],
    decision: str,
    reason: str,
) -> dict[str, object]:
    import mlflow

    api: Any = mlflow
    uri = tracking_uri()
    api.set_tracking_uri(uri)
    if uri.startswith("sqlite:") and api.get_experiment_by_name(EXPERIMENT) is None:
        # Without this a file-backed store writes models to ./mlruns of whatever the cwd is.
        api.create_experiment(EXPERIMENT, artifact_location=(data_dir() / "mlartifacts").as_uri())
    api.set_experiment(EXPERIMENT)
    name = registered_model_name(result.clock)
    versions: dict[str, str] = {}
    for role, spec in zip(("champion", "challenger"), specs, strict=True):
        with api.start_run(run_name=f"{role}:{spec.name}:{result.run_id}"):
            api.log_params({**{k: str(v) for k, v in spec.params.items()}, **{k: str(v) for k, v in window.items()}})
            api.log_param("boosting_rounds", model_lib.BOOSTING_ROUNDS)
            api.log_metrics(metrics_by_model[spec.name])
            api.set_tags(
                {
                    "role": role,
                    "backtest_run_id": result.run_id,
                    "slice_fingerprint": result.slice_fingerprint,
                    "decision": decision,
                    "decision_reason": reason,
                }
            )
            info = api.lightgbm.log_model(
                result.last_fold_models[spec.name],
                name="model",
                registered_model_name=name,
                pip_requirements=[f"lightgbm=={lgb.__version__}"],
            )
            versions[role] = str(info.registered_model_version)
    client = api.MlflowClient()
    client.set_registered_model_alias(name, "challenger", versions["challenger"])
    serving = versions["challenger"] if decision == "promote_challenger" else versions["champion"]
    client.set_registered_model_alias(name, "champion", serving)
    client.set_model_version_tag(name, serving, "promoted_by_shadow_run", result.run_id)
    return {
        "tracking_uri": uri.split("///")[0],
        "registered_model": name,
        "versions": versions,
        "champion_alias": serving,
    }


def run_shadow(
    engine: Engine,
    clock: str,
    train_first: date,
    test_first: date,
    test_last: date,
    fold_days: int | None,
) -> ShadowOutcome:
    specs = (model_lib.CHAMPION, model_lib.CHALLENGER)
    result = backtest.run_backtest(engine, clock, train_first, test_first, test_last, fold_days, specs)
    metrics = backtest.per_slot_metrics(engine, result.run_id)
    names = (*(spec.name for spec in specs), "persistence", "climatology")
    table = report.overall(metrics, sun_up_only=True, models=names)
    numeric = [c for c in table.columns if c.startswith(("nMAE", "nRMSE", "nBias"))]
    metrics_by_model = {
        str(row["model"]): {column: float(row[column]) for column in numeric} for row in table.to_dict(orient="records")
    }
    decision, reason = decide(metrics_by_model[specs[0].name], metrics_by_model[specs[1].name])
    window: dict[str, object] = {
        "clock": clock,
        "train_first": train_first,
        "test_first": test_first,
        "test_last": test_last,
        "folds": len(result.folds),
        "fold_days": fold_days,
    }
    registry = _log_to_mlflow(result, specs, metrics_by_model, window, decision, reason)
    summary: dict[str, object] = {
        "run_id": result.run_id,
        "engine": engine.name,
        **{key: str(value) for key, value in window.items()},
        "slice_fingerprint": result.slice_fingerprint,
        "champion": specs[0].name,
        "challenger": specs[1].name,
        "challenger_differs_by": {k: str(v) for k, v in specs[1].overrides.items()},
        "decision": decision,
        "reason": reason,
        "metrics": metrics_by_model,
        "mlflow": registry,
    }
    table_markdown = report.markdown(table)
    report_markdown = "\n\n".join(
        [
            f"# Shadow evaluation: {specs[1].name} (challenger) vs {specs[0].name} (champion)",
            f"```\nrun_id {result.run_id} | engine {engine.name} | clock {clock}\n"
            f"test: delivery days {test_first} .. {test_last}, {len(result.folds)} walk-forward fold(s)\n"
            f"both models trained and scored on the same frames; slice fingerprint {result.slice_fingerprint}\n```",
            "## Sun-up slot-hours\n\n" + table_markdown,
            f"## Decision\n\n**{decision}**: {reason}.\n\n"
            f"Rule: promote only if nMAE (potential view) improves by at least {MIN_RELATIVE_GAIN:.0%} and "
            f"absolute bias does not grow by more than {MAX_EXTRA_ABS_BIAS:.1%} of capacity.",
        ]
    )
    return ShadowOutcome(summary, table_markdown, report_markdown)

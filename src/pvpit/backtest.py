"""Backtest: for each fold, train on what was knowable at the fold's first gate, predict the
fold's delivery days, and append the predictions. All timing comes from SQL."""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

import lightgbm as lgb
import pandas as pd

from pvpit import model as model_lib
from pvpit.config import AREA
from pvpit.engine import Engine, sql_text
from pvpit.features import load_features, load_training_set
from pvpit.frames import cell, to_datetime

PREDICTION_COLUMNS = [
    "run_id",
    "clock",
    "model_name",
    "decision_ts",
    "slot_start",
    "prediction_mw",
    "served_by",
    "train_cutoff",
    "created_at",
]


FINGERPRINT_COLUMNS = ["slot_start", "decision_ts", "nwp_issue_time", "feature_asof_max"]


@dataclass(frozen=True)
class Fold:
    test_first: date
    test_last: date


@dataclass(frozen=True)
class BacktestResult:
    run_id: str
    clock: str
    train_first: date
    folds: tuple[Fold, ...]
    training_rows: tuple[int, ...]
    predictions: int
    # Hash of every (slot, decision time, forecast run, freshest input) the run was scored on
    # and of each fold's training cutoff: two runs with the same value saw the same world.
    slice_fingerprint: str = ""
    last_fold_models: dict[str, lgb.Booster] = field(default_factory=dict)


def make_folds(test_first: date, test_last: date, fold_days: int | None) -> tuple[Fold, ...]:
    if fold_days is None:
        return (Fold(test_first, test_last),)
    folds: list[Fold] = []
    start = test_first
    while start <= test_last:
        end = min(start + timedelta(days=fold_days - 1), test_last)
        folds.append(Fold(start, end))
        start = end + timedelta(days=1)
    return tuple(folds)


def asof_audit(engine: Engine, clock: str, first: date, last: date) -> dict[str, int]:
    """Count feature rows whose newest input is later than their decision. Must be zero.

    An audit, not the guard: the guard is the predicate inside the table function. This only
    catches an input that is included in feature_asof_max, so a new join must add itself there."""
    frame = engine.query(
        sql_text("sql/checks/asof_audit.sql"),
        {"first_delivery_date": first, "last_delivery_date": last, "clock": clock},
    )
    result = {name: int(cell(frame, name)) for name in ("slot_rows", "newer_than_decision")}
    if result["newer_than_decision"]:
        raise RuntimeError(f"as-of audit failed: {result}")
    return result


def first_gate(engine: Engine, delivery_date: date, clock: str) -> datetime:
    """The earliest decision time of a delivery day, asked of the same SQL that builds features."""
    frame = engine.query(
        "SELECT MIN(decision_ts) AS gate FROM core.asof_features(@first_delivery_date, @last_delivery_date, @clock)",
        {"first_delivery_date": delivery_date, "last_delivery_date": delivery_date, "clock": clock},
    )
    return to_datetime(cell(frame, "gate"))


def _rows(features: pd.DataFrame, name: str, value: pd.Series, served_by: pd.Series | str) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "model_name": name,
            "decision_ts": features["decision_ts"],
            "slot_start": features["slot_start"],
            "prediction_mw": value.astype("float64"),
            "served_by": served_by,
        }
    )


def predict_fold(
    trained: lgb.Booster | None,
    features: pd.DataFrame,
    name: str = model_lib.MODEL_NAME,
    with_baselines: bool = True,
) -> pd.DataFrame:
    """Model where its inputs made the gate, the fallback chain where they did not.
    `trained=None` is the deadline branch: no model run at all, everything from the chain."""
    fallback_value, fallback_rung = model_lib.fallback_chain(features)
    ready = features["nwp_complete"].astype(bool)
    model_value = fallback_value.copy()
    served_by = fallback_rung.copy()
    if trained is not None and ready.any():
        model_value[ready] = model_lib.predict(trained, features[ready])
        served_by[ready] = "model"
    model_rows = _rows(features, name, model_value, served_by)
    if not with_baselines:
        return model_rows
    climatology = features["climatology_mw"].astype("float64")
    return pd.concat(
        [
            model_rows,
            _rows(features, "persistence", fallback_value, fallback_rung),
            _rows(
                features,
                "climatology",
                climatology.fillna(0.0),
                climatology.isna().map({True: "zero", False: "climatology"}),
            ),
        ],
        ignore_index=True,
    )


def run_backtest(
    engine: Engine,
    clock: str,
    train_first: date,
    test_first: date,
    test_last: date,
    fold_days: int | None = None,
    specs: tuple[model_lib.ModelSpec, ...] = (model_lib.CHAMPION,),
) -> BacktestResult:
    """Every spec is trained and scored inside the same loop, on the same two frames per fold,
    so a comparison between specs can only differ by the model."""
    run_id = f"{clock}-{datetime.now(UTC):%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:6]}"
    fingerprint = hashlib.sha256()
    models: dict[str, lgb.Booster] = {}
    folds = make_folds(test_first, test_last, fold_days)
    frames: list[pd.DataFrame] = []
    training_rows: list[int] = []
    for fold in folds:
        cutoff = first_gate(engine, fold.test_first, clock)
        # Every delivery day before the fold is offered; the label cutoff inside the SQL keeps
        # only the slots whose actuals were already published at this fold's first gate.
        training = load_training_set(engine, train_first, fold.test_first - timedelta(days=1), clock, cutoff)
        training_rows.append(int(training["nwp_complete"].astype(bool).sum()))
        features = load_features(engine, fold.test_first, fold.test_last, clock)
        fingerprint.update(f"{cutoff.isoformat()}|{training_rows[-1]}|".encode())
        fingerprint.update(features[FINGERPRINT_COLUMNS].to_csv(index=False).encode())
        for position, spec in enumerate(specs):
            models[spec.name] = model_lib.train(training, spec)
            predictions = predict_fold(models[spec.name], features, spec.name, with_baselines=position == 0)
            predictions["train_cutoff"] = cutoff
            frames.append(predictions)
    out = pd.concat(frames, ignore_index=True)
    out["run_id"] = run_id
    out["clock"] = clock
    out["created_at"] = datetime.now(UTC)
    for column in ("decision_ts", "slot_start", "train_cutoff", "created_at"):
        out[column] = pd.to_datetime(out[column], utc=True)
    written = engine.append_rows("serving.prediction", out[PREDICTION_COLUMNS])
    return BacktestResult(
        run_id, clock, train_first, folds, tuple(training_rows), written, fingerprint.hexdigest()[:16], models
    )


def price_weighted(engine: Engine, run_id: str, label_cutoff: datetime | None = None) -> pd.DataFrame:
    return engine.query(
        sql_text("sql/eval/price_weighted.sql"),
        {"run_id": run_id, "label_cutoff": label_cutoff or datetime.now(UTC), "area": AREA},
    )


def per_slot_metrics(engine: Engine, run_id: str, label_cutoff: datetime | None = None) -> pd.DataFrame:
    return engine.query(
        sql_text("sql/eval/per_slot_metrics.sql"),
        {"run_id": run_id, "label_cutoff": label_cutoff or datetime.now(UTC)},
    )

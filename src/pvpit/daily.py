"""The daily gate run: what the Airflow DAG executes for one delivery day.

Every function takes the delivery date and derives its cutoffs from the gate of that day, so a
DAG run replayed for a past date sees what was knowable at that gate, including labels. (A live
run at 09:20 sees slightly less: whatever is ingested between 09:20 and 10:00.)
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import lightgbm as lgb
import pandas as pd

from pvpit import backtest, pipeline, report
from pvpit import model as model_lib
from pvpit.config import data_dir
from pvpit.engine import Engine, sql_text
from pvpit.features import load_features, load_training_set
from pvpit.frames import to_date
from pvpit.ingest import fetch_jepx, fetch_openmeteo, fetch_tohoku
from pvpit.ingest.parse import JST_OFFSET

CLOCK = "day_ahead"


def _attempt(source: str, fetch: Callable[[], object]) -> object:
    try:
        return fetch()
    except (httpx.HTTPError, OSError, RuntimeError, ValueError) as exc:
        print(f"fetch of {source} failed, continuing with what the archive holds: {exc!r}", file=sys.stderr, flush=True)
        return {"error": repr(exc)}


def _fetch_nwp(now: datetime) -> dict[str, int]:
    fetched, _, missing = fetch_openmeteo.fetch_runs((now - timedelta(days=3)).date(), now.date())
    return {"fetched": fetched, "provider_missing": missing}


def fetch_latest() -> dict[str, object]:
    """Download what the sources have published since the last run.

    A source that is down must not stop the run. The gate check decides from what the archive
    holds, so an outage ends in the fallback forecast instead of in no forecast; the error is
    returned so the run log names the source."""
    now = datetime.now(UTC)
    return {
        "actuals": _attempt("actuals", lambda: fetch_tohoku.fetch_all((now + timedelta(hours=9)).date())),
        "nwp": _attempt("nwp", lambda: _fetch_nwp(now)),
        "prices": _attempt("prices", lambda: fetch_jepx.fetch_all(now.date())),
    }


def fetch_recent() -> dict[str, object]:
    """The light fetch, for polling every hour: new forecast runs and the same-day actuals
    files (yesterday's too, because its last slots are published after midnight)."""
    now = datetime.now(UTC)
    today_jst = (now + JST_OFFSET).date()
    return {
        "actuals": _attempt("actuals", lambda: fetch_tohoku.fetch_realtime([today_jst - timedelta(days=1), today_jst])),
        "nwp": _attempt("nwp", lambda: _fetch_nwp(now)),
    }


FULL_FETCH_FROM_HOUR_JST = 9


def full_fetch_due(now: datetime, state_path: Path) -> bool:
    """One full fetch per JST day, from 09:00, in time for the 10:00 gate. It re-reads every
    monthly file for silent revisions and takes the prices; too heavy to repeat every hour."""
    local = now + JST_OFFSET
    if local.hour < FULL_FETCH_FROM_HOUR_JST:
        return False
    last = state_path.read_text(encoding="utf-8").strip() if state_path.exists() else ""
    return last != str(local.date())


def model_path(delivery_date: date) -> Path:
    return data_dir() / "models" / f"candidate_{delivery_date:%Y%m%d}.txt"


def first_ready_day(engine: Engine, clock: str = CLOCK) -> date:
    first_run, last_run = pipeline.archive_span(engine)
    ready = pipeline.gate_readiness(engine, first_run, last_run + timedelta(days=2), clock)
    return to_date(ready.loc[ready["model_ready"].astype(bool), "delivery_date"].min())


def gate(engine: Engine, delivery_date: date) -> dict[str, object]:
    ready = pipeline.gate_readiness(engine, delivery_date, delivery_date, CLOCK).iloc[0]
    return {
        "delivery_date": str(delivery_date),
        "decision_ts": pd.Timestamp(ready["decision_ts"]).isoformat(),
        "model_ready": bool(ready["model_ready"]),
        "slots_with_complete_nwp": int(ready["slots_with_complete_nwp"]),
        "freshest_run_used": None
        if pd.isna(ready["freshest_run_used"])
        else pd.Timestamp(ready["freshest_run_used"]).isoformat(),
    }


def train(engine: Engine, delivery_date: date) -> dict[str, object]:
    cutoff = backtest.first_gate(engine, delivery_date, CLOCK)
    training = load_training_set(engine, first_ready_day(engine), delivery_date - timedelta(days=1), CLOCK, cutoff)
    booster = model_lib.train(training)
    path = model_path(delivery_date)
    path.parent.mkdir(parents=True, exist_ok=True)
    booster.save_model(str(path))
    return {
        "train_cutoff": cutoff.isoformat(),
        "training_rows": int(training["nwp_complete"].astype(bool).sum()),
        "last_label_known_at": pd.Timestamp(training["label_known_at"].max()).isoformat(),
        "model_path": str(path),
    }


def backtest_recent(engine: Engine, delivery_date: date, test_days: int = 14, fold_days: int = 7) -> dict[str, object]:
    """Walk-forward over the most recent days whose actuals were published at this gate."""
    cutoff = backtest.first_gate(engine, delivery_date, CLOCK)
    labelled = engine.query(sql_text("sql/queries/label_days.sql"), {"label_cutoff": cutoff})
    test_last = to_date(labelled["delivery_date"].max())
    test_first = test_last - timedelta(days=test_days - 1)
    result = backtest.run_backtest(engine, CLOCK, first_ready_day(engine), test_first, test_last, fold_days)
    metrics = backtest.per_slot_metrics(engine, result.run_id, cutoff)
    overall = report.overall(metrics, sun_up_only=True)
    nmae = dict(zip(overall["model"].tolist(), overall["nMAE_potential"].tolist(), strict=True))
    return {
        "run_id": result.run_id,
        "test_first": str(test_first),
        "test_last": str(test_last),
        "folds": len(result.folds),
        "nmae_potential": {name: round(float(nmae[name]), 5) for name in report.MODELS},
    }


def forecast(engine: Engine, delivery_date: date, use_model: bool) -> dict[str, object]:
    features = load_features(engine, delivery_date, delivery_date, CLOCK)
    booster = lgb.Booster(model_file=str(model_path(delivery_date))) if use_model else None
    rows = backtest.predict_fold(booster, features)
    rows = rows[rows["model_name"] == model_lib.MODEL_NAME].copy()
    # Full timestamp, so "latest" by run id is latest in time even across re-runs on other days.
    rows["run_id"] = f"forecast-{delivery_date:%Y%m%d}-{datetime.now(UTC):%Y%m%dT%H%M%SZ}"
    rows["clock"] = CLOCK
    rows["train_cutoff"] = backtest.first_gate(engine, delivery_date, CLOCK) if use_model else pd.NaT
    rows["created_at"] = datetime.now(UTC)
    for column in ("decision_ts", "slot_start", "train_cutoff", "created_at"):
        rows[column] = pd.to_datetime(rows[column], utc=True)
    engine.append_rows("serving.prediction", rows[backtest.PREDICTION_COLUMNS])
    served = rows["served_by"].value_counts().to_dict()
    return {
        "run_id": str(rows["run_id"].iloc[0]),
        "slots": len(rows),
        "served_by": {str(k): int(v) for k, v in served.items()},
        "peak_mw": round(float(rows["prediction_mw"].max()), 1),
    }


def forecast_status(engine: Engine, delivery_date: date) -> dict[str, object]:
    """What the latest forecast for a delivery day was served by. Used by the DAG smoke test."""
    rows = engine.query(
        sql_text("sql/queries/latest_forecast.sql"), {"run_prefix": f"forecast-{delivery_date:%Y%m%d}-"}
    )
    served = dict(zip(rows["served_by"].tolist(), rows["slots"].tolist(), strict=True))
    return {"delivery_date": str(delivery_date), "served_by": {str(k): int(v) for k, v in served.items()}}

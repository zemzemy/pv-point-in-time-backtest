"""`pvpit page`: one self-contained HTML file that shows what a gate saw and what the backtest scored.

Read-only and deliberately thin, like `pvpit asof`. Which forecast run a gate used is asked of
`core.asof_features`; which actuals were published by then is asked of `core.labels_asof`; the
headline numbers are read from the report files. The page draws those answers and refuses to
render if the stored predictions no longer reproduce the report. It holds no time logic of its own.
"""

from __future__ import annotations

import json
import math
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd

from pvpit import report
from pvpit.config import ARCHIVE_LIVE_SINCE, NWP_LATENCY_MARGIN, NWP_MEASURED_LATENCY
from pvpit.engine import Engine, sql_text
from pvpit.features import load_features
from pvpit.frames import to_date, to_datetime
from pvpit.ingest.parse import JST_OFFSET

CLOCK = "day_ahead"
TEMPLATE = Path(__file__).with_name("page_template.html")
PLACEHOLDER = "__PVPIT_DATA__"
# The timeline shows the two days before the delivery day and the delivery day itself. Display
# only: nothing is selected by it. A day-ahead gate is 14 h before delivery and the as-of
# function ignores runs issued more than 30 h before the gate, so every run it can return is in view.
DAYS_BEFORE_DELIVERY = 2
SLOTS_PER_DAY = 48
TOLERANCE = 1e-9


def _iso(value: Any) -> str | None:
    if value is None or pd.isna(value):
        return None
    return str(pd.Timestamp(value).tz_convert("UTC").isoformat())


def _number(value: Any, digits: int = 1) -> float | None:
    if value is None or pd.isna(value):
        return None
    out = float(value)
    return None if math.isnan(out) else round(out, digits)


def _day_start(day: date) -> datetime:
    """00:00 Japan time of a delivery day."""
    return datetime(day.year, day.month, day.day, tzinfo=UTC) - JST_OFFSET


def _utc(frame: pd.DataFrame, *columns: str) -> pd.DataFrame:
    out = frame.copy()
    for column in columns:
        out[column] = pd.to_datetime(out[column], utc=True)
    return out


def _labels(engine: Engine, cutoff: datetime, first_slot: datetime, last_slot: datetime) -> pd.DataFrame:
    frame = engine.query(
        sql_text("sql/queries/page_labels.sql"),
        {"label_cutoff": cutoff, "first_slot": first_slot, "last_slot": last_slot},
    )
    return _utc(frame, "slot_start", "known_at")


def _runs(engine: Engine, first_issue: datetime, last_issue: datetime) -> pd.DataFrame:
    frame = engine.query(sql_text("sql/queries/page_runs.sql"), {"first_issue": first_issue, "last_issue": last_issue})
    return _utc(frame, "issue_time", "available_at", "last_available_at")


def _gate_view(
    engine: Engine, delivery_day: date, day_features: pd.DataFrame, runs: pd.DataFrame, final_labels: pd.DataFrame
) -> dict[str, Any]:
    decisions = pd.to_datetime(day_features["decision_ts"], utc=True)
    gate = to_datetime(decisions.min())
    # The function's own answer: the run behind each slot of this delivery day.
    used = pd.to_datetime(day_features["nwp_issue_time"], utc=True).dropna().value_counts()
    first_slot = _day_start(delivery_day - timedelta(days=DAYS_BEFORE_DELIVERY))
    shown_runs = runs[runs["issue_time"].between(first_slot, _day_start(delivery_day))]
    last_slot = _day_start(delivery_day) - timedelta(minutes=30)
    # The label function's own answer: every slot published by the gate, in the version of that moment.
    at_gate: dict[Any, dict[Any, Any]] = {
        row["slot_start"]: row for row in _labels(engine, gate, first_slot, last_slot).to_dict("records")
    }
    final = final_labels[final_labels["slot_start"].between(first_slot, last_slot)]
    actuals = []
    for row in final.itertuples(index=False):
        version = at_gate.get(row.slot_start)
        known = version is not None
        gate_mw = _number(version["solar_potential_mw"]) if version is not None else None
        final_mw = _number(row.solar_potential_mw)
        actuals.append(
            {
                "slot_start": _iso(row.slot_start),
                "at_gate": known,
                "gate_mw": gate_mw,
                "final_mw": final_mw,
                # The value to draw: what the gate had for a slot it knew, today's value for the rest.
                "shown_mw": gate_mw if known else final_mw,
                "known_at": _iso(version["known_at"] if version is not None else row.known_at),
            }
        )
    ages = day_features["persistence_age_hours"].dropna().astype("float64")
    newest = pd.to_datetime(day_features["feature_asof_max"], utc=True).max()
    return {
        "gate": _iso(gate),
        "window_start": _iso(pd.Timestamp(first_slot)),
        "runs": [
            {
                "issue_time": _iso(row.issue_time),
                "available_at": _iso(row.available_at),
                "last_available_at": _iso(row.last_available_at),
                "basis": str(row.availability_basis),
                "used_slots": int(used.get(row.issue_time, 0)),
            }
            for row in shown_runs.itertuples(index=False)
        ],
        "actuals": actuals,
        "persistence_age_hours": sorted({int(age) for age in ages}),
        # The function reports 1970 when a row had no input at all.
        "newest_input": None if pd.isna(newest) or newest.year == 1970 else _iso(newest),
    }


def gate_view(engine: Engine, delivery_day: date, report_time: datetime) -> dict[str, Any]:
    """What the day-ahead gate of one delivery day could see, as the two as-of functions answer."""
    day_features = load_features(engine, delivery_day, delivery_day, CLOCK)
    first_slot = _day_start(delivery_day - timedelta(days=DAYS_BEFORE_DELIVERY))
    runs = _runs(engine, first_slot, _day_start(delivery_day))
    final = _labels(engine, report_time, first_slot, _day_start(delivery_day + timedelta(days=1)))
    return _gate_view(engine, delivery_day, day_features, runs, final)


def _daily_nmae(
    engine: Engine, run_id: str, hours: list[int], days: list[date], report_time: datetime
) -> tuple[pd.DataFrame, dict[str, float]]:
    """Mean absolute error over the sun-up hours as a share of capacity: per delivery day and
    model, and over all slots of the window (the slot-weighted number the report prints)."""
    frame = engine.query(sql_text("sql/eval/daily_abs_error.sql"), {"run_id": run_id, "label_cutoff": report_time})
    kept = frame[frame["hour_jst"].astype("int64").isin(hours)].copy()
    kept["delivery_date"] = [pd.Timestamp(day).date() for day in kept["delivery_date"]]
    totals = kept.groupby(["delivery_date", "model_name"])[["abs_error_share_sum", "slots"]].sum()
    scored = totals["slots"].unstack("model_name").reindex(days).fillna(0).astype("int64")
    expected = 2 * len(hours)
    for day, row in scored.iterrows():
        if any(int(count) != expected for count in row):
            raise RuntimeError(
                f"delivery day {day}: {sorted({int(count) for count in row})} scored daylight slots per model where "
                f"{expected} are expected. Actuals for every test day must be published at the report time."
            )
    daily = (totals["abs_error_share_sum"] / totals["slots"]).unstack("model_name")
    by_model = totals.groupby("model_name").sum()
    overall = (by_model["abs_error_share_sum"] / by_model["slots"]).to_dict()
    return daily, {str(name): float(value) for name, value in overall.items()}


def check_coverage(stored: pd.DataFrame, days: list[date]) -> None:
    """Every model has exactly one stored prediction for each of the 48 slots of each test day."""
    frame = stored[["model_name", "slot_start"]].reset_index(drop=True)
    frame["delivery_date"] = (frame["slot_start"] + JST_OFFSET).dt.date
    grouped = frame.groupby(["model_name", "delivery_date"])["slot_start"].agg(["size", "nunique"])
    counted: dict[Any, dict[Any, Any]] = grouped.to_dict("index")
    for name in report.MODELS:
        for day in days:
            found = counted.get((name, day), {"size": 0, "nunique": 0})
            rows, slots = int(found["size"]), int(found["nunique"])
            if rows != SLOTS_PER_DAY or slots != SLOTS_PER_DAY:
                raise RuntimeError(
                    f"delivery day {day}: {rows} stored predictions of {name} over {slots} slots, where exactly "
                    f"{SLOTS_PER_DAY} are expected. This is not the complete run the report describes."
                )


def _check_against_report(overall: dict[str, float], walk: dict[str, Any]) -> None:
    """The headline number only: error over the daylight slots, per model. It catches a report and a
    warehouse that have drifted apart (another run, revised actuals); it does not compare every metric."""
    published = {str(row["model"]): float(row["nMAE_potential"]) for row in walk["overall_sun_up"]}
    for name in report.MODELS:
        if name not in published or name not in overall:
            raise RuntimeError(
                f"the report or the stored run has no headline error for {name}: nothing to check against"
            )
    for name, reported in published.items():
        if name not in overall:
            continue
        if abs(overall[name] - reported) > TOLERANCE:
            raise RuntimeError(
                f"the stored predictions of run {walk['run_id']} and the report disagree for {name}: "
                f"{overall[name]:.6f} against {reported:.6f}. Actuals may have been revised "
                "since the report was written: run the walk-forward backtest again, then render the page."
            )


def _slots(
    day: date, day_features: pd.DataFrame, predictions: dict[str, pd.DataFrame], final: pd.DataFrame
) -> list[dict[str, Any]]:
    start = _day_start(day)
    labels = final.set_index("slot_start")
    rows = []
    for feature in day_features.sort_values("slot_index").to_dict("records"):
        slot_start = start + timedelta(minutes=30 * int(feature["slot_index"]))
        label = labels.loc[slot_start] if slot_start in labels.index else None
        row: dict[str, Any] = {
            "slot": int(feature["slot_index"]),
            "ghi_mean": _number(feature["ghi_mean"]),
            "actual_mw": _number(label["solar_potential_mw"]) if label is not None else None,
            "metered_mw": _number(label["solar_mw"]) if label is not None else None,
            "curtailed": bool(label["is_curtailed"]) if label is not None else False,
        }
        for name in report.MODELS:
            stored = predictions[name]
            row[f"{name}_mw"] = _number(stored.at[slot_start, "prediction_mw"]) if slot_start in stored.index else None
        model_rows = predictions["lightgbm"]
        row["served_by"] = str(model_rows.at[slot_start, "served_by"]) if slot_start in model_rows.index else None
        rows.append(row)
    return rows


def served_counts(slots: list[dict[str, Any]], hours: list[int]) -> tuple[dict[str, int], dict[str, int]]:
    """Slots of one day by the rung of the fallback chain that wrote them: over the whole day, and
    over the sun-up hours, which are the only slots the headline error counts."""
    whole: dict[str, int] = {}
    scored: dict[str, int] = {}
    for slot in slots:
        if slot["served_by"] is None:
            continue
        rung = str(slot["served_by"])
        whole[rung] = whole.get(rung, 0) + 1
        if int(slot["slot"]) // 2 in hours:
            scored[rung] = scored.get(rung, 0) + 1
    return whole, scored


def collect(
    engine: Engine, walk: dict[str, Any], sensitivity: dict[str, Any] | None, report_time: datetime | None = None
) -> dict[str, Any]:
    """Everything the page draws, for the delivery days of one stored walk-forward run."""
    report_time = report_time or datetime.now(UTC)
    run_id = str(walk["run_id"])
    if sensitivity is not None and sensitivity["slice_fingerprint"] != walk["slice_fingerprint"]:
        raise RuntimeError("the sensitivity report and the walk-forward report disagree about the slices they ran on")
    stored = _utc(engine.query(sql_text("sql/queries/page_predictions.sql"), {"run_id": run_id}), "slot_start")
    if stored.empty:
        raise RuntimeError(
            f"no predictions for run {run_id} in this warehouse: run the walk-forward backtest on it first"
        )
    predictions = {str(name): part.set_index("slot_start") for name, part in stored.groupby("model_name")}
    first, last = date.fromisoformat(walk["test_first"]), date.fromisoformat(walk["test_last"])
    test_days = [first + timedelta(days=offset) for offset in range((last - first).days + 1)]
    check_coverage(stored, test_days)
    hours = [int(hour) for hour in walk["sun_up_hours_jst"]]
    daily, overall = _daily_nmae(engine, run_id, hours, test_days, report_time)
    _check_against_report(overall, walk)

    features = load_features(engine, first, last, CLOCK)
    features["delivery_date"] = [pd.Timestamp(day).date() for day in features["delivery_date"]]
    window_start = _day_start(first - timedelta(days=DAYS_BEFORE_DELIVERY))
    runs = _runs(engine, window_start, _day_start(last))
    final = _labels(engine, report_time, window_start, _day_start(last + timedelta(days=1)))
    days = []
    for key, day_features in features.groupby("delivery_date", sort=True):
        day = to_date(key)
        slots = _slots(day, day_features, predictions, final)
        served, served_sun_up = served_counts(slots, hours)
        days.append(
            {
                "delivery_date": str(day),
                "nmae": {name: _number(daily.at[day, name], 12) for name in report.MODELS},
                "served_by": served,
                "served_by_sun_up": served_sun_up,
                "slots": slots,
                "gate": _gate_view(engine, day, day_features, runs, final),
            }
        )
    archive = engine.query(sql_text("sql/queries/page_archive.sql")).iloc[0]
    return {
        "meta": {
            "run_id": run_id,
            "engine": str(walk.get("engine", engine.name)),
            "clock": CLOCK,
            "test_first": str(first),
            "test_last": str(last),
            "test_days": len(days),
            "folds": walk.get("folds"),
            "fold_days": sensitivity.get("fold_days") if sensitivity else None,
            "capacity_mw": float(walk["capacity_mw"]),
            "sun_up_hours_jst": list(walk["sun_up_hours_jst"]),
            "slice_fingerprint": str(walk["slice_fingerprint"]),
            "asof_audit": walk.get("asof_audit"),
            "generated_at": _iso(pd.Timestamp(report_time)),
            "archive_live_since": _iso(pd.Timestamp(ARCHIVE_LIVE_SINCE)),
            "measured_latency_minutes": int(NWP_MEASURED_LATENCY.total_seconds() // 60),
            "latency_margin_minutes": int(NWP_LATENCY_MARGIN.total_seconds() // 60),
        },
        "headline": walk["overall_sun_up"],
        "sensitivity": sensitivity,
        "archive": {str(name): int(value) for name, value in archive.items()},
        "days": days,
    }


def render(data: dict[str, Any]) -> str:
    """The template with the data embedded. One file: no script, style or font is loaded from anywhere."""
    # No "<" survives in the data, so no text in it can end the script block or start a new tag.
    payload = json.dumps(data, separators=(",", ":"), allow_nan=False).replace("<", "\\u003c")
    template = TEMPLATE.read_text(encoding="utf-8")
    if template.count(PLACEHOLDER) != 1:
        raise RuntimeError("the page template must hold the data placeholder exactly once")
    return template.replace(PLACEHOLDER, payload)


def write(engine: Engine, report_dir: Path, out_path: Path) -> dict[str, Any]:
    walk = json.loads((report_dir / f"{CLOCK}_walk_forward.json").read_text(encoding="utf-8"))
    sensitivity_path = report_dir / f"{CLOCK}_sensitivity.json"
    sensitivity = json.loads(sensitivity_path.read_text(encoding="utf-8")) if sensitivity_path.exists() else None
    data = collect(engine, walk, sensitivity)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(render(data), encoding="utf-8", newline="\n")
    return {"page": str(out_path), "run_id": data["meta"]["run_id"], "days": len(data["days"])}

"""`pvpit asof`: what one decision saw, in plain text.

Read-only and deliberately thin: it prints columns the as-of function already returns, so it
cannot disagree with what training and the backtest use.
"""

from __future__ import annotations

from datetime import date, timedelta, timezone
from typing import Any

import pandas as pd

from pvpit import backtest
from pvpit.config import SLOT_MINUTES
from pvpit.engine import Engine
from pvpit.features import load_features

JST = timezone(timedelta(hours=9))


def _clock_time(slot_index: int) -> str:
    minutes = slot_index * SLOT_MINUTES
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _stamp(value: Any) -> str:
    moment: Any = pd.to_datetime(value, utc=True)
    return str(moment.tz_convert(JST).strftime("%Y-%m-%d %H:%M"))


def _ranges(frame: pd.DataFrame, column: str) -> list[tuple[int, int, object]]:
    """Consecutive slots that share a value, as (first slot, last slot, value)."""
    found: list[tuple[int, int, object]] = []
    for slot, value in zip(frame["slot_index"].astype(int), frame[column], strict=True):
        key: object = None if pd.isna(value) else value
        if found and found[-1][2] == key and found[-1][1] == slot - 1:
            found[-1] = (found[-1][0], slot, key)
        else:
            found.append((slot, slot, key))
    return found


def describe(engine: Engine, delivery_day: date, clock: str) -> str:
    frame = load_features(engine, delivery_day, delivery_day, clock).sort_values("slot_index")
    if frame.empty:
        return f"delivery day {delivery_day}: outside the archive"
    audit = backtest.asof_audit(engine, clock, delivery_day, delivery_day)
    decisions = pd.to_datetime(frame["decision_ts"], utc=True)
    lines = [f"delivery day {delivery_day} | clock {clock} | times in Japan time"]
    if decisions.nunique() == 1:
        lines.append(f"decision time      {_stamp(decisions.iloc[0])}")
    else:
        lines.append(f"decision time      one per slot, from {_stamp(decisions.min())} to {_stamp(decisions.max())}")
    lines.append("forecast run used")
    for first, last, issue in _ranges(frame, "nwp_issue_time"):
        what = "no usable run, the fallback serves these" if issue is None else f"run issued {_stamp(issue)}"
        lines.append(f"  slots {_clock_time(first)}-{_clock_time(last)}  {what}")
    lines.append("persistence (most recent same slot already published)")
    for first, last, age in _ranges(frame, "persistence_age_hours"):
        what = "nothing published yet" if age is None else f"{int(float(str(age)))} h before delivery"
        lines.append(f"  slots {_clock_time(first)}-{_clock_time(last)}  {what}")
    newest = pd.to_datetime(frame["feature_asof_max"], utc=True).max()
    lines.append(f"newest input used  {_stamp(newest) if not pd.isna(newest) else 'none'}")
    lines.append(
        f"rows with an input newer than their decision: {audit['newer_than_decision']} of {audit['slot_rows']}"
    )
    return "\n".join(lines)

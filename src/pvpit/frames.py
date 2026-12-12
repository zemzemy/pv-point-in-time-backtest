"""Typed access to single values in a result frame. pandas hands back a wide union for a
cell; these helpers turn it into the one type the caller expects, or fail loudly."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

import pandas as pd


def cell(frame: pd.DataFrame, column: str, row: int = 0) -> Any:
    return frame[column].tolist()[row]


def to_datetime(value: Any) -> datetime:
    stamp = pd.Timestamp(value)
    if pd.isna(stamp):
        raise ValueError("expected a timestamp, got a null")
    out: datetime = stamp.to_pydatetime()
    return out


def to_date(value: Any) -> date:
    return to_datetime(value).date()

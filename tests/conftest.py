from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime

import pytest

from pvpit import pipeline
from pvpit.engine import DuckDBEngine, Engine


@pytest.fixture
def engine() -> Iterator[Engine]:
    """A fresh in-memory warehouse with schemas, SQL functions and reference tables.

    The archive is declared live since 2026-01-01, so rows planted with 2026 timestamps are
    stamped with their fetch time, as they would be in live operation."""
    instance = DuckDBEngine(":memory:")
    pipeline.step_setup(instance, live_since=datetime(2026, 1, 1, tzinfo=UTC))
    yield instance
    instance.con.close()

"""Properties of the SQL files themselves."""

from __future__ import annotations

import re

import pytest
import sqlglot
from sqlglot import exp

from pvpit.config import repo_root
from pvpit.engine import Engine, to_duckdb
from tests.helpers import jst, plant_actuals, plant_nwp_run, settle, utc

SQL_FILES = sorted((repo_root() / "sql").rglob("*.sql"))


@pytest.mark.parametrize("path", SQL_FILES, ids=lambda p: p.relative_to(repo_root()).as_posix())
def test_sql_parses_as_bigquery_and_is_a_single_read_only_statement(path: object) -> None:
    text = path.read_text(encoding="utf-8")  # type: ignore[attr-defined]
    statements = sqlglot.parse(text, read="bigquery")
    assert len(statements) == 1
    tree = statements[0]
    assert tree is not None
    # Append-only by construction: no file can update, delete or merge. Writes are append or
    # truncate *jobs* chosen by the engine, never statements a query author can slip in.
    assert not list(tree.find_all(exp.Insert, exp.Update, exp.Delete, exp.Merge, exp.Drop))
    assert isinstance(tree, exp.Select | exp.Union)
    assert to_duckdb(text)


def test_the_asof_predicates_exist_in_exactly_one_place() -> None:
    """One canonical as-of join: no second copy in SQL, and no time filtering in Python."""
    # Any comparison on an availability column, either way round.
    pattern = re.compile(
        r"\b(available_at|known_at)\b\s*(<=|>=|<>|!=|<|>|BETWEEN\b)|(<=|>=|<>|!=|<|>)\s*(\w+\.)?(available_at|known_at)\b",
        re.IGNORECASE,
    )
    holders = {
        p.relative_to(repo_root()).as_posix() for p in SQL_FILES if pattern.search(p.read_text(encoding="utf-8"))
    }
    assert holders == {"sql/tvf/asof_features.sql", "sql/tvf/labels_asof.sql"}
    python_filter = re.compile(r"(available_at|known_at|decision_ts)[\"'\]]*\s*(<=|>=|<|>)")
    offenders = [
        p.name
        for p in (repo_root() / "src" / "pvpit").rglob("*.py")
        if python_filter.search(p.read_text(encoding="utf-8"))
    ]
    assert offenders == []


def test_per_slot_metrics_match_hand_arithmetic(engine: Engine) -> None:
    import pandas as pd

    capacity = 9960.0
    slots = [jst(2026, 6, 8, 12, 0), jst(2026, 6, 8, 12, 30), jst(2026, 6, 9, 12, 0)]
    plant_actuals(engine, [(slots[0], 4000.0), (slots[1], 5000.0)], jst(2026, 6, 9, 1))
    plant_actuals(engine, [(slots[2], 3000.0)], jst(2026, 6, 10, 1), curtailed=2000.0)  # potential 5000
    plant_nwp_run(engine, utc(2026, 6, 7, 12), utc(2026, 6, 7, 16))
    settle(engine)
    predictions = pd.DataFrame(
        {
            "run_id": "r1",
            "clock": "day_ahead",
            "model_name": "lightgbm",
            "decision_ts": [jst(2026, 6, 7, 10), jst(2026, 6, 7, 10), jst(2026, 6, 8, 10)],
            "slot_start": slots,
            "prediction_mw": [4300.0, 4900.0, 4000.0],  # errors +300, -100, -1000 (vs potential)
            "served_by": "model",
            "train_cutoff": jst(2026, 6, 1),
            "created_at": jst(2026, 6, 11),
        }
    )
    for column in ("decision_ts", "slot_start", "train_cutoff", "created_at"):
        predictions[column] = pd.to_datetime(predictions[column], utc=True)
    engine.append_rows("serving.prediction", predictions)
    from pvpit.backtest import per_slot_metrics

    row = per_slot_metrics(engine, "r1", jst(2026, 6, 11)).iloc[0]
    assert (row["hour_jst"], row["lead_hour"]) == (12, 26)
    assert (row["all_slots"], row["scored_slots"], row["masked_curtailed_slots"]) == (3, 2, 1)
    assert row["nmae_metered"] == pytest.approx((300 + 100) / 2 / capacity)
    assert row["nbias_metered"] == pytest.approx((300 - 100) / 2 / capacity)
    assert row["nrmse_metered"] == pytest.approx(((300**2 + 100**2) / 2) ** 0.5 / capacity)
    assert row["nmae_potential"] == pytest.approx((300 + 100 + 1000) / 3 / capacity)

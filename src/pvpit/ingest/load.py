"""Landing zone -> staging -> append-only raw tables.

Python only parses bytes into rows. Everything that decides *when a row counts as known* happens
in SQL (sql/ingest/*.sql), so the rule is the same on DuckDB and BigQuery.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

from pvpit import config
from pvpit.engine import Engine, sql_text
from pvpit.ingest.landing import FetchRecord, read_sidecar
from pvpit.ingest.parse import batch_id, parse_jepx_spot, parse_openmeteo_run, parse_tohoku_csv, tohoku_members

BATCH_COLUMNS = [
    "batch_id",
    "feed",
    "kind",
    "logical_name",
    "url",
    "payload_sha256",
    "status",
    "issue_time",
    "row_count",
    "fetched_at",
]


def _known_batches(engine: Engine) -> set[str]:
    return set(engine.query("SELECT batch_id FROM raw.batch")["batch_id"])


def _fetched_at(record: FetchRecord) -> datetime:
    return datetime.fromisoformat(record.fetched_at)


def _batch_frame(rows: list[tuple[object, ...]]) -> pd.DataFrame:
    frame = pd.DataFrame(rows, columns=BATCH_COLUMNS)
    frame["issue_time"] = pd.to_datetime(frame["issue_time"], utc=True)
    frame["fetched_at"] = pd.to_datetime(frame["fetched_at"], utc=True)
    frame["row_count"] = frame["row_count"].astype("int64")
    return frame


def load_nwp(engine: Engine, landing: Path | None = None) -> dict[str, int]:
    root = (landing or config.landing_dir()) / "openmeteo" / config.NWP_MODEL
    known = _known_batches(engine)
    batches: list[tuple[object, ...]] = []
    frames: list[pd.DataFrame] = []
    for payload_path in sorted(root.glob("run=*/response.json")):
        record = read_sidecar(payload_path)
        logical_name = payload_path.parent.name
        this_batch = batch_id(logical_name, record.sha256)
        if this_batch in known:
            continue
        issue_time = datetime.strptime(logical_name.removeprefix("run="), "%Y-%m-%dT%H").replace(tzinfo=UTC)
        fetched_at = _fetched_at(record)
        if record.http_status != 200:
            batches.append(
                (
                    this_batch,
                    "nwp_jma_msm",
                    "nwp_run",
                    logical_name,
                    record.url,
                    record.sha256,
                    "provider_missing",
                    issue_time,
                    0,
                    fetched_at,
                )
            )
            continue
        rows = parse_openmeteo_run(payload_path.read_bytes(), issue_time)
        frame = pd.DataFrame(rows, columns=["location_id", "valid_time", "variable", "value"])
        frame.insert(0, "batch_id", this_batch)
        frame.insert(1, "source", config.NWP_SOURCE)
        frame.insert(2, "model", config.NWP_MODEL)
        frame.insert(4, "issue_time", issue_time)
        frame["fetched_at"] = fetched_at
        frames.append(frame)
        batches.append(
            (
                this_batch,
                "nwp_jma_msm",
                "nwp_run",
                logical_name,
                record.url,
                record.sha256,
                "landed",
                issue_time,
                len(frame),
                fetched_at,
            )
        )
    if not batches:
        return {"batches": 0, "rows": 0}
    appended = 0
    if frames:
        staged = pd.concat(frames, ignore_index=True)
        for column in ("issue_time", "valid_time", "fetched_at"):
            staged[column] = pd.to_datetime(staged[column], utc=True)
        staged["value"] = staged["value"].astype("float64")
        engine.replace_rows("staging.nwp_forecast", staged)
        appended = engine.append_select("raw.nwp_forecast", sql_text("sql/ingest/append_nwp_forecast.sql"))
    # The manifest row is written last: a crash before this point leaves the batch "unknown",
    # and the data append above is idempotent, so a re-run converges instead of duplicating.
    engine.replace_rows("staging.batch", _batch_frame(batches))
    engine.append_select("raw.batch", sql_text("sql/ingest/append_batch.sql"))
    return {"batches": len(batches), "rows": appended}


def load_actuals(engine: Engine, landing: Path | None = None) -> dict[str, int]:
    root = (landing or config.landing_dir()) / "tohoku"
    known = _known_batches(engine)
    batches: list[tuple[object, ...]] = []
    frames: list[pd.DataFrame] = []
    reject_rows: list[tuple[str, str, str, str, str, datetime]] = []
    # Oldest fetch first, so "first time we saw this slot" is decided in true fetch order.
    payloads = sorted(
        (p for p in root.glob("*/*/fetched=*/*") if not p.name.endswith(".fetch.json")),
        key=lambda p: p.parent.name,
    )
    for payload_path in payloads:
        record = read_sidecar(payload_path)
        kind = payload_path.parents[2].name
        logical_name = payload_path.parents[1].name
        # One batch per landed copy, not per content: if the operator reverts a file (A, B, A)
        # the third copy is a new version, published when we fetched it.
        this_batch = batch_id(f"{logical_name}@{payload_path.parent.name}", record.sha256)
        if this_batch in known:
            continue
        fetched_at = _fetched_at(record)
        row_count = 0
        for member_name, member_body in tohoku_members(payload_path.read_bytes(), payload_path.name):
            rows, rejects = parse_tohoku_csv(member_body)
            now = datetime.now(UTC)
            reject_rows.extend(
                (this_batch, "raw.area_actual", f"{member_name}|{r.row_key}", r.rule, r.detail, now) for r in rejects
            )
            if not rows:
                continue
            frame = pd.DataFrame(rows)
            frame.insert(0, "batch_id", this_batch)
            frame.insert(1, "area", config.AREA)
            frame["source_kind"] = kind
            frame["source_file"] = member_name
            frame["fetched_at"] = fetched_at
            frames.append(frame)
            row_count += len(frame)
        batches.append(
            (
                this_batch,
                "actual_tohoku",
                kind,
                logical_name,
                record.url,
                record.sha256,
                "landed",
                None,
                row_count,
                fetched_at,
            )
        )
    if not batches:
        return {"batches": 0, "rows": 0, "unparseable": 0}
    appended = 0
    if frames:
        staged = pd.concat(frames, ignore_index=True)
        for column in ("slot_start", "fetched_at"):
            staged[column] = pd.to_datetime(staged[column], utc=True)
        for column in ("demand_mw", "solar_mw", "solar_curtailed_mw", "wind_mw", "wind_curtailed_mw"):
            staged[column] = staged[column].astype("float64")
        engine.replace_rows("staging.area_actual", staged)
        appended = engine.append_select("raw.area_actual", sql_text("sql/ingest/append_area_actual.sql"))
    if reject_rows:
        engine.append_rows(
            "raw.rejects",
            pd.DataFrame(reject_rows, columns=["batch_id", "source_table", "row_key", "rule", "detail", "rejected_at"]),
        )
    engine.replace_rows("staging.batch", _batch_frame(batches))
    engine.append_select("raw.batch", sql_text("sql/ingest/append_batch.sql"))
    return {"batches": len(batches), "rows": appended, "unparseable": len(reject_rows)}


def load_prices(engine: Engine, landing: Path | None = None) -> dict[str, int]:
    root = (landing or config.landing_dir()) / "jepx" / "spot_summary"
    known = set(engine.query("SELECT DISTINCT batch_id FROM raw.market_price")["batch_id"])
    frames: list[pd.DataFrame] = []
    for payload_path in sorted(p for p in root.glob("fy=*/fetched=*/*.csv")):
        record = read_sidecar(payload_path)
        this_batch = batch_id(f"{payload_path.name}@{payload_path.parent.name}", record.sha256)
        if this_batch in known:
            continue
        rows = parse_jepx_spot(payload_path.read_bytes(), config.AREA)
        frame = pd.DataFrame(rows, columns=["slot_start", "area_price_jpy_per_kwh", "system_price_jpy_per_kwh"])
        frame.insert(0, "batch_id", this_batch)
        frame.insert(1, "area", config.AREA)
        frame["url"] = record.url
        frame["fetched_at"] = _fetched_at(record)
        frames.append(frame)
    if not frames:
        return {"batches": 0, "rows": 0}
    staged = pd.concat(frames, ignore_index=True)
    for column in ("slot_start", "fetched_at"):
        staged[column] = pd.to_datetime(staged[column], utc=True)
    for column in ("area_price_jpy_per_kwh", "system_price_jpy_per_kwh"):
        staged[column] = staged[column].astype("float64")
    engine.replace_rows("staging.market_price", staged)
    appended = engine.append_select("raw.market_price", sql_text("sql/ingest/append_market_price.sql"))
    return {"batches": len(frames), "rows": appended}

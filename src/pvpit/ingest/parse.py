"""Pure parsers: provider bytes -> rows. No clock, no network, no database, so they can be
tested against planted payloads."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from pvpit import config

JST_OFFSET = timedelta(hours=9)

# Matched by header name, never by position: the TSO added two columns in 2026 and says the
# CSV layout may change without notice.
ACTUAL_COLUMNS = {
    "エリア需要": "demand_mw",
    "太陽光発電実績": "solar_mw",
    "太陽光出力制御量": "solar_curtailed_mw",
    "風力発電実績": "wind_mw",
    "風力出力制御量": "wind_curtailed_mw",
}


@dataclass(frozen=True)
class Reject:
    row_key: str
    rule: str
    detail: str


def batch_id(logical_name: str, payload_sha256: str) -> str:
    return hashlib.sha256(f"{logical_name}:{payload_sha256}".encode()).hexdigest()[:32]


def parse_openmeteo_run(body: bytes, issue_time: datetime) -> list[tuple[str, datetime, str, float | None]]:
    """Rows of (location_id, valid_time, variable, value) for lead hours >= 1."""
    payload = json.loads(body)
    if not isinstance(payload, list) or len(payload) != len(config.LOCATIONS):
        raise ValueError("expected one result per requested location")
    horizon = config.RUN_HORIZON_HOURS[issue_time.hour]
    rows: list[tuple[str, datetime, str, float | None]] = []
    for location, result in zip(config.LOCATIONS, payload, strict=True):
        hourly = result["hourly"]
        valid_times = [datetime.fromisoformat(t).replace(tzinfo=UTC) for t in hourly["time"]]
        for variable in config.NWP_VARIABLES:
            for valid_time, value in zip(valid_times, hourly[variable], strict=True):
                lead_hours = (valid_time - issue_time).total_seconds() / 3600
                if lead_hours < 1:
                    # Hour 0 is the analysis, and radiation has no preceding hour to average.
                    continue
                # Inside the horizon a null is kept so validation can reject it; beyond the
                # horizon nulls are padding, but a real value there is kept and rejected too.
                if lead_hours <= horizon or value is not None:
                    rows.append((location.location_id, valid_time, variable, None if value is None else float(value)))
    return rows


def _number(text: str) -> float | None:
    text = text.strip()
    return float(text) if text else None


def parse_tohoku_csv(body: bytes) -> tuple[list[dict[str, object]], list[Reject]]:
    """Rows keyed by slot_start (UTC). Slots the TSO has not published yet are skipped."""
    lines = list(csv.reader(io.StringIO(body.decode("cp932"))))
    header_index = next(i for i, line in enumerate(lines) if line[:2] == ["DATE", "TIME"])
    header = lines[header_index]
    missing = [name for name in ACTUAL_COLUMNS if name not in header]
    if missing:
        raise ValueError(f"TSO file lost expected columns: {missing}")
    index = {name: header.index(name) for name in ACTUAL_COLUMNS}
    rows: list[dict[str, object]] = []
    rejects: list[Reject] = []
    for line in lines[header_index + 1 :]:
        if len(line) < 2 or not line[0].strip():
            continue
        raw_key = f"{line[0]} {line[1]}"
        cells = {
            target: (line[i] if i < len(line) else "")
            for target_name, i in index.items()
            for target in [ACTUAL_COLUMNS[target_name]]
        }
        if all(not value.strip() for value in cells.values()):
            continue
        try:
            year, month, day = (int(part) for part in line[0].split("/"))
            hour, minute = (int(part) for part in line[1].split(":"))
            slot_start = datetime(year, month, day, tzinfo=UTC) + timedelta(hours=hour, minutes=minute) - JST_OFFSET
            row: dict[str, object] = {"slot_start": slot_start}
            for target, value in cells.items():
                row[target] = _number(value)
        except ValueError as exc:
            rejects.append(Reject(raw_key, "unparseable_row", str(exc)[:200]))
            continue
        rows.append(row)
    return rows, rejects


def tohoku_members(body: bytes, file_name: str) -> list[tuple[str, bytes]]:
    if not file_name.endswith(".zip"):
        return [(file_name, body)]
    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        return [(name, archive.read(name)) for name in sorted(archive.namelist()) if name.endswith(".csv")]


JEPX_DATE = "受渡日"
JEPX_SLOT = "時刻コード"
JEPX_SYSTEM_PRICE = "システムプライス(円/kWh)"
JEPX_AREA_PRICE = {"tohoku": "エリアプライス東北(円/kWh)"}


def parse_jepx_spot(body: bytes, area: str) -> list[tuple[datetime, float | None, float | None]]:
    """Rows of (slot_start UTC, area price, system price) from a JEPX spot summary CSV.
    Columns are found by header name, so a column added by the exchange does not shift them."""
    lines = body.decode("cp932").splitlines()
    header = [name.strip() for name in lines[0].split(",")]
    try:
        at = {name: header.index(name) for name in (JEPX_DATE, JEPX_SLOT, JEPX_SYSTEM_PRICE, JEPX_AREA_PRICE[area])}
    except ValueError as missing:
        raise ValueError(f"JEPX spot file no longer has the expected columns: {missing}") from missing

    def price(text: str) -> float | None:
        return float(text) if text.strip() else None

    rows: list[tuple[datetime, float | None, float | None]] = []
    for line in lines[1:]:
        cells = line.split(",")
        if len(cells) < len(header) or not cells[at[JEPX_DATE]].strip():
            continue
        midnight_jst = datetime.strptime(cells[at[JEPX_DATE]].strip(), "%Y/%m/%d").replace(tzinfo=UTC) - JST_OFFSET
        # Slot code 1 is 00:00-00:30 Japan time.
        slot_start = midnight_jst + timedelta(minutes=30 * (int(cells[at[JEPX_SLOT]]) - 1))
        rows.append((slot_start, price(cells[at[JEPX_AREA_PRICE[area]]]), price(cells[at[JEPX_SYSTEM_PRICE]])))
    return rows

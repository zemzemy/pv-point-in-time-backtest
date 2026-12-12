"""Landing zone: every response is stored byte-for-byte next to a sidecar that records where it
came from and when. The raw tables are rebuilt from here, so a parser bug never costs a refetch
and never loses the true fetch time."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path


@dataclass(frozen=True)
class FetchRecord:
    url: str
    fetched_at: str
    http_status: int
    sha256: str
    bytes: int
    note: str = ""


def sidecar_path(payload_path: Path) -> Path:
    return payload_path.with_name(payload_path.name + ".fetch.json")


def write_landing(payload_path: Path, body: bytes, url: str, http_status: int, note: str = "") -> FetchRecord:
    payload_path.parent.mkdir(parents=True, exist_ok=True)
    record = FetchRecord(
        url=url,
        fetched_at=datetime.now(UTC).isoformat(timespec="seconds"),
        http_status=http_status,
        sha256=hashlib.sha256(body).hexdigest(),
        bytes=len(body),
        note=note,
    )
    payload_path.write_bytes(body)
    sidecar_path(payload_path).write_text(json.dumps(asdict(record), indent=2), encoding="utf-8")
    return record


def read_sidecar(payload_path: Path) -> FetchRecord:
    return FetchRecord(**json.loads(sidecar_path(payload_path).read_text(encoding="utf-8")))


def is_landed(payload_path: Path) -> bool:
    return payload_path.exists() and sidecar_path(payload_path).exists()

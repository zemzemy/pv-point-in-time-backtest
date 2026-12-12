"""Fetch Tohoku area supply-demand actuals (30-minute, preliminary values).

The TSO states that past values may be revised without notice and that superseded values are not
kept. So every fetch whose bytes differ from the last landed copy is kept as a new version under
its own fetch timestamp: the landing zone is the only place a revision history can exist.
"""

from __future__ import annotations

import argparse
import hashlib
from collections.abc import Iterable
from datetime import UTC, date, datetime
from pathlib import Path

from pvpit import config
from pvpit.ingest.http import client as http_client
from pvpit.ingest.landing import read_sidecar, write_landing

BASE = "https://setsuden.nw.tohoku-epco.co.jp"


def monthly_url(year: int, month: int) -> str:
    return f"{BASE}/common/demand/eria_jukyu_{year}{month:02d}_{config.TOHOKU_AREA_CODE}.csv"


def daily_zip_url(year: int, month: int) -> str:
    return f"{BASE}/get_realtime_jukyu.php?year={year}&month={month}"


def realtime_url(day: date) -> str:
    return f"{BASE}/common/demand/realtime_jukyu/realtime_jukyu_{day:%Y%m%d}_{config.TOHOKU_AREA_CODE}.csv"


def months(first: str, last: date) -> list[tuple[int, int]]:
    year, month = (int(part) for part in first.split("-"))
    out: list[tuple[int, int]] = []
    while (year, month) <= (last.year, last.month):
        out.append((year, month))
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return out


def version_dir(kind: str, logical_name: str) -> Path:
    return config.landing_dir() / "tohoku" / kind / logical_name


def latest_sha(kind: str, logical_name: str) -> str | None:
    versions = sorted(version_dir(kind, logical_name).glob("fetched=*/*.fetch.json"))
    if not versions:
        return None
    payload = versions[-1].with_name(versions[-1].name.removesuffix(".fetch.json"))
    return read_sidecar(payload).sha256


def land_if_changed(kind: str, logical_name: str, file_name: str, url: str, body: bytes, status: int) -> bool:
    if hashlib.sha256(body).hexdigest() == latest_sha(kind, logical_name):
        return False
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    write_landing(version_dir(kind, logical_name) / f"fetched={stamp}" / file_name, body, url, status)
    return True


Job = tuple[str, str, str, str]  # kind, logical name, file name, url


def realtime_job(day: date) -> Job:
    name = f"realtime_jukyu_{day:%Y%m%d}"
    return ("realtime", name, f"{name}.csv", realtime_url(day))


def _fetch(jobs: Iterable[Job]) -> dict[str, int]:
    counts = {"new_versions": 0, "unchanged": 0, "not_published": 0}
    with http_client() as client:
        for kind, logical_name, file_name, url in jobs:
            response = client.get(url)
            if response.status_code == 404:
                counts["not_published"] += 1
                continue
            response.raise_for_status()
            changed = land_if_changed(kind, logical_name, file_name, url, response.content, response.status_code)
            counts["new_versions" if changed else "unchanged"] += 1
    return counts


def fetch_realtime(days: Iterable[date]) -> dict[str, int]:
    """Only the same-day files: the part of the source that changes within the hour. Polling
    these often is what makes known_at an observation; the full fetch stays once a day."""
    return _fetch(realtime_job(day) for day in days)


def fetch_all(today_jst: date) -> dict[str, int]:
    jobs: list[Job] = []
    for year, month in months(config.ACTUALS_FIRST_MONTH, today_jst):
        name = f"eria_jukyu_{year}{month:02d}"
        jobs.append(("monthly", name, f"{name}.csv", monthly_url(year, month)))
    # The single monthly CSV appears around the 25th of the following month; until then the
    # current and previous month only exist as zips of daily files.
    prev_year, prev_month = (today_jst.year - 1, 12) if today_jst.month == 1 else (today_jst.year, today_jst.month - 1)
    for year, month in ((prev_year, prev_month), (today_jst.year, today_jst.month)):
        name = f"realtime_jukyu_{year}{month:02d}"
        jobs.append(("daily_zip", name, f"{name}.zip", daily_zip_url(year, month)))
    jobs.append(realtime_job(today_jst))
    return _fetch(jobs)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--today-jst", default=None, help="override for tests; defaults to now in JST")
    args = parser.parse_args()
    from zoneinfo import ZoneInfo

    today = date.fromisoformat(args.today_jst) if args.today_jst else datetime.now(ZoneInfo("Asia/Tokyo")).date()
    print(fetch_all(today))


if __name__ == "__main__":
    main()

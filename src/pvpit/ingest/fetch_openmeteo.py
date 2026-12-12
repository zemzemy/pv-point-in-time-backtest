"""Fetch as-issued JMA MSM runs from the Open-Meteo Single Runs API.

One request = one model run (explicit `run=` initialisation time) for all grid points, so
`issue_time` is a fact from the provider rather than something inferred from a lead-time offset.
"""

from __future__ import annotations

import argparse
import time
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx

from pvpit import config
from pvpit.ingest.http import client as http_client
from pvpit.ingest.landing import is_landed, write_landing

BASE_URL = "https://single-runs-api.open-meteo.com/v1/forecast"
# Free tier: 600/min, 5,000/h, 10,000/day, counted per location. With 7 locations per request,
# one request every 5.2 s is 4,850 weighted calls per hour.
SECONDS_PER_REQUEST = 5.2


def run_path(issue_time: datetime) -> Path:
    stamp = issue_time.strftime("%Y-%m-%dT%H")
    return config.landing_dir() / "openmeteo" / config.NWP_MODEL / f"run={stamp}" / "response.json"


def run_url(issue_time: datetime) -> str:
    lat = ",".join(f"{loc.latitude}" for loc in config.LOCATIONS)
    lon = ",".join(f"{loc.longitude}" for loc in config.LOCATIONS)
    return (
        f"{BASE_URL}?latitude={lat}&longitude={lon}"
        f"&hourly={','.join(config.NWP_VARIABLES)}"
        f"&models={config.NWP_MODEL}&run={issue_time.strftime('%Y-%m-%dT%H:%M')}&timezone=UTC"
    )


def issue_times(first: date, last: date) -> Iterator[datetime]:
    day = first
    while day <= last:
        for hour in config.ARCHIVED_RUN_HOURS:
            yield datetime(day.year, day.month, day.day, hour, tzinfo=UTC)
        day += timedelta(days=1)


# A run the provider still does not have two days after issue is recorded as a hole. Before
# that, "not available" just means "not yet", and recording it would hide the run for good.
MISSING_IS_FINAL_AFTER = timedelta(hours=48)


def fetch_runs(first: date, last: date) -> tuple[int, int, int]:
    """Returns (fetched, already_landed, provider_missing)."""
    fetched = skipped = missing = 0
    with http_client() as client:
        for issue_time in issue_times(first, last):
            path = run_path(issue_time)
            if is_landed(path):
                skipped += 1
                continue
            age = datetime.now(UTC) - issue_time
            if age < config.NWP_MEASURED_LATENCY:
                continue
            url = run_url(issue_time)
            started = time.monotonic()
            for attempt in range(4):
                try:
                    response = client.get(url)
                except httpx.HTTPError as exc:
                    print(f"{issue_time:%Y-%m-%dT%H} network error {exc!r}, retry {attempt}", flush=True)
                    time.sleep(30 * (attempt + 1))
                    continue
                if response.status_code == 429:
                    print(f"{issue_time:%Y-%m-%dT%H} rate limited, sleeping 10 min", flush=True)
                    time.sleep(600)
                    continue
                break
            else:
                raise RuntimeError(f"giving up on run {issue_time.isoformat()}")
            # A 400 with "run is not available" is an upstream fact, not a failure: land it so
            # the completeness check reports the hole instead of the fetcher hiding it.
            # Anything else (5xx, a proxy error) says nothing about the run, and a run that is
            # still young may simply not be published yet: ask again next time.
            absent = response.status_code in (400, 404)
            if response.status_code != 200 and (not absent or age < MISSING_IS_FINAL_AFTER):
                print(f"{issue_time:%Y-%m-%dT%H} HTTP {response.status_code}, will ask again next run", flush=True)
                continue
            note = "" if response.status_code == 200 else "provider_missing_run"
            write_landing(path, response.content, url, response.status_code, note)
            if response.status_code == 200:
                fetched += 1
            else:
                missing += 1
                print(f"{issue_time:%Y-%m-%dT%H} HTTP {response.status_code}: {response.text[:120]}", flush=True)
            if (fetched + missing) % 25 == 0:
                print(f"progress fetched={fetched} missing={missing} at {issue_time:%Y-%m-%dT%H}", flush=True)
            time.sleep(max(0.0, SECONDS_PER_REQUEST - (time.monotonic() - started)))
    return fetched, skipped, missing


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--first", default=config.FIRST_ARCHIVED_RUN_DATE)
    parser.add_argument("--last", default=(datetime.now(UTC).date() - timedelta(days=1)).isoformat())
    args = parser.parse_args()
    fetched, skipped, missing = fetch_runs(date.fromisoformat(args.first), date.fromisoformat(args.last))
    print(f"done fetched={fetched} already_landed={skipped} provider_missing={missing}")


if __name__ == "__main__":
    main()

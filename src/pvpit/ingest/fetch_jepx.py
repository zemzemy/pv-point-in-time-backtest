"""Download JEPX day-ahead (spot) results, one CSV per fiscal year.

Used only to weight forecast errors by price in evaluation. The file is re-landed when its
bytes change, which is every day while the fiscal year is running.

    python -m pvpit.ingest.fetch_jepx
"""

from __future__ import annotations

import hashlib
from datetime import UTC, date, datetime
from pathlib import Path

from pvpit import config
from pvpit.ingest.http import client
from pvpit.ingest.landing import read_sidecar, write_landing

DOWNLOAD_URL = "https://www.jepx.jp/_download.php"
# The download endpoint refuses requests that do not come from the market-data page.
REFERER = "https://www.jepx.jp/electricpower/market-data/spot/"


def fiscal_year(day: date) -> int:
    """Japanese fiscal years start on 1 April."""
    return day.year if day.month >= 4 else day.year - 1


def version_dir(year: int) -> Path:
    return config.landing_dir() / "jepx" / "spot_summary" / f"fy={year}"


def latest_sha(year: int) -> str | None:
    versions = sorted(version_dir(year).glob("fetched=*/*.fetch.json"))
    if not versions:
        return None
    return read_sidecar(versions[-1].with_name(versions[-1].name.removesuffix(".fetch.json"))).sha256


def fetch_all(today: date) -> dict[str, int]:
    first = fiscal_year(date.fromisoformat(config.FIRST_ARCHIVED_RUN_DATE))
    landed = unchanged = 0
    with client() as http:
        for year in range(first, fiscal_year(today) + 1):
            file_name = f"spot_summary_{year}.csv"
            response = http.post(
                DOWNLOAD_URL, data={"dir": "spot_summary", "file": file_name}, headers={"Referer": REFERER}
            )
            response.raise_for_status()
            if hashlib.sha256(response.content).hexdigest() == latest_sha(year):
                unchanged += 1
                continue
            stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
            url = f"{DOWNLOAD_URL}?dir=spot_summary&file={file_name}"
            write_landing(version_dir(year) / f"fetched={stamp}" / file_name, response.content, url, 200)
            landed += 1
    return {"landed": landed, "unchanged": unchanged}


def main() -> None:
    print(fetch_all(datetime.now(UTC).date()))


if __name__ == "__main__":
    main()

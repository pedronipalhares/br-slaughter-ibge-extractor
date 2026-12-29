"""USDA AMS 3658 actual daily U.S. cattle slaughter extractor."""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import aiohttp
import pandas as pd
from dotenv import load_dotenv

from import_utils import ensure_datasets_dir, save_dataset

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from offline_io import record_series, track_run  # noqa: E402


REPORT_NUMBER = "3658"
SERIES_ID = "US_CATTLE_SLAUGHTER_DAILY_ACTUAL"
OUTPUT_FILENAME = f"{SERIES_ID}.csv"
BASE_URL = "https://marsapi.ams.usda.gov/services/v1.2/reports"
START_DATE = "11/01/2022"
REPORT_SECTION = "Report FIS Species"
OUTPUT_COLUMNS = ["DATE", SERIES_ID]
REQUIRED_FIELDS = {
    "commodity",
    "class",
    "description",
    "unit",
    "slaughter_date",
    "volume",
    "published_date",
}
MAX_STALENESS_DAYS = 21
MIN_OBSERVATIONS = 2

logger = logging.getLogger(__name__)


def _api_key() -> str:
    """Load the MARS credential only when a fetch is about to occur."""
    load_dotenv(__import__('pathlib').Path(__file__).resolve().parents[1] / '.env')
    key = os.getenv("AMS_API_KEY")
    if not key:
        raise RuntimeError("AMS_API_KEY environment variable must be set")
    return key


async def fetch_report_async(
    session: aiohttp.ClientSession,
    end_date: str | None = None,
) -> list[dict[str, Any]]:
    """Fetch the complete available archive of AMS report 3658 sections."""
    end_date = end_date or datetime.now().strftime("%m/%d/%Y")
    params = {
        "q": f"report_begin_date={START_DATE}:{end_date}",
        "allSections": "true",
    }
    auth = aiohttp.BasicAuth(_api_key(), "")
    url = f"{BASE_URL}/{REPORT_NUMBER}"

    logger.info("Fetching AMS %s from %s to %s", REPORT_NUMBER, START_DATE, end_date)
    async with session.get(url, params=params, auth=auth) as response:
        if response.status != 200:
            body = (await response.text())[:500]
            raise RuntimeError(f"AMS {REPORT_NUMBER} returned HTTP {response.status}: {body}")
        payload = await response.json(content_type=None)

    if not isinstance(payload, list):
        raise RuntimeError(f"AMS {REPORT_NUMBER} returned an unexpected payload")
    return payload


def process_report_data(report_data: list[dict[str, Any]]) -> pd.DataFrame:
    """Select actual cattle-head observations and project them to the CSV shape."""
    records = [
        record
        for section in report_data
        if section.get("reportSection") == REPORT_SECTION
        for record in section.get("results", [])
        if isinstance(record, dict)
    ]
    if not records:
        raise RuntimeError(f"AMS {REPORT_NUMBER} returned no {REPORT_SECTION!r} records")

    source = pd.DataFrame(records)
    missing = sorted(REQUIRED_FIELDS - set(source.columns))
    if missing:
        raise RuntimeError(
            f"AMS {REPORT_NUMBER} response is missing expected fields {missing}"
        )

    mask = (
        source["commodity"].eq("Slaughter Cattle")
        & source["class"].eq("All")
        & source["description"].eq("Head Slaughtered")
        & source["unit"].eq("Head")
    )
    selected = source.loc[mask, ["slaughter_date", "volume", "published_date"]].copy()
    if selected.empty:
        raise RuntimeError(f"AMS {REPORT_NUMBER} returned no matching cattle slaughter rows")

    selected["slaughter_date"] = pd.to_datetime(
        selected["slaughter_date"], format="%m/%d/%y", errors="coerce"
    )
    selected["published_date"] = pd.to_datetime(
        selected["published_date"], errors="coerce"
    )
    selected["volume"] = pd.to_numeric(
        selected["volume"].astype("string").str.replace(",", "", regex=False),
        errors="coerce",
    )
    invalid_dates = selected[["slaughter_date", "published_date"]].isna().any(axis=1)
    if invalid_dates.any():
        raise RuntimeError(
            f"AMS {REPORT_NUMBER} has {invalid_dates.sum()} rows with invalid date values"
        )

    missing_volume = selected["volume"].isna()
    if missing_volume.any():
        logger.warning(
            "Dropping %s AMS %s rows with missing or nonnumeric volume values",
            missing_volume.sum(),
            REPORT_NUMBER,
        )
        selected = selected.loc[~missing_volume].copy()
    if selected.empty:
        raise RuntimeError(f"AMS {REPORT_NUMBER} produced no valid observations")

    # Revisions are republished for the same slaughter date; keep the latest.
    selected = selected.sort_values(["slaughter_date", "published_date"], kind="stable")
    selected = selected.drop_duplicates(subset="slaughter_date", keep="last")
    result = selected.rename(
        columns={"slaughter_date": "DATE", "volume": SERIES_ID}
    )[OUTPUT_COLUMNS]
    result["DATE"] = result["DATE"].dt.strftime("%Y-%m-%d")
    result = result.sort_values("DATE", kind="stable").reset_index(drop=True)

    if result["DATE"].duplicated().any():
        raise RuntimeError(f"AMS {REPORT_NUMBER} produced duplicate slaughter dates")
    return result


def assert_dataset_is_sane(
    df: pd.DataFrame, as_of: datetime | pd.Timestamp | None = None
) -> None:
    """Reject empty, malformed, or stale archive responses before writing."""
    if list(df.columns) != OUTPUT_COLUMNS:
        raise RuntimeError(f"AMS {REPORT_NUMBER} output schema must be {OUTPUT_COLUMNS}")
    if df.empty:
        raise RuntimeError(f"AMS {REPORT_NUMBER} produced no observations")
    if len(df) < MIN_OBSERVATIONS:
        raise RuntimeError(
            f"AMS {REPORT_NUMBER} produced only {len(df)} observation; "
            f"expected at least {MIN_OBSERVATIONS}"
        )

    dates = pd.to_datetime(df["DATE"], errors="coerce")
    values = pd.to_numeric(df[SERIES_ID], errors="coerce")
    if dates.isna().any() or values.isna().any():
        raise RuntimeError(f"AMS {REPORT_NUMBER} output has invalid date or numeric values")
    if dates.duplicated().any():
        raise RuntimeError(f"AMS {REPORT_NUMBER} output has duplicate slaughter dates")

    today = pd.Timestamp(as_of or datetime.now()).normalize()
    newest = dates.max().normalize()
    age_days = (today - newest).days
    if age_days > MAX_STALENESS_DAYS:
        raise RuntimeError(
            f"Newest AMS {REPORT_NUMBER} slaughter date is {newest.date()} "
            f"({age_days} days old; limit {MAX_STALENESS_DAYS})"
        )


async def _extract() -> pd.DataFrame:
    timeout = aiohttp.ClientTimeout(total=180)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        report_data = await fetch_report_async(session)
    return process_report_data(report_data)


def run() -> pd.DataFrame:
    """Fetch, validate, save, and record the actual daily cattle slaughter series."""
    with track_run("us_cattle_slaughter_daily_actual") as stats:
        df = asyncio.run(_extract())
        assert_dataset_is_sane(df)

        output_path = ensure_datasets_dir() / OUTPUT_FILENAME
        save_dataset(df, output_path, index=False)

        long = pd.DataFrame(
            {
                "date": pd.to_datetime(df["DATE"]).dt.date,
                "value": df[SERIES_ID],
                "dims": [{} for _ in range(len(df))],
            }
        )
        result = record_series(long, series_id=SERIES_ID, run_id=stats["run_id"])
        stats["rows_written"] += result.rows_written
        stats["rows_added"] += result.rows_added
        stats["rows_revised"] += result.rows_revised

        logger.info(
            "Saved %s rows (%s to %s)", len(df), df["DATE"].min(), df["DATE"].max()
        )
        return df


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    run()

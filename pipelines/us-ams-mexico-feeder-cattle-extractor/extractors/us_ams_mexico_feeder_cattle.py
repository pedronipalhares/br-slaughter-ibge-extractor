"""USDA AMS 3486 Mexico-to-US feeder cattle import summary extractor."""

from __future__ import annotations

import asyncio
import json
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


REPORT_NUMBER = "3486"
SERIES_ID = f"US_AMS_REPORT_{REPORT_NUMBER}"
OUTPUT_FILENAME = f"{SERIES_ID}.csv"
BASE_URL = "https://marsapi.ams.usda.gov/services/v1.2/reports"
START_DATE = "01/01/2020"

DATE_COLUMNS = (
    "report_date",
    "report_begin_date",
    "report_end_date",
)
DIMENSION_COLUMNS = (
    "grp",
    "category",
    "commodity",
    "country_of_origin",
    "region",
    "crossing_state",
    "crossing_point",
    "class",
    "freight",
    "price_unit",
    "weight_collect",
    "frame",
    "muscle_Grade",
    "weight_break_low",
    "weight_break_high",
)
METRIC_COLUMNS = (
    "receipts_current_est",
    "receipts_current_wtd_est",
    "low_price",
    "high_price",
)

logger = logging.getLogger(__name__)


def _api_key() -> str:
    load_dotenv(__import__('pathlib').Path(__file__).resolve().parents[1] / '.env')
    key = os.getenv("AMS_API_KEY")
    if not key:
        raise RuntimeError("AMS_API_KEY environment variable must be set")
    return key


async def fetch_report_async(
    session: aiohttp.ClientSession,
    report_number: str = REPORT_NUMBER,
    start_date: str = START_DATE,
    end_date: str | None = None,
) -> list[dict[str, Any]]:
    """Fetch all sections of an AMS report over a report-begin-date range."""
    end_date = end_date or datetime.now().strftime("%m/%d/%Y")
    url = f"{BASE_URL}/{report_number}"
    params = {
        "q": f"report_begin_date={start_date}:{end_date}",
        "allSections": "true",
    }
    auth = aiohttp.BasicAuth(_api_key(), "")

    logger.info("Fetching AMS %s from %s to %s", report_number, start_date, end_date)
    async with session.get(url, params=params, auth=auth) as response:
        if response.status != 200:
            body = (await response.text())[:500]
            raise RuntimeError(f"AMS {report_number} returned HTTP {response.status}: {body}")
        payload = await response.json(content_type=None)

    if not isinstance(payload, list):
        raise RuntimeError(f"AMS {report_number} returned an unexpected payload")
    return payload


def process_report_data(report_data: list[dict[str, Any]]) -> pd.DataFrame:
    """Flatten report sections, retain data rows, and remove duplicated sections."""
    records = [
        result
        for section in report_data
        for result in section.get("results", [])
        if isinstance(result, dict)
    ]
    if not records:
        return pd.DataFrame()

    df = pd.DataFrame(records)

    # Narrative rows have no commodity. The remaining rows contain either
    # crossing receipts or price ranges, which are the machine-readable data.
    if "commodity" in df.columns:
        commodity = df["commodity"].astype("string").str.strip()
        df = df[commodity.notna() & commodity.ne("")].copy()

    # AMS 3486 currently returns its price table twice in allSections mode.
    df = df.drop_duplicates().reset_index(drop=True)

    for column in DATE_COLUMNS:
        if column in df.columns:
            df[column] = pd.to_datetime(df[column], errors="coerce").dt.strftime("%Y-%m-%d")
    if "published_date" in df.columns:
        df["published_date"] = pd.to_datetime(
            df["published_date"], errors="coerce"
        ).dt.strftime("%Y-%m-%d %H:%M:%S")

    if "report_date" in df.columns:
        df = df.sort_values("report_date", kind="stable").reset_index(drop=True)
    return df


def ams_3486_to_long(df: pd.DataFrame) -> pd.DataFrame:
    """Project AMS 3486 receipts and price ranges to Offline's long shape."""
    if df.empty or "report_date" not in df.columns:
        return pd.DataFrame(columns=["date", "value", "dims"])

    base = df.copy()
    base["date"] = pd.to_datetime(base["report_date"], errors="coerce").dt.date
    base = base.dropna(subset=["date"])
    dim_cols = [column for column in DIMENSION_COLUMNS if column in base.columns]

    def make_dims(row: pd.Series, metric: str) -> dict[str, Any]:
        dims: dict[str, Any] = {"metric": metric}
        for column in dim_cols:
            value = row[column]
            if pd.notna(value) and str(value).strip():
                dims[column] = value.item() if hasattr(value, "item") else value
        return dims

    frames: list[pd.DataFrame] = []
    for metric in METRIC_COLUMNS:
        if metric not in base.columns:
            continue
        chunk = base[["date", *dim_cols, metric]].copy()
        chunk["value"] = pd.to_numeric(chunk[metric], errors="coerce")
        chunk = chunk.dropna(subset=["value"])
        if chunk.empty:
            continue
        chunk["dims"] = chunk.apply(lambda row: make_dims(row, metric), axis=1)
        frames.append(chunk[["date", "value", "dims"]])

    if not frames:
        return pd.DataFrame(columns=["date", "value", "dims"])
    result = pd.concat(frames, ignore_index=True)
    result["_dims_key"] = result["dims"].map(
        lambda dims: json.dumps(dims, sort_keys=True, default=str)
    )
    return result.drop_duplicates(
        subset=["date", "value", "_dims_key"], keep="last"
    ).drop(columns="_dims_key")


async def _extract() -> pd.DataFrame:
    timeout = aiohttp.ClientTimeout(total=180)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        report_data = await fetch_report_async(session)
    return process_report_data(report_data)


def run() -> pd.DataFrame:
    """Fetch, save, and record AMS report 3486."""
    with track_run("us_ams_mexico_feeder_cattle") as stats:
        df = asyncio.run(_extract())
        if df.empty:
            raise RuntimeError("AMS 3486 returned no data rows")

        output_path = ensure_datasets_dir() / OUTPUT_FILENAME
        save_dataset(df, output_path, index=False)

        long = ams_3486_to_long(df)
        if long.empty:
            raise RuntimeError("AMS 3486 produced no numeric observations")
        result = record_series(long, series_id=SERIES_ID, run_id=stats["run_id"])
        stats["rows_written"] += result.rows_written
        stats["rows_added"] += result.rows_added
        stats["rows_revised"] += result.rows_revised

        logger.info(
            "Saved %s rows (%s to %s); prepared %s numeric observations",
            len(df),
            df["report_date"].min(),
            df["report_date"].max(),
            len(long),
        )
        return df


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    run()

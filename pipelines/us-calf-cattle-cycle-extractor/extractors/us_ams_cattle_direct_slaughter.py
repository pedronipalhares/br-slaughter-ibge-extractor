"""
USDA AMS Direct Cattle Slaughter Report Data Extractor

This module fetches and processes USDA Agricultural Marketing Service (AMS) 
direct cattle slaughter report data (Report 2477 - 5 Area Weekly Weighted Average Direct Slaughter Cattle).
"""

import os
import sys
import asyncio
import aiohttp
import pandas as pd
from datetime import datetime, timedelta
from typing import List, Dict, Optional
import logging
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from dotenv import load_dotenv
from import_utils import get_datasets_dir
import time
load_dotenv(__import__('pathlib').Path(__file__).resolve().parents[1] / '.env')
DATASETS_DIR = str(get_datasets_dir())

# Offline compatibility (tolerant import).
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from offline_io import track_run, record_series  # noqa: E402
OFFLINE_ENABLED = True

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)
# Suppress aiohttp cookie warnings (harmless warnings about malformed cookie keys from server)
logging.getLogger('aiohttp.client').setLevel(logging.ERROR)

# API Configuration - Use MPR v1.1 API (per-date queries)
API_KEY = os.getenv('AMS_API_KEY')
if not API_KEY:
    raise ValueError("AMS_API_KEY environment variable must be set in .env file")
BASE_URL = 'https://mpr.datamart.ams.usda.gov/services/v1.1/reports'

# Output directory configuration
os.makedirs(DATASETS_DIR, exist_ok=True)


async def _fetch_single_date(
    session: aiohttp.ClientSession,
    report_number: str,
    date_str: str,
    semaphore: asyncio.Semaphore,
    auth: aiohttp.BasicAuth,
    max_retries: int = 3
) -> List[Dict]:
    """Fetch sections for a single report_date with basic retry and concurrency control."""
    url = f"{BASE_URL}/{report_number}?q=report_date={date_str}&allSections=true"
    attempt = 0
    async with semaphore:
        while attempt < max_retries:
            try:
                async with session.get(url, auth=auth) as response:
                    if response.status == 200:
                        data = await response.json(content_type=None)
                        # Only accept list responses (list of sections)
                        if isinstance(data, list) and len(data) > 0:
                            logger.debug(f"✓ {date_str}: {len(data)} sections")
                            return data
                        return []
                    else:
                        logger.debug(f"✗ {date_str}: HTTP {response.status}")
            except Exception as e:
                logger.debug(f"✗ {date_str}: Exception {e}")
            attempt += 1
            await asyncio.sleep(0.5 * attempt)
    return []


async def fetch_report_async(session: aiohttp.ClientSession, 
                           report_number: str = '2477', 
                           start_date: Optional[str] = None, 
                           end_date: Optional[str] = None) -> List[Dict]:
    """
    Fetch direct cattle slaughter report from USDA MPR API across a date range.
    We query each calendar day within the range and collect available weekly reports.
    """
    all_data: List[Dict] = []
    try:
        # Set default date range if not provided
        if not start_date or not end_date:
            end_date = datetime.now().strftime('%m/%d/%Y')
            start_date = (datetime.now() - timedelta(days=365)).strftime('%m/%d/%Y')

        # Build list of weekly dates (Mondays)
        start_dt = datetime.strptime(start_date, '%m/%d/%Y')
        end_dt = datetime.strptime(end_date, '%m/%d/%Y')

        # Align to Monday (0=Monday)
        days_to_monday = (0 - start_dt.weekday()) % 7
        first_monday = start_dt + timedelta(days=days_to_monday)

        weekly_dates: List[datetime] = []
        current_dt = first_monday
        while current_dt <= end_dt:
            weekly_dates.append(current_dt)
            current_dt += timedelta(days=7)

        logger.info(f"Fetching cattle slaughter weekly reports for {len(weekly_dates)} weeks: {first_monday.strftime('%m/%d/%Y')} to {end_date}")

        # Parallel Monday-only fetch with bounded concurrency
        auth = aiohttp.BasicAuth(API_KEY, '')
        concurrency = min(6, max(1, len(weekly_dates)))
        semaphore = asyncio.Semaphore(concurrency)
        tasks = [
            asyncio.create_task(
                _fetch_single_date(
                    session,
                    report_number,
                    monday.strftime('%m/%d/%Y'),
                    semaphore,
                    auth,
                )
            )
            for monday in weekly_dates
        ]
        for task in asyncio.as_completed(tasks):
            sections = await task
            if sections:
                all_data.extend(sections)

        logger.info(f"Total sections collected: {len(all_data)}")

    except Exception as e:
        logger.error(f"Exception while fetching reports: {e}")

    return all_data

def process_report_data(report_data: List[Dict]) -> List[Dict]:
    """
    Process the report data into a list of records
    """
    all_results: List[Dict] = []
    try:
        # Process each section in the report
        for section in report_data:
            if 'results' in section:
                all_results.extend(section['results'])
    except Exception as e:
        logger.error(f"Error processing report data: {e}")

    return all_results

def save_to_csv(data: List[Dict], report_number: str, stats: Optional[Dict] = None) -> None:
    """
    Save the cattle slaughter data to CSV with proper encoding handling
    """
    if not data:
        logger.warning("No data to save")
        return
    
    try:
        df = pd.DataFrame(data)
        
        # Keep only relevant columns for cattle slaughter data
        columns_to_keep = [
            'report_date', 
            'class_description', 
            'selling_basis_description', 
            'grade_description',
            'head_count', 
            'weight_range_low', 
            'weight_range_high', 
            'weight_range_avg',
            'price_range_low', 
            'price_range_high', 
            'weighted_avg_price',
            'previous_week_head_count',
            'week_before_prev_head_count', 
            'previous_year_head_count'
        ]
        
        # Only keep columns that exist in the dataframe
        existing_columns = [col for col in columns_to_keep if col in df.columns]
        df = df[existing_columns]
        
        # Filter out rows where class_description is empty, null, or whitespace
        original_rows = len(df)
        if 'class_description' in df.columns:
            df = df[df['class_description'].notna() & (df['class_description'].str.strip() != '')]
        filtered_rows = len(df)
        rows_removed = original_rows - filtered_rows
        
        logger.info(f"\nFiltering Summary:")
        logger.info(f"Original rows: {original_rows}")
        logger.info(f"Rows after filtering: {filtered_rows}")
        logger.info(f"Rows removed (empty class descriptions): {rows_removed}")
        
        # Sort by report_date and prepare proper date range logging
        date_min = None
        date_max = None
        if 'report_date' in df.columns:
            df['report_date'] = pd.to_datetime(df['report_date'])
            df = df.sort_values('report_date')
            date_min = df['report_date'].min()
            date_max = df['report_date'].max()
            df['report_date'] = df['report_date'].dt.strftime('%m/%d/%Y')
        
        # Save with proper encoding
        output_file = os.path.join(DATASETS_DIR, f'US_AMS_CATTLE_DIRECT_SLAUGHTER_{report_number}.csv')
        df.to_csv(output_file, index=False, encoding='utf-8-sig')
        
        logger.info(f"\nReport Summary:")
        logger.info(f"Total records: {len(df)}")
        if 'report_date' in df.columns:
            if date_min is not None and date_max is not None:
                logger.info(f"Date range: {date_min.strftime('%m/%d/%Y')} to {date_max.strftime('%m/%d/%Y')}")
            logger.info(f"Number of unique dates: {df['report_date'].nunique()}")
        
        # Show cattle class breakdown
        if 'class_description' in df.columns:
            logger.info("\nCattle classes in the report:")
            logger.info(df['class_description'].value_counts().to_string())
        
        # Show selling basis breakdown
        if 'selling_basis_description' in df.columns:
            logger.info("\nSelling basis breakdown:")
            logger.info(df['selling_basis_description'].value_counts().to_string())
            
        # Add summary by year
        if 'report_date' in df.columns:
            logger.info("\nRecords by year:")
            df['year'] = pd.to_datetime(df['report_date']).dt.year
            logger.info(df.groupby('year').size().to_string())
        
        logger.info(f"\nData saved to {output_file}")

        # Offline compatibility: emit head_count + weighted_avg_price as long rows,
        # with dims capturing class/basis/grade. Each (date, dims) keeps its own row.
        if stats is not None and not df.empty and 'report_date' in df.columns:
            try:
                long_df = df.copy()
                long_df["date"] = pd.to_datetime(long_df["report_date"]).dt.date
                def _dims_base(r):
                    return {
                        "class": str(r.get("class_description") or ""),
                        "basis": str(r.get("selling_basis_description") or ""),
                        "grade": str(r.get("grade_description") or ""),
                    }
                parts = []
                for metric in ["head_count", "weighted_avg_price",
                               "weight_range_avg", "price_range_low", "price_range_high"]:
                    if metric not in long_df.columns:
                        continue
                    chunk = long_df[["date", metric, "class_description",
                                     "selling_basis_description", "grade_description"]].copy()
                    chunk["value"] = pd.to_numeric(chunk[metric], errors="coerce")
                    chunk["dims"] = chunk.apply(
                        lambda r: {**_dims_base(r), "metric": metric}, axis=1
                    )
                    parts.append(chunk[["date", "value", "dims"]])
                if parts:
                    long = pd.concat(parts, ignore_index=True).dropna(subset=["value"])
                    if not long.empty:
                        series_id = f"US_AMS_CATTLE_DIRECT_SLAUGHTER_{report_number}"
                        result = record_series(long, series_id=series_id, run_id=stats["run_id"])
                        stats["rows_written"] += result.rows_written
                        stats["rows_added"] += result.rows_added
                        stats["rows_revised"] += result.rows_revised
            except Exception as exc:
                logger.warning(f"Offline compatibility hook failed: {exc}")

    except Exception as e:
        logger.error(f"Error saving data to CSV: {e}")

async def _main_async(stats=None):
    report_number = '2477'
    start_date = '01/01/2018'
    end_date = datetime.now().strftime('%m/%d/%Y')

    async with aiohttp.ClientSession() as session:
        try:
            report_data = await fetch_report_async(
                session,
                report_number=report_number,
                start_date=start_date,
                end_date=end_date,
            )

            if report_data:
                with ThreadPoolExecutor() as executor:
                    all_results = await asyncio.get_event_loop().run_in_executor(
                        executor, process_report_data, report_data
                    )

                    if all_results:
                        await asyncio.get_event_loop().run_in_executor(
                            executor, partial(save_to_csv, all_results, report_number, stats)
                        )

        except Exception as e:
            logger.error(f"Error in main execution: {e}")


def run():
    with track_run("us_ams_cattle_direct_slaughter") as stats:
        asyncio.run(_main_async(stats))


async def main():
    # Backwards-compatible async entry point.
    await _main_async(None)


if __name__ == "__main__":
    run()

"""
US Census Bureau API - Beef & Chicken Import Data Extractor

Extracts detailed beef and chicken import data from the US Census Bureau API for the last 5 years.
Includes all beef-related HS10 codes (fresh, frozen, offal, and prepared beef products) and
chicken-related HS10 codes (fresh, frozen, cuts, offal, and prepared chicken products).

Produces 2 output files:
- US_CENSUS_BEEF_IMPORTS.csv
- US_CENSUS_CHICKEN_IMPORTS.csv
"""

import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
import logging
import sys
import threading
from typing import List, Optional
import os
from pathlib import Path
from dotenv import load_dotenv
from concurrent.futures import ThreadPoolExecutor, as_completed
import time
from datetime import datetime
from import_utils import ensure_datasets_dir, save_dataset

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from offline_io import track_run, record_series  # noqa: E402
OFFLINE_ENABLED = True

load_dotenv(__import__('pathlib').Path(__file__).resolve().parents[1] / '.env')

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

API_KEY = os.getenv('US_CENSUS_API_KEY')
IMPORTS_BASE_URL = "https://api.census.gov/data/timeseries/intltrade/imports/hs"

# Thread-local storage for sessions (one session per thread for optimal performance)
_thread_local = threading.local()

def get_session():
    """Get or create a thread-local session for optimal connection pooling"""
    if not hasattr(_thread_local, 'session'):
        session = requests.Session()
        retry_strategy = Retry(
            total=3,
            backoff_factor=0.1,
            status_forcelist=[429, 500, 502, 503, 504],
        )
        adapter = HTTPAdapter(
            max_retries=retry_strategy,
            pool_connections=50,
            pool_maxsize=50
        )
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        _thread_local.session = session
    return _thread_local.session

# Regional aggregations to exclude (we only want individual countries)
REGIONAL_AGGREGATIONS = {
    'APEC', 'ASEAN', 'ASIA', 'AUSTRALIA AND OCEANIA', 'CACM', 'CAFTA-DR',
    'CENTRAL AMERICA', 'EURO AREA', 'EUROPE', 'EUROPEAN UNION', 'LAFTA',
    'NATO', 'NORTH AMERICA', 'OECD', 'PACIFIC RIM COUNTRIES', 'SOUTH AMERICA',
    'TOTAL FOR ALL COUNTRIES', 'TWENTY LATIN AMERICAN REPUBLICS', 'USMCA (NAFTA)'
}

# Beef HS10 codes — aligned with USDA ERS/FAS GATS "Beef imports" commodity
# aggregation (livestock-and-meat-international-trade-codes-and-conversions.xls).
# Covers fresh/chilled, frozen, salted/dried/smoked, and prepared bovine products.
# Excludes bovine offal (HS 0206) — ERS classifies offal as a separate category.
BEEF_HS10_CODES = [
    # Fresh/chilled bovine carcasses (0201.10)
    "0201100010", "0201100090", "0201100510", "0201100590",
    "0201101010", "0201101090", "0201105010", "0201105090",

    # Fresh/chilled bovine cuts with bone in (0201.20)
    "0201200200", "0201200400", "0201200600", "0201201000", "0201202000",
    "0201203000", "0201204000", "0201205000", "0201205015", "0201205025",
    "0201205035", "0201205045", "0201205055", "0201205065", "0201205075",
    "0201205085", "0201205090", "0201205091", "0201206000", "0201208000",
    "0201208010", "0201208090",

    # Fresh/chilled bovine boneless (0201.30)
    "0201300200", "0201300400", "0201300600", "0201301000", "0201302000",
    "0201303000", "0201304000", "0201305000", "0201305015", "0201305025",
    "0201305035", "0201305045", "0201305055", "0201305065", "0201305075",
    "0201305085", "0201305090", "0201306000", "0201308000", "0201308010",
    "0201308090",

    # Frozen bovine carcasses (0202.10)
    "0202100010", "0202100090", "0202100510", "0202100590",
    "0202101010", "0202101090", "0202105010", "0202105090",

    # Frozen bovine cuts with bone in (0202.20)
    "0202200200", "0202200400", "0202200600", "0202201000", "0202202000",
    "0202203000", "0202204000", "0202205000", "0202205025", "0202205035",
    "0202205045", "0202205055", "0202205065", "0202205075", "0202205085",
    "0202205090", "0202206000", "0202208000",

    # Frozen bovine boneless (0202.30)
    "0202300200", "0202300400", "0202300600", "0202301000", "0202302000",
    "0202303000", "0202304000", "0202305000", "0202305015", "0202305025",
    "0202305035", "0202305045", "0202305055", "0202305065", "0202305075",
    "0202305085", "0202305090", "0202306000", "0202308000",

    # Other meat & edible meat offal nesoi (0208.90)
    "0208904000",

    # Bovine salted, in brine, dried, or smoked (0210.20) + related (0210.90)
    "0210200000", "0210904000",

    # Beef sausages (1601)
    "1601004000", "1601004010", "1601004090",
    "1601006020", "1601006060", "1601006080",

    # Homogenized meat preparations (1602.10)
    "1602100000", "1602101000", "1602105060", "1602105080",

    # Prepared animal livers (1602.20)
    "1602204000",

    # Pork-and-beef mixtures (1602.49)
    "1602496000",

    # Prepared/preserved bovine (1602.50)
    "1602500500", "1602500720", "1602500740", "1602500800", "1602500900",
    "1602501020", "1602501040", "1602502020", "1602502040", "1602502120",
    "1602502140", "1602506000",

    # Other prepared/preserved meat containing beef (1602.90)
    "1602909060", "1602909080", "1602909160", "1602909180",
]

# Complete list of chicken HS10 codes (0207 - Meat and edible offal of poultry)
CHICKEN_HS10_CODES = [
    # Fresh/chilled chicken, not cut in pieces (0207.11)
    "0207110000", "0207110020", "0207110040", "0207110050", "0207110090",
    
    # Fresh/chilled chicken cuts and offal (0207.13)
    "0207130000", "0207131000", "0207132000", "0207133000", "0207134000",
    "0207135000", "0207136000", "0207137000", "0207138000", "0207139000",
    "0207139010", "0207139020", "0207139030", "0207139040", "0207139050",
    "0207139060", "0207139070", "0207139080", "0207139090",
    
    # Frozen chicken, not cut in pieces (0207.12)
    "0207120000", "0207120020", "0207120040", "0207120050", "0207120090",
    
    # Frozen chicken cuts and offal (0207.14)
    "0207140000", "0207140010", "0207140020", "0207140025", "0207140030",
    "0207140040", "0207140045", "0207140050", "0207140060", "0207140070",
    "0207140080", "0207140090", "0207141000", "0207142000", "0207143000",
    "0207144000", "0207145000", "0207146000", "0207147000", "0207148000",
    "0207149000", "0207149010", "0207149020", "0207149030", "0207149040",
    "0207149050", "0207149060", "0207149070", "0207149080", "0207149090",
    
    # Prepared/preserved chicken (1602.32)
    "1602320000", "1602321000", "1602322000", "1602323000", "1602324000",
    "1602325000", "1602326000", "1602327000", "1602328000", "1602329000",
    "1602329010", "1602329020", "1602329030", "1602329040", "1602329050",
    "1602329060", "1602329070", "1602329080", "1602329090",
]

# Remove duplicates
BEEF_HS10_CODES = sorted(list(set(BEEF_HS10_CODES)))
CHICKEN_HS10_CODES = sorted(list(set(CHICKEN_HS10_CODES)))

def _request_window(session: requests.Session, hs10: str, time_str: str) -> Optional[pd.DataFrame]:
    """One API call for a code over a `time` selector (single month or a range).

    Returns a DataFrame (possibly empty) on success, or None if the call failed
    and the caller should fall back to a narrower window.
    """
    params = {
        "get": "I_COMMODITY,I_COMMODITY_LDESC,GEN_VAL_MO,GEN_VAL_YR,GEN_QY1_MO,CTY_CODE,CTY_NAME",
        "time": time_str,
        "I_COMMODITY": hs10,
        "key": API_KEY
    }

    try:
        response = session.get(IMPORTS_BASE_URL, params=params, timeout=90)
    except Exception:
        return None

    # 204 = the code simply has no trade in this window; that is a valid empty
    # answer, not a failure worth retrying at a narrower granularity.
    if response.status_code == 204:
        return pd.DataFrame()
    if response.status_code != 200:
        return None

    try:
        data = response.json()
    except Exception:
        return None

    if len(data) <= 1:
        return pd.DataFrame()

    df = pd.DataFrame(data[1:], columns=data[0])
    df = df.loc[:, ~df.columns.duplicated()]
    df = df[~df['CTY_NAME'].isin(REGIONAL_AGGREGATIONS)]
    return df


def _stamp_period(df: pd.DataFrame) -> pd.DataFrame:
    """Derive YEAR/MONTH/DATE from the API's own `time` column (YYYY-MM)."""
    if df.empty:
        return df
    period = df['time'].astype(str)
    df = df.copy()
    df['YEAR'] = period.str.slice(0, 4).astype(int)
    df['MONTH'] = period.str.slice(5, 7).astype(int)
    df['DATE'] = period + "-01"
    return df


def fetch_imports_hs10(session: requests.Session, hs10: str, windows: List[str]) -> pd.DataFrame:
    """Fetch all import data for one HS10 code.

    `windows` is an ordered list of `time` selectors, coarsest first. The Census
    timeseries API accepts `from YYYY-MM to YYYY-MM`, so the whole 5-year history
    for a code is normally a single call; the per-year and per-month windows are
    only used as fallbacks when a broader window errors out, so a single bad
    response never silently drops a code.
    """
    for level, window in enumerate(windows):
        if isinstance(window, str):
            df = _request_window(session, hs10, window)
            if df is not None:
                return _stamp_period(df)
            continue

        # window is a list of narrower selectors: all of them must succeed,
        # otherwise fall through to the next (even narrower) level.
        parts = []
        ok = True
        for sub in window:
            df = _request_window(session, hs10, sub)
            if df is None:
                ok = False
                break
            if not df.empty:
                parts.append(df)
        if ok:
            if not parts:
                return pd.DataFrame()
            return _stamp_period(pd.concat(parts, ignore_index=True))

    logger.warning(f"  ! {hs10}: all request windows failed; code omitted from this run")
    raise RuntimeError(f"Census API failed for HS10 {hs10}")

def process_and_save_data(all_data: List[pd.DataFrame], output_file: str, product_type: str,
                          stats: Optional[dict] = None, series_id: Optional[str] = None) -> None:
    """Process and save import data"""
    if not all_data:
        logger.warning(f"No import data for {product_type}")
        return

    final_df = pd.concat(all_data, ignore_index=True)
    final_df = final_df.loc[:, ~final_df.columns.duplicated()]

    final_df = final_df.rename(columns={
        'I_COMMODITY': 'hs_code',
        'I_COMMODITY_LDESC': 'product_description',
        'GEN_VAL_MO': 'value_usd',
        'GEN_VAL_YR': 'value_ytd_usd',
        'GEN_QY1_MO': 'quantity_kg',
        'CTY_CODE': 'country_code',
        'CTY_NAME': 'country_name',
        'YEAR': 'year',
        'MONTH': 'month',
        'DATE': 'date'
    })
    final_df['value_usd'] = pd.to_numeric(final_df['value_usd'], errors='coerce')
    final_df['value_ytd_usd'] = pd.to_numeric(final_df['value_ytd_usd'], errors='coerce')
    final_df['quantity_kg'] = pd.to_numeric(final_df['quantity_kg'], errors='coerce')

    final_df = final_df.sort_values(['date', 'country_name', 'hs_code'])

    output_dir = ensure_datasets_dir()
    output_path = output_dir / output_file
    save_dataset(final_df, output_path, index=False)

    logger.info(f"✓ {product_type.upper()} IMPORTS: {len(final_df):,} records | "
                f"${final_df['value_usd'].sum():,.0f} total | "
                f"{final_df['country_name'].nunique()} countries")

    # Offline compatibility: two metrics per (date × hs_code × country).
    if stats is not None and series_id and not final_df.empty:
        try:
            base = final_df.copy()
            base["date"] = pd.to_datetime(base["date"]).dt.date
            def _dims(r):
                return {
                    "hs_code": str(r.get("hs_code") or ""),
                    "country_code": str(r.get("country_code") or ""),
                }
            value_df = base[["date", "hs_code", "country_code", "value_usd"]].copy()
            value_df["value"] = value_df["value_usd"]
            value_df["dims"] = value_df.apply(
                lambda r: {**_dims(r), "metric": "value_usd"}, axis=1
            )
            qty_df = base[["date", "hs_code", "country_code", "quantity_kg"]].copy()
            qty_df["value"] = qty_df["quantity_kg"]
            qty_df["dims"] = qty_df.apply(
                lambda r: {**_dims(r), "metric": "quantity_kg"}, axis=1
            )
            long = pd.concat(
                [value_df[["date", "value", "dims"]], qty_df[["date", "value", "dims"]]],
                ignore_index=True,
            ).dropna(subset=["value"])
            if not long.empty:
                result = record_series(long, series_id=series_id, run_id=stats["run_id"])
                stats["rows_written"] += result.rows_written
                stats["rows_added"] += result.rows_added
                stats["rows_revised"] += result.rows_revised
        except Exception as exc:
            logger.warning(f"Offline compatibility hook failed for {series_id}: {exc}")

def build_windows(years: List[int], current_year: int, current_month: int) -> List:
    """Ordered `time` selectors per code: whole range, then per-year, then per-month.

    Only the first level is used when the API behaves; the narrower levels exist
    so a single failing window degrades into more requests, never into less data.
    """
    months = []
    for year in years:
        for month in range(1, 13):
            if year == current_year and month > current_month:
                continue
            months.append(f"{year}-{str(month).zfill(2)}")

    full_range = f"from {months[0]} to {months[-1]}"
    per_year = []
    for year in years:
        year_months = [m for m in months if m.startswith(str(year))]
        if year_months:
            per_year.append(f"from {year_months[0]} to {year_months[-1]}")

    return [full_range, per_year, months]


def extract_data(hs10_codes: List[str], years: List[int], current_year: int, current_month: int) -> List[pd.DataFrame]:
    """Extract import data for given HS10 codes.

    One request per code covering the whole history (the API's `time` range
    selector), instead of one request per code/month. The per-month fan-out was
    ~11k calls, and the Census API now serialises heavy concurrency (~6 req/s
    aggregate regardless of worker count), which put the run well past its
    wall-clock budget.
    """
    windows = build_windows(years, current_year, current_month)
    all_data = []
    failures = []

    def worker(hs10):
        return fetch_imports_hs10(get_session(), hs10, windows)

    with ThreadPoolExecutor(max_workers=24) as executor:
        futures = {executor.submit(worker, hs10): hs10 for hs10 in hs10_codes}

        completed = 0
        for future in as_completed(futures):
            hs10 = futures[future]
            try:
                df = future.result()
                if not df.empty:
                    all_data.append(df)
            except Exception as exc:
                failures.append((hs10, str(exc)))
            completed += 1
            if completed % 25 == 0:
                logger.info(f"  Progress: {completed:,}/{len(futures):,} codes completed")

    if failures:
        # Partial coverage would quietly shrink the CSV; fail the run instead.
        raise RuntimeError(
            f"{len(failures)} HS10 codes could not be fetched: "
            + ", ".join(code for code, _ in failures[:10])
        )

    return all_data

def main():
    with track_run("us_census_beef_imports") as stats:
        current_year = datetime.now().year
        current_month = datetime.now().month
        years = list(range(current_year - 4, current_year + 1))

        logger.info("=" * 80)
        logger.info("US CENSUS BUREAU - BEEF & CHICKEN IMPORT EXTRACTOR")
        logger.info("=" * 80)
        logger.info(f"Beef HS10 Codes: {len(BEEF_HS10_CODES)}")
        logger.info(f"Chicken HS10 Codes: {len(CHICKEN_HS10_CODES)}")
        logger.info(f"Years: {years} (last 5 years)")
        logger.info(f"Outputs: 2 files (beef imports, chicken imports)")

        total_calls = len(BEEF_HS10_CODES) + len(CHICKEN_HS10_CODES)
        logger.info(f"Total API calls: {total_calls:,} (one time-range request per HS10 code)")
        logger.info("Census credentials configured")
        logger.info("=" * 80)

        start = time.time()

        logger.info("\nExtracting data (one time-range request per HS10 code)...")

        logger.info("Fetching beef imports...")
        beef_imports_data = extract_data(BEEF_HS10_CODES, years, current_year, current_month)
        process_and_save_data(beef_imports_data, 'US_CENSUS_BEEF_IMPORTS.csv', "beef",
                              stats=stats, series_id="US_CENSUS_BEEF_IMPORTS")

        logger.info("Fetching chicken imports...")
        chicken_imports_data = extract_data(CHICKEN_HS10_CODES, years, current_year, current_month)
        process_and_save_data(chicken_imports_data, 'US_CENSUS_CHICKEN_IMPORTS.csv', "chicken",
                              stats=stats, series_id="US_CENSUS_CHICKEN_IMPORTS")

        elapsed = time.time() - start

        logger.info("\n" + "=" * 80)
        logger.info("✓ ALL EXTRACTIONS COMPLETE!")
        logger.info("=" * 80)
        logger.info(f"Execution time: {elapsed/60:.1f} minutes ({total_calls/elapsed:.1f} req/s)")
        logger.info("=" * 80)


def run():
    return main()


if __name__ == "__main__":
    main()

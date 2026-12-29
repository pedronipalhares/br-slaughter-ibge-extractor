"""
US BLS Slaughter Statistics Extractor

This module extracts employment and earnings data for beef and poultry slaughter facilities
from the US Bureau of Labor Statistics (BLS) Current Employment Statistics (CES) API.

Data includes:
- All Employees for NAICS 311611 (Animal Slaughtering and Processing - Beef)
- All Employees for NAICS 311615 (Animal Slaughtering and Processing - Poultry)  
- Average Hourly Earnings for NAICS 3116 (Animal Slaughtering and Processing - Combined)
- Average Hourly Earnings for NAICS 311615 (Animal Slaughtering and Processing - Poultry)
- Consumer Price Index (CPI-U) for inflation adjustment
- Real (inflation-adjusted) earnings in constant dollars of the latest month
"""

import os
import sys
import requests
import pandas as pd
import warnings
import logging
import time
import ssl
import urllib3
from datetime import datetime
from pathlib import Path
from typing import Optional, Dict, List, Tuple
from concurrent.futures import ThreadPoolExecutor, as_completed
from dotenv import load_dotenv
from import_utils import save_dataset, ensure_datasets_dir

# Offline compatibility.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from offline_io import track_run, record_series  # noqa: E402
OFFLINE_ENABLED = True

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# Disable SSL warnings and FutureWarnings
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
warnings.simplefilter(action='ignore', category=FutureWarning)
warnings.filterwarnings("ignore")

# Constants
from import_utils import get_datasets_dir
load_dotenv(__import__('pathlib').Path(__file__).resolve().parents[1] / '.env')
DATASETS_DIR = get_datasets_dir()
BLS_API_URL = "https://api.bls.gov/publicAPI/v2/timeseries/data/"
MAX_RETRIES = 3
RETRY_DELAY = 2  # seconds
REQUEST_TIMEOUT = 60


def get_bls_api_key() -> Optional[str]:
    """
    Get BLS API key from environment variables.
    
    Returns:
        Optional[str]: BLS API key or None if not found
    """
    load_dotenv(__import__('pathlib').Path(__file__).resolve().parents[1] / '.env')
    api_key = os.getenv("BLS_API_KEY")
    
    if not api_key:
        logger.warning("BLS_API_KEY not found in environment variables")
        logger.info("API requests will be made without registration (limited to 10 years)")
    
    return api_key


def create_bls_payload(series_ids: List[str], start_year: int = 2007, 
                      end_year: Optional[int] = None, api_key: Optional[str] = None) -> Dict:
    """
    Create payload for BLS API request.
    
    Args:
        series_ids: List of BLS series IDs to request
        start_year: Starting year for data
        end_year: Ending year for data (defaults to current year)
        api_key: BLS API key for authenticated requests
        
    Returns:
        Dict: Payload for BLS API request
    """
    if end_year is None:
        end_year = datetime.utcnow().year
        
    payload = {
        "seriesid": series_ids,
        "startyear": str(start_year),
        "endyear": str(end_year),
    }
    
    if api_key:
        payload["registrationkey"] = api_key
        
    return payload


def fetch_bls_timeseries(series_ids: List[str], start_year: int = 2007, 
                        end_year: Optional[int] = None, api_key: Optional[str] = None) -> Optional[pd.DataFrame]:
    """
    Retrieve BLS CES series data and return as tidy DataFrame.
    
    Args:
        series_ids: List of BLS series IDs to fetch
        start_year: Starting year for data
        end_year: Ending year for data (defaults to current year)
        api_key: BLS API key for authenticated requests
        
    Returns:
        Optional[pd.DataFrame]: DataFrame with series data or None if failed
    """
    payload = create_bls_payload(series_ids, start_year, end_year, api_key)
    
    for attempt in range(MAX_RETRIES):
        try:
            logger.info(f"Fetching BLS data for series: {series_ids} (attempt {attempt + 1}/{MAX_RETRIES})")
            
            response = requests.post(
                BLS_API_URL,
                json=payload,
                timeout=REQUEST_TIMEOUT,
                verify=True
            )
            response.raise_for_status()
            
            # Handle different encodings
            try:
                raw_data = response.json()
            except UnicodeDecodeError:
                try:
                    raw_data = response.json(encoding='utf-8')
                except UnicodeDecodeError:
                    try:
                        raw_data = response.json(encoding='latin-1')
                    except UnicodeDecodeError:
                        raw_data = response.json(encoding='cp1252')
            
            # Validate response structure
            if "Results" not in raw_data or "series" not in raw_data["Results"]:
                logger.error(f"Invalid response structure: {raw_data}")
                if attempt < MAX_RETRIES - 1:
                    time.sleep(RETRY_DELAY * (2 ** attempt))
                    continue
                return None
            
            series_data = raw_data["Results"]["series"]
            if not series_data:
                logger.error("No series data in response")
                if attempt < MAX_RETRIES - 1:
                    time.sleep(RETRY_DELAY * (2 ** attempt))
                    continue
                return None
            
            # Process the data
            records = []
            for series in series_data:
                series_id = series["seriesID"]
                for item in series["data"]:
                    try:
                        # Convert period like 'M07' to month 07, then create datetime
                        period = item["period"]
                        if period.startswith('M'):
                            month = int(period[1:])
                            year = int(item["year"])
                            date = datetime(year, month, 1)
                            
                            # Clean and convert value
                            value_str = item["value"].replace(",", "")
                            value = float(value_str)
                            
                            records.append({
                                "series_id": series_id,
                                "date": date,
                                "value": value,
                            })
                    except (ValueError, KeyError) as e:
                        logger.warning(f"Error processing data item: {item}, error: {e}")
                        continue
            
            if not records:
                logger.error("No valid records processed from response")
                if attempt < MAX_RETRIES - 1:
                    time.sleep(RETRY_DELAY * (2 ** attempt))
                    continue
                return None
            
            df = pd.DataFrame(records).sort_values("date")
            logger.info(f"Successfully retrieved {len(df)} records")
            return df
            
        except Exception as e:
            logger.error(f"Error fetching BLS data: {str(e)}")
            if attempt < MAX_RETRIES - 1:
                time.sleep(RETRY_DELAY * (2 ** attempt))
                continue
            return None
    
    return None


def get_slaughter_employment_stats(start_year: int = 2007,
                                  end_year: Optional[int] = None,
                                  seasonally_adjusted: bool = True,
                                  api_key: Optional[str] = None) -> Optional[pd.DataFrame]:
    """
    Fetch employment and earnings statistics for beef and poultry slaughter facilities.
    
    Args:
        start_year: Starting year for data collection (default: 2007)
        end_year: Ending year for data collection (defaults to current year)
        seasonally_adjusted: Whether to get seasonally adjusted data
        api_key: BLS API key for authenticated requests
        
    Returns:
        Optional[pd.DataFrame]: DataFrame with slaughter employment statistics
    """
    # Determine series prefix based on seasonal adjustment
    sa_prefix = "CES" if seasonally_adjusted else "CEU"
    
    # Define series IDs for different data types
    # CES data-type codes: 01 = All Employees, 03 = Avg Hourly Earnings (all emp.)
    series_mapping = {
        "beef_employees_thousands": f"{sa_prefix}3231161101",   # NAICS 311611 All Employees
        "poultry_employees_thousands": f"{sa_prefix}3231161501",  # NAICS 311615 All Employees  
        "combined_avg_hourly_earnings_usd": f"{sa_prefix}3231160003",    # NAICS 3116 Avg Hourly Earnings (Combined)
        "beef_avg_hourly_earnings_usd": f"{sa_prefix}3231161103",    # NAICS 311611 Avg Hourly Earnings (Beef)
        "poultry_avg_hourly_earnings_usd": f"{sa_prefix}3231161503", # NAICS 311615 Avg Hourly Earnings (Poultry)
    }
    
    # Fetch data using parallel execution
    series_ids = list(series_mapping.values())
    
    logger.info(f"Fetching data for series: {series_mapping}")
    df_long = fetch_bls_timeseries(series_ids, start_year, end_year, api_key)
    
    if df_long is None:
        logger.error("Failed to fetch BLS timeseries data")
        return None
    
    # Convert to wide format
    try:
        df_wide = (
            df_long.pivot(index="date", columns="series_id", values="value")
            .rename(columns={v: k for k, v in series_mapping.items()})
            .sort_index()
        )
        
        # Forward-fill earnings so last employment point always has a pay figure
        if "combined_avg_hourly_earnings_usd" in df_wide.columns:
            df_wide["combined_avg_hourly_earnings_usd"] = df_wide["combined_avg_hourly_earnings_usd"].ffill()
        
        # Forward-fill separate industry earnings if available
        if "beef_avg_hourly_earnings_usd" in df_wide.columns:
            df_wide["beef_avg_hourly_earnings_usd"] = df_wide["beef_avg_hourly_earnings_usd"].ffill()
            
        if "poultry_avg_hourly_earnings_usd" in df_wide.columns:
            df_wide["poultry_avg_hourly_earnings_usd"] = df_wide["poultry_avg_hourly_earnings_usd"].ffill()
        
        # Add metadata columns
        df_wide["seasonally_adjusted"] = seasonally_adjusted
        df_wide["data_source"] = "BLS_CES"
        df_wide["last_updated"] = datetime.utcnow()
        
        # Reset index to make date a column
        df_wide = df_wide.reset_index()
        
        logger.info(f"Successfully processed {len(df_wide)} records")
        return df_wide
        
    except Exception as e:
        logger.error(f"Error processing data to wide format: {str(e)}")
        return None


def validate_data(df: pd.DataFrame) -> bool:
    """
    Validate the processed DataFrame.
    
    Args:
        df: DataFrame to validate
        
    Returns:
        bool: True if data is valid, False otherwise
    """
    if df is None or df.empty:
        logger.error("DataFrame is None or empty")
        return False
    
    required_columns = ["date", "beef_employees_thousands", "poultry_employees_thousands", "combined_avg_hourly_earnings_usd"]
    missing_columns = [col for col in required_columns if col not in df.columns]
    
    if missing_columns:
        logger.error(f"Missing required columns: {missing_columns}")
        return False
    
    # Check for reasonable data ranges
    if df["beef_employees_thousands"].max() > 1000 or df["beef_employees_thousands"].min() < 0:
        logger.warning("Beef employment data outside expected range")
    
    if df["poultry_employees_thousands"].max() > 1000 or df["poultry_employees_thousands"].min() < 0:
        logger.warning("Poultry employment data outside expected range")
    
    if df["combined_avg_hourly_earnings_usd"].max() > 100 or df["combined_avg_hourly_earnings_usd"].min() < 5:
        logger.warning("Hourly earnings data outside expected range")
    
    # Validate separate earnings data if available
    if "beef_avg_hourly_earnings_usd" in df.columns:
        if df["beef_avg_hourly_earnings_usd"].dropna().max() > 100 or df["beef_avg_hourly_earnings_usd"].dropna().min() < 5:
            logger.warning("Beef hourly earnings data outside expected range")
    
    if "poultry_avg_hourly_earnings_usd" in df.columns:
        if df["poultry_avg_hourly_earnings_usd"].dropna().max() > 100 or df["poultry_avg_hourly_earnings_usd"].dropna().min() < 5:
            logger.warning("Poultry hourly earnings data outside expected range")
    
    # Validate real (inflation-adjusted) earnings data if available
    real_earnings_columns = [col for col in df.columns if "real_usd" in col]
    for col in real_earnings_columns:
        if df[col].dropna().max() > 100 or df[col].dropna().min() < 5:
            logger.warning(f"Real earnings data in {col} outside expected range")
    
    # Validate CPI data if available
    if "cpi_index" in df.columns:
        if df["cpi_index"].dropna().min() < 50 or df["cpi_index"].dropna().max() > 500:
            logger.warning("CPI index data outside expected range (50-500)")
        else:
            logger.info(f"CPI data range: {df['cpi_index'].min():.1f} to {df['cpi_index'].max():.1f}")
    
    logger.info("Data validation passed")
    return True


def fetch_cpi_data(start_year: int = 2007, end_year: Optional[int] = None, 
                  api_key: Optional[str] = None) -> Optional[pd.DataFrame]:
    """
    Fetch Consumer Price Index (CPI-U) data for inflation adjustment.
    
    Args:
        start_year: Starting year for CPI data
        end_year: Ending year for CPI data (defaults to current year)
        api_key: BLS API key for authenticated requests
        
    Returns:
        Optional[pd.DataFrame]: DataFrame with CPI data or None if failed
    """
    # CPI-U: Consumer Price Index for All Urban Consumers (seasonally adjusted)
    cpi_series_id = ["CUUR0000SA0"]  # All items CPI-U, seasonally adjusted
    
    logger.info("Fetching CPI data for inflation adjustment")
    cpi_df = fetch_bls_timeseries(cpi_series_id, start_year, end_year, api_key)
    
    if cpi_df is None:
        logger.error("Failed to fetch CPI data")
        return None
    
    # Rename columns for clarity
    cpi_df = cpi_df.rename(columns={"series_id": "cpi_series_id", "value": "cpi_index"})
    cpi_df = cpi_df[["date", "cpi_index"]]
    
    return cpi_df


def calculate_real_earnings(df: pd.DataFrame, base_date: Optional[datetime] = None) -> pd.DataFrame:
    """
    Calculate inflation-adjusted (real) earnings using CPI.
    
    Args:
        df: DataFrame with nominal earnings and CPI data
        base_date: Base date for inflation adjustment (defaults to latest date)
        
    Returns:
        pd.DataFrame: DataFrame with additional real earnings columns
    """
    if "cpi_index" not in df.columns:
        logger.warning("No CPI data available for inflation adjustment")
        return df
    
    # Use latest available date as base period if not specified
    if base_date is None:
        base_date = df["date"].max()
    
    # Get base period CPI
    base_cpi = df[df["date"] == base_date]["cpi_index"].iloc[0] if len(df[df["date"] == base_date]) > 0 else df["cpi_index"].iloc[-1]
    
    logger.info(f"Using {base_date.strftime('%Y-%m')} as base period (CPI: {base_cpi:.1f})")
    
    # Calculate inflation adjustment factor
    df["inflation_factor"] = base_cpi / df["cpi_index"]
    
    # Calculate real earnings (in constant dollars of base period)
    earnings_columns = [col for col in df.columns if "avg_hourly_earnings" in col and "real" not in col]
    
    for col in earnings_columns:
        if col in df.columns:
            real_col = col.replace("_usd", "_real_usd")
            df[real_col] = df[col] * df["inflation_factor"]
            logger.info(f"Created real earnings column: {real_col}")
    
    return df


def _main_impl(stats):
    """
    Main function to run the BLS slaughter statistics extractor.
    """
    logger.info("Starting BLS slaughter statistics data extraction...")

    try:
        # Get API key
        api_key = get_bls_api_key()
        
        # Get employment and earnings data
        df = get_slaughter_employment_stats(
            start_year=2007,
            seasonally_adjusted=True,
            api_key=api_key
        )
        
        if df is None:
            logger.error("Failed to fetch slaughter employment statistics")
            return
        
        # Get CPI data for inflation adjustment
        cpi_df = fetch_cpi_data(
            start_year=2007,
            api_key=api_key
        )
        
        if cpi_df is not None:
            # Merge CPI data with employment data
            df = df.merge(cpi_df, on="date", how="left")
            
            # Calculate real (inflation-adjusted) earnings
            df = calculate_real_earnings(df)
            
            logger.info("Successfully added inflation-adjusted earnings columns")
        else:
            logger.warning("CPI data unavailable - proceeding without inflation adjustment")
        
        # Validate the data
        if not validate_data(df):
            logger.error("Data validation failed")
            return
        
        # Display basic info
        logger.info(f"Data range: {df['date'].min()} to {df['date'].max()}")
        logger.info(f"Total records: {len(df)}")
        
        # Save the data
        filename = "US_BLS_SLAUGHTER_EMPLOYMENT_STATS.csv"
        save_dataset(df, filename, index=False)

        # Compatibility conversion: wide -> long, each metric column becomes a dims.metric row.
        metric_cols = [c for c in df.columns if c not in
                       ("date", "seasonally_adjusted", "data_source",
                        "last_updated", "inflation_factor")]
        long = (
            df.melt(id_vars=["date"], value_vars=metric_cols,
                    var_name="metric", value_name="value")
              .dropna(subset=["value"])
              .assign(
                  date=lambda d: pd.to_datetime(d["date"]).dt.date,
                  dims=lambda d: d["metric"].map(lambda m: {"metric": m}),
              )
              [["date", "value", "dims"]]
        )
        result = record_series(long, series_id="US_BLS_SLAUGHTER_EMPLOYMENT_STATS",
                               run_id=stats["run_id"])
        stats["rows_written"] += result.rows_written
        stats["rows_added"]   += result.rows_added
        stats["rows_revised"] += result.rows_revised

        logger.info(f"Data successfully saved as {filename}")
        logger.info("BLS slaughter statistics extraction completed successfully")

    except Exception as e:
        logger.error(f"Error in main execution: {str(e)}")
        raise


def main():
    with track_run("us_bls_slaughter_stats") as stats:
        _main_impl(stats)


def run():
    main()


if __name__ == "__main__":
    main()
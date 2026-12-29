import pandas as pd
import requests
import ssl
import urllib3
import warnings
from urllib3.util.ssl_ import create_urllib3_context
import logging
from pathlib import Path
import os
import sys
import time
from datetime import datetime
import json

# Add the parent directory to the Python path
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from import_utils import save_dataset

# Offline compatibility.
from offline_io import track_run, record_series  # noqa: E402
OFFLINE_ENABLED = True

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Suppress warnings
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
warnings.simplefilter(action='ignore', category=FutureWarning)

class TLSAdapter(requests.adapters.HTTPAdapter):
    def init_poolmanager(self, *args, **kwargs):
        ctx = ssl.create_default_context()
        ctx.check_hostname=True
        ctx.verify_mode = ssl.CERT_REQUIRED
        kwargs['ssl_context'] = ctx
        return super(TLSAdapter, self).init_poolmanager(*args, **kwargs)

class USCropDroughtExtractor:
    def __init__(self):
        self.base_url = 'https://agindrought.unl.edu/Home.aspx/ReturnCropData2020'
        self.filename = 'US_CROP_DROUGHT.csv'
        self.livestock_filename = 'US_CATTLE_DROUGHT.csv'
        
        # AgInDrought exposes crops and livestock through the same endpoint.
        # Keep the two groups separate so the existing crop dataset/series is
        # not polluted by cattle rows.
        self.crop_commodities = ['corn', 'soybeans', 'cotton']
        self.livestock_commodities = ['cattle']
        self.commodities = self.crop_commodities + self.livestock_commodities
        
        # Set up session with TLS adapter
        self.session = requests.Session()
        self.session.mount('https://', TLSAdapter())
        
        # Set up headers
        self.headers = {
            'Accept': 'application/json, text/javascript, */*; q=0.01',
            'Accept-Language': 'pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7,it;q=0.6',
            'Connection': 'keep-alive',
            'Content-Type': 'application/json; charset=utf-8',
            'Referer': 'https://agindrought.unl.edu/TimeSeries.aspx?1',
            'Sec-Fetch-Dest': 'empty',
            'Sec-Fetch-Mode': 'cors',
            'Sec-Fetch-Site': 'same-origin',
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/117.0.0.0 Safari/537.36',
            'X-Requested-With': 'XMLHttpRequest',
            'sec-ch-ua': '"Google Chrome";v="117", "Not;A=Brand";v="8", "Chromium";v="117"',
            'sec-ch-ua-mobile': '?0',
            'sec-ch-ua-platform': '"Windows"',
        }
        
        # Track failed commodities for retry
        self.failed_commodities = []

    def _fetch_with_retry(self, commodity: str, max_retries: int = 3) -> pd.DataFrame:
        """Fetch a single commodity drought data with retry logic"""
        retry_count = 0
        base_delay = 5  # Base delay in seconds
        
        while retry_count < max_retries:
            try:
                params = {
                    'ctype': f'"{commodity}"',
                    'ltype': '"1"',
                    'loc': '"United States"'
                }
                
                response = self.session.get(
                    self.base_url,
                    params=params,
                    headers=self.headers,
                    verify=True
                )
                
                if response.status_code == 429:  # Too Many Requests
                    retry_after = int(response.headers.get('Retry-After', 5))
                    logger.warning(f"Rate limit hit for {commodity}, waiting {retry_after} seconds")
                    time.sleep(retry_after)
                    retry_count += 1
                    continue
                
                if response.status_code == 403:  # Forbidden - likely rate limit
                    delay = base_delay * (2 ** retry_count)  # Exponential backoff
                    logger.warning(f"403 error for {commodity}, retrying in {delay} seconds (attempt {retry_count+1}/{max_retries})")
                    time.sleep(delay)
                    retry_count += 1
                    continue
                
                if response.status_code != 200:
                    logger.error(f"Error fetching {commodity}: HTTP {response.status_code}")
                    return None
                
                data = response.json()
                if 'd' not in data:
                    logger.warning(f"No data returned for {commodity}")
                    return None
                
                df = pd.DataFrame(list(data['d']))
                df = df.drop(['__type'], axis=1)
                df['Crop'] = commodity
                
                return df
                
            except Exception as e:
                logger.error(f"Error fetching {commodity}: {str(e)}")
                delay = base_delay * (2 ** retry_count)
                logger.warning(f"Retrying {commodity} in {delay} seconds (attempt {retry_count+1}/{max_retries})")
                time.sleep(delay)
                retry_count += 1
        
        logger.error(f"Failed to fetch {commodity} after {max_retries} attempts")
        self.failed_commodities.append(commodity)
        return None

    def _fetch_all_commodities(self) -> pd.DataFrame:
        """Fetch all commodity drought data with improved error handling"""
        df_list = []
        
        for commodity in self.commodities:
            # Add random delay between requests
            time.sleep(1.0)
            df = self._fetch_with_retry(commodity)
            
            if df is not None:
                df_list.append(df)
                logger.info(f"Successfully fetched data for {commodity}")
        
        if not df_list:
            raise Exception("No data was fetched successfully")
        
        # Log summary of failed commodities
        if self.failed_commodities:
            logger.warning(f"Failed to fetch {len(self.failed_commodities)} commodities: {', '.join(self.failed_commodities)}")
        
        return pd.concat(df_list, ignore_index=True)

    def _process_data(self, df: pd.DataFrame) -> pd.DataFrame:
        """Process the raw data into a standardized format with optimized operations"""
        try:
            # Calculate drought percentages
            df['D0'] = (df['D0'] - df['D1']) / 100
            df['D1'] = (df['D1'] - df['D2']) / 100
            df['D2'] = (df['D2'] - df['D3']) / 100
            df['D3'] = (df['D3'] - df['D4']) / 100
            df['D4'] = df['D4'] / 100
            df['Novalue'] = df['None'] / 100
            
            # Calculate drought index
            df['Index'] = df.D0*1 + df.D1*2 + df.D2*3 + df.D3*4 + df.D4*5 + df.Novalue*0
            
            # Convert date column
            df['Date'] = pd.to_datetime(df['Date'], errors='coerce')
            df['Month'] = df['Date'].dt.month
            df['Year'] = df['Date'].dt.year
            
            # Drop unnecessary columns
            df = df.drop(['None'], axis=1)
            
            # Drop rows with missing dates
            df = df.dropna(subset=['Date'])
            
            return df
            
        except Exception as e:
            logger.error(f"Error processing crop drought data: {str(e)}")
            raise

    def _save_data(self, df: pd.DataFrame) -> None:
        """Save crop and cattle data to their respective CSV files."""
        try:
            crop_df = df[df['Crop'].isin(self.crop_commodities)].copy()
            cattle_df = df[df['Crop'].isin(self.livestock_commodities)].copy()

            if not crop_df.empty:
                output_path = save_dataset(crop_df, self.filename, index=False, compression='infer')
                logger.info(f"Crop drought data saved to {output_path}")
            if not cattle_df.empty:
                output_path = save_dataset(cattle_df, self.livestock_filename, index=False, compression='infer')
                logger.info(f"Cattle drought data saved to {output_path}")
        except Exception as e:
            logger.error(f"Error saving crop/livestock drought data: {str(e)}")
            raise

    def extract(self) -> pd.DataFrame:
        """Main method to extract and process data"""
        try:
            start_time = time.time()
            
            # Fetch data from API
            logger.info("Starting data extraction from AgInDrought API")
            raw_data = self._fetch_all_commodities()
            
            # Process data
            df = self._process_data(raw_data)
            
            # Save data
            self._save_data(df)
            
            elapsed_time = time.time() - start_time
            logger.info(f"Successfully extracted crop/livestock data from {df.Date.min()} to {df.Date.max()} in {elapsed_time:.2f} seconds")
            return df
            
        except Exception as e:
            logger.error(f"Failed to extract crop/livestock drought data: {str(e)}")
            raise

def run():
    """Entry point for the extractor"""
    with track_run("us_crop_drought") as stats:
        try:
            extractor = USCropDroughtExtractor()
            df = extractor.extract()

            # Compatibility conversion: D0-D4, Novalue, Index per commodity.
            metric_cols = ["D0", "D1", "D2", "D3", "D4", "Novalue", "Index"]
            metric_cols = [c for c in metric_cols if c in df.columns]

            def record_commodity_series(frame: pd.DataFrame, series_id: str, dimension: str):
                if frame.empty:
                    return
                long = frame.melt(
                    id_vars=["Date", "Crop"],
                    value_vars=metric_cols,
                    var_name="metric",
                    value_name="value",
                ).dropna(subset=["value"])
                long["dims"] = long.apply(
                    lambda r: {dimension: r["Crop"], "metric": r["metric"]},
                    axis=1,
                )
                long["date"] = pd.to_datetime(long["Date"]).dt.date
                long = long[["date", "value", "dims"]]
                result = record_series(long, series_id=series_id,
                                       run_id=stats["run_id"])
                stats["rows_written"] += result.rows_written
                stats["rows_added"] += result.rows_added
                stats["rows_revised"] += result.rows_revised

            record_commodity_series(
                df[df["Crop"].isin(extractor.crop_commodities)],
                series_id="US_CROP_DROUGHT",
                dimension="crop",
            )
            record_commodity_series(
                df[df["Crop"].isin(extractor.livestock_commodities)],
                series_id="US_CATTLE_DROUGHT",
                dimension="livestock",
            )
            return df
        except Exception as e:
            logger.error(f"Error running crop drought extractor: {str(e)}")
            raise

if __name__ == "__main__":
    run()

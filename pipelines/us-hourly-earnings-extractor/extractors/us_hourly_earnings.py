import pandas as pd
import requests
import ssl
import sys
import urllib3
import warnings
import json
import logging
from urllib3.util.ssl_ import create_urllib3_context
import os
from datetime import datetime
from pathlib import Path
import concurrent.futures

from import_utils import save_dataset, ensure_datasets_dir

# Offline compatibility.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from offline_io import track_run, record_series  # noqa: E402
OFFLINE_ENABLED = True

# Disable SSL warnings
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
warnings.simplefilter(action='ignore', category=FutureWarning)
warnings.filterwarnings("ignore")

class TLSAdapter(requests.adapters.HTTPAdapter):
    def init_poolmanager(self, *args, **kwargs):
        ctx = create_urllib3_context()
        ctx.check_hostname=True
        ctx.verify_mode = ssl.CERT_REQUIRED
        kwargs['ssl_context'] = ctx
        return super(TLSAdapter, self).init_poolmanager(*args, **kwargs)

def get_hourly_earnings_data():
    """
    Fetch US average hourly earnings data from BLS API
    """
    try:
        # Create session with TLS adapter
        session = requests.Session()
        session.mount('https://', TLSAdapter())

        # API configuration
        registration_key = os.getenv('BLS_API_KEY')
        today = datetime.today()
        current_year = int(today.strftime('%Y'))
        
        # Series ID to fetch (Average Hourly Earnings of All Employees, Total Private)
        series_id = 'CES0500000003'
        
        # Prepare request data
        headers = {'Content-type': 'application/json'}
        data = json.dumps({
            'seriesid': [series_id],
            'startyear': str(current_year - 19),  # Get 20 years of data
            'endyear': str(current_year),
            'registrationkey': registration_key
        })
        
        # Make API request
        response = session.post(
            'https://api.bls.gov/publicAPI/v2/timeseries/data/',
            data=data,
            headers=headers,
            verify=True
        )
        
        if response.status_code != 200:
            print(f"Error fetching data: {response.status_code}")
            return None
            
        json_data = json.loads(response.text)
        
        # Check if the request was successful
        if json_data['status'] != 'REQUEST_SUCCEEDED':
            print(f"Error from BLS API: {json_data['message']}")
            return None
        
        # Process data
        df_list = []
        for series in json_data['Results']['series']:
            df = pd.DataFrame({
                'series id': [],
                'year': [],
                'period': [],
                'value': [],
                'footnotes': []
            })
            
            series_id = series['seriesID']
            for item in series['data']:
                year = item['year']
                period = item['period']
                value = item['value']
                footnotes = ""
                
                for footnote in item['footnotes']:
                    if footnote:
                        footnotes = footnotes + footnote['text'] + ','
                
                if 'M01' <= period <= 'M12':
                    df.loc[len(df.index)] = [series_id, year, period, value, footnotes[0:-1] if footnotes else ""]
            
            df_list.append(df)
        
        if not df_list:
            print("No data was successfully fetched")
            return None
            
        # Combine all data
        data = pd.concat(df_list)
        
        # Clean and transform data
        data['period'] = data['period'].str[1:]
        data = data.drop(['series id', 'footnotes'], axis=1)
        data.columns = ['Year', 'Month', 'HourlyEarnings']
        data['Date'] = pd.to_datetime(dict(year=data.Year, month=data.Month, day=1))
        
        # Convert hourly earnings to numeric
        data['HourlyEarnings'] = pd.to_numeric(data['HourlyEarnings'], errors='coerce')
        
        return data

    except Exception as e:
        print(f"Error in get_hourly_earnings_data: {str(e)}")
        return None

# ensure_datasets_dir is now imported from import_utils

def save_data(df):
    """
    Save the processed data to CSV file
    """
    try:
        # Get the datasets directory
        datasets_dir = ensure_datasets_dir()

        # Save data
        save_dataset(df, 'US_HOURLY_EARNINGS_MONTHLY.csv', index=False)
        print(f"Saved hourly earnings data to {datasets_dir / 'US_HOURLY_EARNINGS_MONTHLY.csv'}")

    except Exception as e:
        print(f"Error saving data: {str(e)}")

def main():
    """
    Main function to run the extractor
    """
    with track_run("us_hourly_earnings") as stats:
        print("Starting US hourly earnings data extraction...")

        df = get_hourly_earnings_data()
        if df is None:
            print("Failed to fetch hourly earnings data")
            return

        save_data(df)

        df_db = (
            df.assign(
                date=pd.to_datetime(df["Date"]).dt.date,
                value=pd.to_numeric(df["HourlyEarnings"], errors="coerce"),
            )
            .dropna(subset=["value"])
            [["date", "value"]]
            .drop_duplicates(subset=["date"], keep="last")
        )
        result = record_series(df_db, series_id="US_HOURLY_EARNINGS_MONTHLY",
                               run_id=stats["run_id"])
        stats["rows_written"] += result.rows_written
        stats["rows_added"]   += result.rows_added
        stats["rows_revised"] += result.rows_revised
        print("Data extraction completed successfully")


def run():
    main()


if __name__ == "__main__":
    main()
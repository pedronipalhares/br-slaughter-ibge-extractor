import pandas as pd
import requests
import io
import ssl
import sys
import logging
import urllib3
import warnings
from urllib3.util.ssl_ import create_urllib3_context
from pathlib import Path
import concurrent.futures
from import_utils import ensure_datasets_dir

# Offline compatibility (tolerant import).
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

def fetch_slaughter_data(url):
    """
    Fetch slaughter data from IBGE API
    """
    try:
        # Create session with TLS adapter
        session = requests.Session()
        session.mount('https://', TLSAdapter())
        
        # Make API request
        response = session.get(url, verify=True)
        
        if response.status_code != 200:
            print(f"Error fetching data: {response.status_code}")
            return None
            
        # Process data
        df = pd.read_json(io.StringIO(response.text))
        df = df[1:]  # Skip the first row which contains metadata
        
        # Extract year and quarter from date string
        df['Year'] = df.D3C.str[:4]
        df['Quarter'] = df.D3C.str[-2:]
        
        # Filter and transform data
        df = df.filter(['V', 'MN', 'Year', 'Quarter', 'D4N'])
        df['MonthInQuarter'] = df.D4N.str[3:4]
        df['MonthInQuarter'] = df.MonthInQuarter.astype(int)
        df['Quarter'] = df.Quarter.astype(int)
        df['Month'] = (df.Quarter-1) * 3 + df.MonthInQuarter
        
        # Pivot and reshape data
        df = df.filter(['V', 'MN', 'Year', 'Quarter', 'Month'])
        df = pd.pivot_table(df, values='V', columns='MN', index=['Year', 'Quarter', 'Month'], aggfunc='sum')
        df = df.reset_index()
        df.columns = ['Year', 'Quarter', 'Month', 'Heads', 'Kilograms']
        
        # Add date column
        df['Date'] = pd.to_datetime(dict(year=df.Year, month=df.Month, day=1))
        
        return df
        
    except Exception as e:
        print(f"Error in fetch_slaughter_data: {str(e)}")
        return None

# ensure_datasets_dir is now imported from import_utils

# IBGE splits the quarterly slaughter survey across two SIDRA table families:
#
#   * definitive tables 1092 (cattle) / 1093 (hogs) / 1094 (chickens), which
#     carry the consolidated series back to 1997 but lag by one quarter, and
#   * table 6829 "Primeiros Resultados", which publishes the preliminary
#     numbers for the quarter the definitive tables have not reached yet.
#
# Reading only the definitive tables left us a full quarter behind on every
# dashboard that charts these series. We now append the preliminary quarters
# on top of the definitive history: same columns, same JSON shape (6829 keys
# D3C/D4N/MN/V exactly like the definitive tables), flagged so consumers can
# tell the two apart. Definitive rows always win on overlap — when IBGE
# consolidates a quarter it supersedes its own preliminary print, including
# any revision.
PRELIMINARY_URLS = {
    'BR_SLAUGHTER_CHICKEN_MONTHLY': 'https://apisidra.ibge.gov.br/values/t/6829/n1/all/v/284,285/p/all/c12716/allxt/c79/41109',
    'BR_SLAUGHTER_CATTLE_MONTHLY': 'https://apisidra.ibge.gov.br/values/t/6829/n1/all/v/284,285/p/all/c12716/allxt/c79/41107',
    'BR_SLAUGHTER_HOG_MONTHLY': 'https://apisidra.ibge.gov.br/values/t/6829/n1/all/v/284,285/p/all/c12716/allxt/c79/41108',
}


def merge_preliminary(definitive_df, preliminary_df):
    """
    Append preliminary months that the definitive table has not published yet.

    Rows are matched on Date, so a preliminary quarter silently disappears
    from the output the moment IBGE consolidates it — no manual cleanup, and
    no risk of a stale preliminary value shadowing a revised definitive one.
    """
    if definitive_df is None or definitive_df.empty:
        return definitive_df

    definitive_df = definitive_df.copy()
    definitive_df['Preliminary'] = False

    if preliminary_df is None or preliminary_df.empty:
        return definitive_df

    known_dates = set(pd.to_datetime(definitive_df['Date']))
    extra = preliminary_df[~pd.to_datetime(preliminary_df['Date']).isin(known_dates)].copy()
    if extra.empty:
        return definitive_df

    extra['Preliminary'] = True
    merged = pd.concat([definitive_df, extra], ignore_index=True)
    merged = merged.sort_values('Date').reset_index(drop=True)
    print(f"  appended {len(extra)} preliminary month(s) through "
          f"{pd.to_datetime(extra['Date']).max():%Y-%m}")
    return merged


def save_data(df, filename):
    """
    Save the processed data to CSV file
    """
    try:
        # Get the datasets directory
        datasets_dir = ensure_datasets_dir()
        
        # Save data
        file_path = datasets_dir / f'{filename}.csv'
        df.to_csv(file_path, index=False, encoding='utf-8')
        print(f"Saved {filename} data to {file_path}")
        
    except Exception as e:
        print(f"Error saving data: {str(e)}")

def main():
    """
    Main function to run the extractor
    """
    with track_run("br_slaughter_ibge") as stats:
        print("Starting Brazilian slaughter data extraction...")

        urls = {
            'BR_SLAUGHTER_CHICKEN_MONTHLY': 'https://apisidra.ibge.gov.br/values/t/1094/n1/all/v/284,285/p/all/c12716/allxt/c12529/118225',
            'BR_SLAUGHTER_CATTLE_MONTHLY': 'https://apisidra.ibge.gov.br/values/t/1092/n1/all/v/284,285/p/all/c12716/allxt/c18/992/c12529/118225',
            'BR_SLAUGHTER_HOG_MONTHLY': 'https://apisidra.ibge.gov.br/values/t/1093/n1/all/v/284,285/p/all/c12716/allxt/c12529/118225'
        }

        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as executor:
            future_to_url = {executor.submit(fetch_slaughter_data, url): (filename, url)
                             for filename, url in urls.items()}

            for future in concurrent.futures.as_completed(future_to_url):
                filename, url = future_to_url[future]
                try:
                    df = future.result()
                    if df is None:
                        print(f"Failed to fetch {filename} data")
                        continue

                    # Extend the consolidated history with IBGE's preliminary
                    # quarter. A failure here is non-fatal: we would rather
                    # publish the definitive series one quarter short than
                    # fail the whole extractor.
                    prelim = None
                    prelim_url = PRELIMINARY_URLS.get(filename)
                    if prelim_url:
                        try:
                            prelim = fetch_slaughter_data(prelim_url)
                        except Exception as e:
                            print(f"Preliminary fetch failed for {filename}: {e}")
                    df = merge_preliminary(df, prelim)

                    save_data(df, filename)

                    # Wide → long: emit Heads + Kilograms as two metrics.
                    long_records = []
                    for metric in ["Heads", "Kilograms"]:
                        if metric not in df.columns:
                            continue
                        chunk = df[["Date", metric]].copy()
                        chunk["value"] = pd.to_numeric(chunk[metric], errors="coerce")
                        chunk["dims"] = [{"metric": metric}] * len(chunk)
                        chunk["date"] = pd.to_datetime(chunk["Date"]).dt.date
                        long_records.append(chunk[["date", "value", "dims"]])
                    if long_records:
                        long = pd.concat(long_records, ignore_index=True).dropna(subset=["value"])
                        if not long.empty:
                            result = record_series(long, series_id=filename, run_id=stats["run_id"])
                            stats["rows_written"] += result.rows_written
                            stats["rows_added"] += result.rows_added
                            stats["rows_revised"] += result.rows_revised
                except Exception as e:
                    print(f"Error processing {filename}: {str(e)}")

        print("Data extraction completed successfully")


def run():
    return main()


if __name__ == "__main__":
    main()

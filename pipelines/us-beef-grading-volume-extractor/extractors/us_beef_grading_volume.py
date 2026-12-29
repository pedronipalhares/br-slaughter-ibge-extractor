import pandas as pd
import requests
import ssl
import urllib3
import warnings
import logging
import os
import sys
from pathlib import Path
from urllib3.util.ssl_ import create_urllib3_context
from import_utils import ensure_datasets_dir, save_dataset

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from offline_io import track_run, record_series  # noqa: E402
OFFLINE_ENABLED = True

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


def get_beef_grading_data():
    """
    Fetch beef grading data from USDA Market News (Report 2817)
    """
    headers = {
        'accept': '*/*',
        'accept-language': 'pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7',
        'content-type': 'application/json',
        'priority': 'u=1, i',
        'referer': 'https://mymarketnews.ams.usda.gov/viewReport/2817',
        'sec-ch-ua': '"Not/A)Brand";v="8", "Chromium";v="126", "Google Chrome";v="126"',
        'sec-ch-ua-mobile': '?0',
        'sec-ch-ua-platform': '"Windows"',
        'sec-fetch-dest': 'empty',
        'sec-fetch-mode': 'cors',
        'sec-fetch-site': 'same-origin',
        'user-agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36',
        'x-requested-with': 'XMLHttpRequest',
    }

    try:
        session = requests.Session()
        session.mount('https://', TLSAdapter())

        response = session.get(
            'https://mymarketnews.ams.usda.gov/get_latest_release/2817',
            headers=headers,
            verify=True
        )

        if response.status_code != 200:
            print(f"Error fetching report link: {response.status_code}")
            return None

        link = 'https://mymarketnews.ams.usda.gov' + response.text.split('href=')[1].split('\\u0022')[1].replace('\\','')

        response = session.get(
            link,
            headers=headers,
            verify=True
        )

        if response.status_code != 200:
            print(f"Error fetching report data: {response.status_code}")
            return None

        temp_file = 'temp_beef_grading.txt'
        with open(temp_file, "w") as text_file:
            text_file.write(response.text)

        gradings = pd.read_csv(temp_file)

        os.remove(temp_file)

        return gradings

    except Exception as e:
        print(f"Error in get_beef_grading_data: {str(e)}")
        return None


def main():
    with track_run("us_beef_grading_volume") as stats:
        print("Starting US beef grading volume data extraction...")

        gradings_df = get_beef_grading_data()
        if gradings_df is None:
            print("Failed to fetch beef grading data")
            return

        datasets_dir = ensure_datasets_dir()
        save_dataset(gradings_df, 'US_CATTLE_GRADING.csv', index=False)
        print(f"Saved beef grading data to {datasets_dir / 'US_CATTLE_GRADING.csv'}")

        # Wide → long; first column is date (name varies, may include trailing spaces).
        df = gradings_df.copy()
        date_col = df.columns[0]
        df = df.rename(columns={date_col: "Date"})
        df["Date"] = pd.to_datetime(df["Date"], errors="coerce")
        df = df.dropna(subset=["Date"])
        value_cols = [c for c in df.columns if c != "Date"]
        if value_cols:
            long = df.melt(id_vars=["Date"], value_vars=value_cols, var_name="metric", value_name="value")
            # Values may be percentages like "2.86%" — strip % and coerce.
            long["value"] = pd.to_numeric(
                long["value"].astype(str).str.replace("%", "", regex=False).str.replace(",", "", regex=False),
                errors="coerce",
            )
            long = long.dropna(subset=["value"])
            long["dims"] = long["metric"].map(lambda m: {"metric": str(m).strip()})
            long["date"] = long["Date"].dt.date
            long = long[["date", "value", "dims"]]
            if not long.empty:
                result = record_series(long, series_id="US_CATTLE_GRADING", run_id=stats["run_id"])
                stats["rows_written"] += result.rows_written
                stats["rows_added"] += result.rows_added
                stats["rows_revised"] += result.rows_revised
        print("Data extraction completed successfully")


def run():
    return main()


if __name__ == "__main__":
    main()

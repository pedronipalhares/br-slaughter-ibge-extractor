"""
US retail fertilizer prices: USDA AMS state Production Cost Reports (MARS API).

Source: USDA AMS Market News, MyMarketNews MARS API
(https://marsapi.ams.usda.gov/services/v1.2/reports/<slug>), key AMS_API_KEY in
.env, sent as HTTP basic-auth user (same as us_ams_report.py).

Reports (slugs checked against the MARS report list, 2026-10):
    2863  Iowa Production Cost Report (Bi-Weekly)       -- legacy text id NW_GR210
    3195  Illinois Production Cost Report (Bi-weekly)   -- legacy text id GX_GR210

What is in them: bulk retail cash prices, F.O.B. distributor, granular unless
noted, as Ask low / high / average per short ton (fertilizer) or per gallon
(farm diesel, propane, biodiesel). Products vary by state and over time:
anhydrous ammonia, urea 46-0-0, UAN28, UAN32, DAP, MAP, potash, ATS.

History limit: MARS holds the structured price rows only from the 2024-04-15
report onward. Older releases (Iowa from 2020-02, Illinois similar) exist in
MARS as header-only "Non Mars Location" rows; the numbers live in PDF / TXT
files on mymarketnews.ams.usda.gov, which refuses non-browser clients. So this
dataset starts in April 2024.

Output: US_FERTILIZER_RETAIL_PRICES_AMS.csv, long format, one row per
(report date, state, product):
    date            report (week-beginning) date of the bi-weekly survey
    report_end_date last day of the survey week
    published_date  AMS publication timestamp (date part)
    State           IA / IL
    Category        Fertilizer / Fuels
    Product         normalised name (Anhydrous Ammonia, Urea, UAN28, UAN32, DAP, ...)
    Product_Detail  AMS class string as published
    Unit            USD/short ton or USD/gallon
    price_low, price_high, price_avg, price_change   (price_change = vs prior report)

Usage:
    python extractors/us_fertilizer_retail_prices_ams.py --csv-only   # CSV only
    python extractors/us_fertilizer_retail_prices_ams.py              # pipeline entry (CSV + offline_io hook)
"""
import logging
import os
import sys
import time
from datetime import datetime
from pathlib import Path

import pandas as pd
import requests
from dotenv import load_dotenv

from import_utils import save_dataset

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

load_dotenv(Path(__file__).resolve().parent.parent / '.env')

BASE_URL = 'https://marsapi.ams.usda.gov/services/v1.2/reports'
SERIES_ID = 'US_FERTILIZER_RETAIL_PRICES_AMS'
FILENAME = f'{SERIES_ID}.csv'
START_DATE = '01/01/2019'  # earlier than MARS holds; the API returns what exists

REPORTS = {
    '2863': 'IA',
    '3195': 'IL',
}

# AMS class string -> short product name. Unknown classes keep the AMS string.
PRODUCT_MAP = {
    'Anhydrous Ammonia': 'Anhydrous Ammonia',
    'Urea (46-0-0)': 'Urea',
    'Liquid Nitrogen (28-0-0)': 'UAN28',
    'Liquid Nitrogen (32-0-0)': 'UAN32',
    'DAP (Diammonium Phosphate 18-46-0)': 'DAP',
    'MAP (Monoammonium Phosphate 11-52-0)': 'MAP 11-52-0',
    'MAP (Monoammonium Phosphate 11-34-0)': 'MAP 11-34-0',
    'Potash (Red 0-0-60)': 'Potash (Red 0-0-60)',
    'Potash (White 0-0-62)': 'Potash (White 0-0-62)',
    'ATS (Sulfate)': 'ATS',
    'No. 2 Diesel (Farm)': 'Diesel (Farm)',
    'Biodiesel (Farm)': 'Biodiesel (Farm)',
    'Propane': 'Propane',
}

UNIT_MAP = {
    'Dollars Per Ton': 'USD/short ton',
    'Dollars Per Gallon': 'USD/gallon',
}


def _api_key():
    key = os.getenv('AMS_API_KEY')
    if not key:
        raise SystemExit('AMS_API_KEY not set (expected in data-extractors/.env)')
    return key


def fetch_report(slug, key, retries=3):
    """All 'Report Details - Prices' rows for one report slug, full history."""
    end = datetime.now().strftime('%m/%d/%Y')
    url = f'{BASE_URL}/{slug}/Report%20Details%20-%20Prices'
    params = {'q': f'report_begin_date={START_DATE}:{end}'}
    for attempt in range(1, retries + 1):
        try:
            r = requests.get(url, params=params, auth=(key, ''), timeout=120)
            r.raise_for_status()
            js = r.json()
            rows = js.get('results', []) if isinstance(js, dict) else []
            total = (js.get('stats') or {}).get('totalRows') if isinstance(js, dict) else None
            if total is not None and total != len(rows):
                logger.warning(f'{slug}: API reports {total} rows, returned {len(rows)}')
            logger.info(f'{slug}: {len(rows)} price rows')
            return rows
        except Exception as e:  # noqa: BLE001
            logger.warning(f'{slug}: attempt {attempt} failed ({type(e).__name__})')
            if attempt == retries:
                raise
            time.sleep(5 * attempt)


def build_frame(rows_by_state):
    frames = []
    for state, rows in rows_by_state.items():
        if not rows:
            continue
        df = pd.DataFrame(rows)
        out = pd.DataFrame({
            'date': pd.to_datetime(df['report_date'], format='%m/%d/%Y', errors='coerce'),
            'report_end_date': pd.to_datetime(df['report_end_date'], format='%m/%d/%Y', errors='coerce'),
            'published_date': pd.to_datetime(df['published_date'].str[:10], format='%m/%d/%Y', errors='coerce'),
            'State': state,
            'Category': df['commod'],
            'Product': df['class'].map(PRODUCT_MAP).fillna(df['class']),
            'Product_Detail': df['class'],
            'Unit': df['price_unit'].map(UNIT_MAP).fillna(df['price_unit']),
            'price_low': pd.to_numeric(df['price_min'], errors='coerce'),
            'price_high': pd.to_numeric(df['price_max'], errors='coerce'),
            'price_avg': pd.to_numeric(df['price_avg'], errors='coerce'),
            'price_change': pd.to_numeric(df['price_change'], errors='coerce'),
        })
        frames.append(out)
    if not frames:
        raise RuntimeError('No rows returned for any report')
    df = pd.concat(frames, ignore_index=True)
    df = df.dropna(subset=['date', 'price_avg'])
    # A corrected re-release repeats the key; keep the latest publication.
    df = (df.sort_values(['published_date'])
            .drop_duplicates(subset=['date', 'State', 'Product_Detail', 'Unit'], keep='last')
            .sort_values(['date', 'State', 'Category', 'Product'])
            .reset_index(drop=True))
    for c in ('date', 'report_end_date', 'published_date'):
        df[c] = df[c].dt.strftime('%Y-%m-%d')
    unknown = sorted(set(df.loc[df['Product'] == df['Product_Detail'], 'Product']) - set(PRODUCT_MAP.values()))
    if unknown:
        logger.warning(f'New AMS product classes (kept as published): {unknown}')
    return df


def extract():
    key = _api_key()
    rows = {state: fetch_report(slug, key) for slug, state in REPORTS.items()}
    df = build_frame(rows)
    path = save_dataset(df, FILENAME, index=False)
    logger.info(f'Saved {len(df)} rows to {path}; {df["date"].min()} -> {df["date"].max()}')
    return df


def run():
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from offline_io import track_run, record_series  # noqa: E402

    with track_run('us_fertilizer_retail_prices_ams') as stats:
        df = extract()
        db = df.assign(date=pd.to_datetime(df['date']).dt.date, value=df['price_avg'])
        db['dims'] = db.apply(lambda r: {'state': r['State'], 'product': r['Product'],
                                         'unit': r['Unit'], 'metric': 'avg'}, axis=1)
        res = record_series(db[['date', 'value', 'dims']], series_id=SERIES_ID, run_id=stats['run_id'])
        stats['rows_written'] += res.rows_written
        stats['rows_added'] += res.rows_added
        stats['rows_revised'] += res.rows_revised
        return df


if __name__ == '__main__':
    if '--csv-only' in sys.argv:
        extract()
    else:
        run()

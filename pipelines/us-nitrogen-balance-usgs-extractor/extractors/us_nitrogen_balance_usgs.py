"""
US ammonia (fixed nitrogen) balance, annual: USGS.

Sources (both public, no key):
  1. USGS Data Series 140, "Nitrogen (fixed)-ammonia statistics" workbook
     (ds140-nitrogen-2021.xlsx, last modified 2023-01): 1943-2021, metric tons N.
  2. USGS Mineral Commodity Summaries (MCS), nitrogen (fixed)-ammonia sheet,
     https://pubs.usgs.gov/periodicals/mcsYYYY/mcsYYYY-nitrogen.pdf. Each edition
     carries five years of salient statistics (thousand t N); the newest edition
     wins for any year, so recent years carry USGS's latest revision. The latest
     year in each edition is an estimate ("e").
     The narrative's "operated at about NN% of rated capacity" sentence gives a
     utilisation rate for that edition's latest year, and "produced by N
     companies at M plants" the plant count.

USGS does not publish a US ammonia capacity series in machine-readable form
(capacity by plant sits in Minerals Yearbook tables, not reachable from this
host). implied_capacity_kt_n = production / utilisation is an approximation
from a rounded percentage; treat it as indicative.

USDA ERS "Fertilizer Use and Price" (nitrogen consumption, table 1) stops in
2015 and is not pulled; apparent consumption here is the current US N demand
proxy (production + imports - exports +/- stocks, all ammonia-based N).

Output: US_NITROGEN_BALANCE_USGS.csv, one row per year
    date                          YYYY-12-31
    production_kt_n               ammonia production, thousand t N
    imports_kt_n, exports_kt_n    ammonia trade, thousand t N
    stocks_yearend_kt_n           producer stocks
    apparent_consumption_kt_n
    price_fob_gulf_usd_st         ammonia, average FOB Gulf Coast, USD/short ton
                                  (DS140 unit value $/t converted at 1.102311 st/t)
    world_production_kt_n         world ammonia production
    net_import_reliance_pct
    utilization_pct               US plants, % of rated capacity (MCS narrative)
    implied_capacity_kt_n         production / utilization
    plants                        US ammonia plants (MCS narrative)
    status                        final / estimate
    source                        DS140 or MCS<edition>

Usage:
    python extractors/us_nitrogen_balance_usgs.py --csv-only   # CSV only
    python extractors/us_nitrogen_balance_usgs.py              # pipeline entry (CSV + offline_io hook)
"""
import io
import logging
import re
import sys
from datetime import date
from pathlib import Path

import pandas as pd
import pdfplumber
import requests

from import_utils import save_dataset

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

SERIES_ID = 'US_NITROGEN_BALANCE_USGS'
DS140_URL = ('https://d9-wret.s3.us-west-2.amazonaws.com/assets/palladium/production/'
             's3fs-public/media/files/ds140-nitrogen-2021.xlsx')
MCS_URL = 'https://pubs.usgs.gov/periodicals/mcs{y}/mcs{y}-nitrogen.pdf'
MCS_FIRST = 2022
HEADERS = {'User-Agent': 'Mozilla/5.0 (data-extractors; USGS nitrogen statistics)'}
ST_PER_T = 1.102311

DS140_COLS = {
    'Production': 'production_kt_n',
    'Imports': 'imports_kt_n',
    'Exports': 'exports_kt_n',
    'Stocks': 'stocks_yearend_kt_n',
    'Apparent consumption': 'apparent_consumption_kt_n',
    'Unit value ($/t)': 'unit_value_usd_t',
    'World production': 'world_production_kt_n',
}

MCS_ROWS = {
    'Production': 'production_kt_n',
    'Imports for consumption': 'imports_kt_n',
    'Exports': 'exports_kt_n',
    'Consumption, apparent': 'apparent_consumption_kt_n',
    'Stocks, producer, yearend': 'stocks_yearend_kt_n',
    'Price, average, free on board Gulf Coast': 'price_fob_gulf_usd_st',
    'Net import reliance': 'net_import_reliance_pct',
}

VALUE_COLS = ['production_kt_n', 'imports_kt_n', 'exports_kt_n', 'stocks_yearend_kt_n',
              'apparent_consumption_kt_n', 'price_fob_gulf_usd_st', 'world_production_kt_n',
              'net_import_reliance_pct', 'utilization_pct', 'implied_capacity_kt_n', 'plants']


def _download(url):
    r = requests.get(url, headers=HEADERS, timeout=120)
    r.raise_for_status()
    return r.content


def _num(tok):
    tok = tok.replace(',', '').strip()
    if tok in ('NA', 'W', '—', '-', '(5)', 'XX'):
        return None
    m = re.match(r'^[<>]?(-?\d+(?:\.\d+)?)', tok)
    return float(m.group(1)) if m else None


def ds140():
    raw = pd.read_excel(io.BytesIO(_download(DS140_URL)), header=None)
    hdr = raw.index[raw[0].astype(str).str.strip() == 'Year'][0]
    df = raw.iloc[hdr + 1:].copy()
    df.columns = [str(c).strip() for c in raw.iloc[hdr]]
    df = df[pd.to_numeric(df['Year'], errors='coerce').notna()].copy()
    out = pd.DataFrame({'year': df['Year'].astype(int)})
    for src, dst in DS140_COLS.items():
        out[dst] = pd.to_numeric(df[src], errors='coerce').values
    for c in [c for c in out.columns if c.endswith('_kt_n')]:
        out[c] = out[c] / 1000.0
    out['price_fob_gulf_usd_st'] = (out.pop('unit_value_usd_t') / ST_PER_T).round(0)
    out['status'] = 'final'
    out['source'] = 'DS140'
    logger.info(f'DS140: {out.year.min()}-{out.year.max()} ({len(out)} years)')
    return out


def parse_mcs(pdf_bytes, edition):
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        text = '\n'.join((p.extract_text() or '') for p in pdf.pages)
    lines = text.splitlines()
    hdr = next(l for l in lines if l.startswith('Salient Statistics'))
    year_toks = re.findall(r'(\d{4})(e?)', hdr)
    years = [int(y) for y, _ in year_toks]
    est = {int(y) for y, e in year_toks if e}
    rec = {y: {'year': y} for y in years}
    value_tok = re.compile(r'^[<>]?[\d,]+(\.\d+)?$|^NA$|^W$')

    def row_values(line, label):
        toks = line[len(label):].split()
        return [_num(t) for t in toks if value_tok.match(t)][-len(years):]

    for label, col in MCS_ROWS.items():
        # Case-insensitive ("Gulf Coast" vs "gulf coast" across editions), and the
        # line must carry one value per year so wrapped narrative text is skipped.
        line = next((l for l in lines if l.lower().startswith(label.lower())
                     and len(row_values(l, label)) == len(years)), None)
        if line is None:
            logger.warning(f'MCS{edition}: no "{label}" row with {len(years)} values')
            continue
        vals = row_values(line, label)
        for y, v in zip(years, vals):
            rec[y][col] = v
    latest = max(years)
    m = re.search(r'operated at (?:about |approximately )?(\d+)% of (?:their )?rated capacity', text.replace('\n', ' '))
    if m:
        rec[latest]['utilization_pct'] = float(m.group(1))
    m = re.search(r'produced by (\d+) companies at (\d+) plants', text.replace('\n', ' '))
    if m:
        rec[latest]['plants'] = float(m.group(2))
    m = re.search(r'World total \(rounded\)\s+([\d,]+)\s+([\d,]+)', text)
    if m:
        rec[latest - 1]['world_production_kt_n'] = _num(m.group(1))
        rec[latest]['world_production_kt_n'] = _num(m.group(2))
    out = pd.DataFrame(rec.values())
    out['status'] = ['estimate' if y in est else 'final' for y in out['year']]
    out['source'] = f'MCS{edition}'
    logger.info(f'MCS{edition}: {min(years)}-{latest}')
    return out


def mcs_all():
    frames = []
    for ed in range(MCS_FIRST, date.today().year + 2):
        try:
            frames.append(parse_mcs(_download(MCS_URL.format(y=ed)), ed))
        except requests.HTTPError:
            logger.info(f'MCS{ed}: not published')
        except Exception as e:  # noqa: BLE001
            logger.warning(f'MCS{ed}: parse failed ({e})')
    return frames


def build():
    base = ds140()
    editions = mcs_all()
    if not editions:
        raise RuntimeError('No MCS edition parsed')
    df = base.set_index('year')
    for ed in editions:  # oldest -> newest, so the newest edition wins
        e = ed.set_index('year')
        for y in e.index:
            if y not in df.index:
                df.loc[y] = pd.Series(dtype=object)
            for c in e.columns:
                v = e.at[y, c]
                if c in ('status', 'source') or pd.notna(v):
                    df.at[y, c] = v
    df = df.sort_index()
    for c in VALUE_COLS:
        if c not in df.columns:
            df[c] = float('nan')
        df[c] = pd.to_numeric(df[c], errors='coerce').astype(float)
    df['implied_capacity_kt_n'] = (df['production_kt_n'] / (df['utilization_pct'] / 100)).round(0)
    df = df.reset_index().rename(columns={'index': 'year'})
    df.insert(0, 'date', df.pop('year').astype(int).astype(str) + '-12-31')
    return df[['date'] + VALUE_COLS + ['status', 'source']]


def extract():
    df = build()
    path = save_dataset(df, f'{SERIES_ID}.csv', index=False)
    logger.info(f'Saved {len(df)} rows to {path}; {df["date"].min()} -> {df["date"].max()}')
    return df


def run():
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from offline_io import track_run, record_series  # noqa: E402

    with track_run('us_nitrogen_balance_usgs') as stats:
        df = extract()
        long = df.melt(id_vars=['date', 'status'], value_vars=VALUE_COLS, var_name='measure').dropna(subset=['value'])
        long['date'] = pd.to_datetime(long['date']).dt.date
        long['dims'] = long.apply(lambda r: {'measure': r['measure'], 'status': r['status']}, axis=1)
        res = record_series(long[['date', 'value', 'dims']], series_id=SERIES_ID, run_id=stats['run_id'])
        stats['rows_written'] += res.rows_written
        stats['rows_added'] += res.rows_added
        stats['rows_revised'] += res.rows_revised
        return df


if __name__ == '__main__':
    if '--csv-only' in sys.argv:
        extract()
    else:
        run()

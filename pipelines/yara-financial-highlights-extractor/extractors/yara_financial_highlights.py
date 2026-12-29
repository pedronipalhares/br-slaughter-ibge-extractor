"""Reported quarterly Yara financials and operating data from its public XLSX.

Discover the workbook on Yara's results page; use its historical/restated figures.
Missing cells stay missing (a dash is NOT zero). No forecasts or PDF inference.
Output: YARA_FINANCIAL_HIGHLIGHTS.csv, long format, units per observation.
"""
from import_utils import save_dataset

import io
import re
from urllib.parse import urljoin, urlparse

import numpy as np
import pandas as pd
import requests
from bs4 import BeautifulSoup

PAGE = "https://www.yara.com/investor-relations/latest-quarterly-report/"
OUTPUT = "YARA_FINANCIAL_HIGHLIGHTS.csv"


def clean(value):
    return re.sub(r"\s+", " ", str(value)).strip()


def discover_workbook(html):
    links = []
    for a in BeautifulSoup(html, "html.parser").find_all("a", href=True):
        url = urljoin(PAGE, a['href'])
        if urlparse(url).hostname == 'www.yara.com' and urlparse(url).path.endswith('.xlsx') and 'financial-highlights' in url.lower():
            links.append(url)
    if len(set(links)) != 1:
        raise ValueError(f"Expected one financial highlights workbook, found {len(set(links))}")
    return links[0]


def parse_workbook(content, source_url):
    book = pd.ExcelFile(io.BytesIO(content))
    rows = []
    # Labels, rather than fixed row/column numbers, survive inserted rows.
    frame = pd.read_excel(book, sheet_name='Financial highlights', header=None)
    header = next((i for i, row in frame.iterrows() if sum(bool(re.fullmatch(r'[1-4]Q 20\d{2}', clean(v))) for v in row) >= 4), None)
    if header is None:
        raise ValueError('Quarter header not found')
    periods = {}
    for col, val in frame.loc[header].items():
        match = re.fullmatch(r'([1-4])Q (20\d{2})', clean(val))
        if match:
            q, y = map(int, match.groups())
            periods[col] = pd.Period(f'{y}Q{q}').end_time.normalize()
    context = 'financial'
    metric = None
    direct = {
        'Revenue and other income': ('revenue_other_income', 'USD million'),
        'Operating Income': ('operating_income', 'USD million'),
        'EBITDA excl. special items': ('ebitda_adjusted', 'USD million'),
        'EBITDA': ('ebitda_reported', 'USD million'),
        'Net Income': ('net_income', 'USD million'),
        'Net cash provided by operating activities': ('operating_cash_flow', 'USD million'),
        'Net debt/EBITDA excl. special items (last 12 months) ratio': ('leverage', 'x'),
        'ROIC (12-month rolling average)': ('roic', 'fraction'),
        'Realized European Nitrate price': ('realized_nitrate_price', 'USD/t'),
        'Global weighted average gas cost': ('gas_global', 'USD/MMBtu'),
        'European weighted average gas cost': ('gas_europe', 'USD/MMBtu'),
    }
    for _, row in frame.iloc[header+1:].iterrows():
        label = next((clean(row[c]) for c in range(min(periods)) if pd.notna(row[c])), '')
        if not label:
            continue
        if label.startswith('Production volumes'):
            context = 'production'; metric = None; continue
        if label.startswith('Ammonia trade (kt)'):
            context = 'trade'; metric = None; continue
        if label.startswith('Fertilizer deliveries (kt)'):
            context = 'deliveries'; metric = None; continue
        if label.startswith('Industrial Solutions deliveries'):
            context = 'industrial'; metric = None; continue
        if label == 'Price' or label.startswith("Yara's energy cost"):
            context = 'other'; metric = None; continue
        # Footnote numbers are attached to labels in several vintages.
        normalized = re.sub(r'\s*[\d,]+\)?$', '', label).strip()
        segment = 'Group'
        match = direct.get(normalized)
        if match:
            metric, unit = match
        elif label.startswith('of which') and context == 'financial' and metric in {'operating_income', 'ebitda_adjusted', 'ebitda_reported'}:
            segment = label.removeprefix('of which').strip()
        elif context in {'production', 'deliveries', 'trade', 'industrial'}:
            metric = {'production':'production', 'deliveries':'fertilizer_deliveries', 'trade':'ammonia_trade', 'industrial':'industrial_deliveries'}[context]
            segment = re.sub(r'\s*\d+\)$', '', label).strip().removeprefix('of which').strip()
            unit = 'kt'
        else:
            metric = None
            continue
        for col, date in periods.items():
            value = pd.to_numeric(row[col], errors='coerce')
            if pd.notna(value) and np.isfinite(value):
                rows.append(dict(Date=date, Metric=metric, Segment=segment, Unit=unit, Value=float(value),
                                 Source_URL=source_url, Source_Sheet='Financial highlights', Source_Label=label))
    # Capex is an actual cash outflow; expose positive spending for CFO - capex.
    cf = pd.read_excel(book, sheet_name='CF', header=None)
    cf_header = next(i for i,row in cf.iterrows() if any(re.fullmatch(r'[1-4]Q 20\d{2}',clean(v)) for v in row))
    for _, row in cf.iterrows():
        if clean(row.iloc[0]) == 'Purchase of property, plant and equipment':
            for col,val in cf.loc[cf_header].items():
                m = re.fullmatch(r'([1-4])Q (20\d{2})', clean(val))
                v = pd.to_numeric(row[col],errors='coerce')
                if m and pd.notna(v):
                    q,y=map(int,m.groups())
                    rows.append(dict(Date=pd.Period(f'{y}Q{q}').end_time.normalize(), Metric='capex', Segment='Group',
                                     Unit='USD million', Value=-float(v), Source_URL=source_url, Source_Sheet='CF', Source_Label=clean(row.iloc[0])))
    result = pd.DataFrame(rows).sort_values(['Date','Metric','Segment']).reset_index(drop=True)
    validate(result)
    return result


def validate(frame):
    if frame.empty or frame.duplicated(['Date','Metric','Segment']).any():
        raise ValueError('Empty output or duplicate quarter/metric/segment')
    required = ['ebitda_adjusted','revenue_other_income','operating_cash_flow','gas_europe','gas_global','capex']
    latest = frame.Date.max()
    for metric in required:
        sub = frame[(frame.Metric == metric) & (frame.Segment == 'Group')]
        if len(sub) < 8 or latest not in set(sub.Date):
            raise ValueError(f'Missing latest value or insufficient history: {metric}')
    if latest > pd.Timestamp.today().normalize() or (pd.Timestamp.today().normalize()-latest).days > 180:
        raise ValueError('Future or stale reporting period')
    for metric in ['gas_europe','gas_global','fertilizer_deliveries','production','capex']:
        if (frame.loc[frame.Metric == metric,'Value'] < 0).any():
            raise ValueError(f'Negative physical/cost observation: {metric}')


def run():
    session = requests.Session()
    session.headers['User-Agent'] = 'Mozilla/5.0 (Yara public investor data research)'
    response = session.get(PAGE, timeout=45); response.raise_for_status()
    url = discover_workbook(response.text)
    response = session.get(url, timeout=60); response.raise_for_status()
    return parse_workbook(response.content, url)


if __name__ == '__main__':
    data = run()
    save_dataset(data, OUTPUT)
    print(f'{OUTPUT}: {len(data)} rows, {data.Date.min().date()} to {data.Date.max().date()}')

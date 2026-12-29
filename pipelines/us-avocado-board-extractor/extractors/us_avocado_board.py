"""Public HAB snapshots with separate actual observations and forecast vintages."""
from __future__ import annotations

import re
import pandas as pd
from bs4 import BeautifulSoup
from import_utils import _ensure_utils_import
from produce_sources.common import get, publish

URL = 'https://hassavocadoboard.com/'


def parse_hab(html, as_of=None):
    supply, retail = [], []
    as_of = as_of or pd.Timestamp.today().strftime('%Y-%m-%d')
    for box in BeautifulSoup(html,'html.parser').select('.statbox'):
        heading, value, date = box.select_one('.heading'), box.select_one('.title'), box.select_one('.date')
        if not heading or not value or not date:
            continue
        label = heading.get_text(' ',strip=True)
        label = re.sub(r'\s*\([^)]*\)', '', label).strip()
        if label not in {'Last Week Actual','Current Week Projection','Next Week Projection','YTD Unit Sales','YTD Dollar Sales'}:
            continue
        amount = re.sub(r'[^0-9.]','',value.get_text())
        match = re.search(r'([A-Z][a-z]+ \d{1,2}, \d{4})',date.get_text(' ',strip=True))
        if not amount or not match:
            continue
        metric = label.upper().replace(' ','_')
        forecast = 'PROJECTION' in metric
        record = {'DATE':pd.to_datetime(match.group(1)).strftime('%Y-%m-%d'),
                  'METRIC':metric,'VALUE':float(amount),
                  'UNIT':'USD' if 'DOLLAR' in metric else 'UNITS' if 'UNIT_SALES' in metric else 'LB',
                  'OBSERVED_ON':as_of,'FORECAST_VINTAGE':as_of if forecast else '',
                  'IS_FORECAST':forecast,'SOURCE':URL}
        (retail if metric.startswith('YTD') else supply).append(record)
    return pd.DataFrame(supply), pd.DataFrame(retail)


def run():
    supply, retail = parse_hab(get(URL).text)
    if supply.empty or retail.empty:
        raise RuntimeError('HAB public snapshot format changed')
    a = publish(supply,'US_AVOCADO_BOARD_SUPPLY_WEEKLY',keys=['DATE','METRIC','FORECAST_VINTAGE'],numeric=['VALUE'],allow_future=True,
                source=URL,note='Public headline supply snapshot. Actuals have a stable key; forecast vintages are observations of the website, not claimed original issue dates. No detailed inventory access.')
    b = publish(retail,'US_AVOCADO_BOARD_RETAIL_YTD',keys=['DATE','METRIC'],numeric=['VALUE'],source=URL,
                note='Public YTD retail units and dollars; not weekly scanner sales. Detailed POS history needs HAB account access.')
    return a,b

if __name__ == '__main__':
    run()

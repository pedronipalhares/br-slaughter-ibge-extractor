"""PROCON-SP Cesta Básica monthly retail price bulletins (São Paulo capital)."""
import io
import re
import ssl
import sys
import logging
import urllib3
from datetime import datetime
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed

import pandas as pd
import requests
import pdfplumber
from requests.adapters import HTTPAdapter

from import_utils import save_dataset, ensure_datasets_dir

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# Offline compatibility.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from offline_io import track_run, record_series  # noqa: E402
OFFLINE_ENABLED = True


class TLSAdapter(HTTPAdapter):
    def init_poolmanager(self, *args, **kwargs):
        ctx = ssl.create_default_context()
        ctx.check_hostname=True
        ctx.verify_mode = ssl.CERT_REQUIRED
        kwargs['ssl_context'] = ctx
        return super().init_poolmanager(*args, **kwargs)


FILENAME = 'BR_PROCON_SP_Retail_Prices.csv'
INDEX_URL = 'https://www.procon.sp.gov.br/pesquisas/'
BASE = 'https://www.procon.sp.gov.br'

ITEMS = {
    # Meat / meat-adjacent
    'Carne de Primeira':         ('Beef',      'kg'),
    'Carne de Segunda sem Osso': ('Beef',      'kg'),
    'Frango Resfriado Inteiro':  ('Chicken',   'kg'),
    'Salsicha Avulsa':           ('Processed', 'kg'),
    'Linguiça Fresca':           ('Pork',      'kg'),
    'Presunto Fatiado':          ('Processed', 'kg'),
    # Grains / pasta / bakery (MDIA3)
    'Farinha de Trigo':          ('Grains',    'kg'),
    'Macarrão':                  ('Grains',    'kg'),
    'Biscoito':                  ('Grains',    'kg'),
    'Pão Francês':               ('Bakery',    'kg'),
    'Pão de Forma':              ('Bakery',    'kg'),
    # Rice / beans / sugar / coffee (CAML3)
    'Arroz':                     ('Grains',    'kg'),
    'Feijão':                    ('Pulses',    'kg'),
    'Açúcar':                    ('Sugar',     'kg'),
    'Café':                      ('Beverages', 'kg'),
    # Fats / oils
    'Óleo de Soja':              ('Oils',      'L'),
    'Margarina':                 ('Dairy',     'kg'),
    # Dairy / eggs
    'Leite':                     ('Dairy',     'L'),
    'Queijo':                    ('Dairy',     'kg'),
    'Ovos':                      ('Eggs',      'dz'),
}

MONTHS_PT = {
    'janeiro': 1, 'fevereiro': 2, 'março': 3, 'marco': 3, 'abril': 4,
    'maio': 5, 'junho': 6, 'julho': 7, 'agosto': 8, 'setembro': 9,
    'outubro': 10, 'novembro': 11, 'dezembro': 12,
}


def _session():
    s = requests.Session()
    s.mount('https://', TLSAdapter())
    s.mount('http://', TLSAdapter())
    s.headers.update({'User-Agent': 'Mozilla/5.0'})
    return s


def _discover_pdfs(session):
    """Scrape the Pesquisas index for Cesta Básica PDF URLs. The page lazy-loads some year
    tabs, so we also scan the year archive pages for additional bulletin URLs."""
    pat = re.compile(r'(/CB[_-]|/Cesta|CB_mensal|CB-Mensal|CB-mensal|CB_Mensal|CBjaneiro|CBfev|CBmarco|CBmar|CBabr|CBmaio|CBjunho|CBjulho|CBago|CBsetembro|CBsetem|CBout|CBoutubro|CBnov|CBdez|cesta_)', re.I)
    # only reject pure annual compilations — keep "com-anual"/"com-comparativo-anual" monthlies
    anual_only = re.compile(r'(cb[_-]?anual|cbanual|cesta_anual|[_-]anual[_-]?\d{2,4})', re.I)

    def _fetch_urls(url):
        try:
            r = session.get(url, timeout=60, verify=True)
            r.raise_for_status()
            return set(re.findall(r'href=["\'](https?://[^"\']+\.pdf)["\']', r.text, flags=re.I))
        except Exception as e:
            logger.warning(f"Index fetch failed {url}: {e}")
            return set()

    urls = _fetch_urls(INDEX_URL)
    # additionally scan archive pages; PROCON-SP rotated URL schemes a few times
    extra_pages = [
        'https://www.procon.sp.gov.br/pesquisas/pesquisas-anteriores/',
        'https://www.procon.sp.gov.br/category/pesquisas/',
    ]
    for u in extra_pages:
        urls |= _fetch_urls(u)

    cb = sorted(u for u in urls if pat.search(u) and not anual_only.search(u))
    logger.info(f"Discovered {len(cb)} candidate Cesta Básica PDFs")
    return cb


def _infer_month(url, pdf_text):
    """Try the PDF first page text, then the URL, to infer (year, month)."""
    # look in text: "FEVEREIRO/26" or "fevereiro de 2026"
    t = pdf_text.lower()
    m = re.search(r'(janeiro|fevereiro|mar[cç]o|abril|maio|junho|julho|agosto|setembro|outubro|novembro|dezembro)[\s/]+(?:de\s+)?(\d{2,4})', t)
    if m:
        mo = MONTHS_PT[m.group(1).replace('ç', 'c')]
        yr = int(m.group(2)); yr = 2000 + yr if yr < 100 else yr
        return yr, mo
    # fall back to URL
    u = url.lower()
    m = re.search(r'cb[_-]?(\d{2})[_-](\d{4})', u)  # CB_02_2026
    if m:
        return int(m.group(2)), int(m.group(1))
    for name, num in MONTHS_PT.items():
        if name in u:
            ym = re.search(r'(20\d{2}|\b\d{2}\b)', u)
            if ym:
                y = int(ym.group(1)); y = 2000 + y if y < 100 else y
                return y, num
    return None, None


def _download(session, url):
    r = session.get(url, timeout=90, verify=True)
    r.raise_for_status()
    return r.content


_NUM = r'(-?\d{1,3}(?:\.\d{3})*,\d{2}|-?\d+,\d{2})'


def _to_float(s):
    return float(s.replace('.', '').replace(',', '.'))


def _parse_pdf(content, url):
    """Return list of dicts for tracked items in the monthly bulletin."""
    rows = []
    with pdfplumber.open(io.BytesIO(content)) as pdf:
        full_text = '\n'.join((p.extract_text() or '') for p in pdf.pages)
    year, month = _infer_month(url, full_text)
    if not year:
        logger.warning(f"Could not infer month for {url}")
        return rows, None
    survey_date = pd.Timestamp(year=year, month=month, day=1)
    # Find the monthly product table ("Variação Mensal..." section). We scan all text
    # for product-name followed by current-month price. Lines in the monthly table look like:
    #   "Carne de Primeira (kg) 47,91 49,40 3,11%"
    # The *second* numeric value is the current month's avg price.
    for item, (cat, unit) in ITEMS.items():
        # tolerate spacing and "R$" prefix; capture two numbers then a percent
        pat = re.compile(
            re.escape(item) + r'[^\n]*?(?:R\$\s*)?' + _NUM + r'\s+(?:R\$\s*)?' + _NUM + r'\s+(-?\d+(?:,\d+)?)\s*%',
            re.I
        )
        m = pat.search(full_text)
        if not m:
            continue
        prev_price = _to_float(m.group(1))
        cur_price = _to_float(m.group(2))
        pct = float(m.group(3).replace(',', '.'))
        rows.append({
            'survey_date': survey_date,
            'item': item,
            'item_category': cat,
            'price_brl_min': None,
            'price_brl_max': None,
            'price_brl_avg': cur_price,
            'price_brl_prev_month': prev_price,
            'mom_pct': pct,
            'unit': unit,
            'n_chains_surveyed': None,
            'city': 'São Paulo',
            'source_bulletin_url': url,
        })
    return rows, survey_date


def _fetch_one(session, url):
    try:
        c = _download(session, url)
        rows, dt = _parse_pdf(c, url)
        logger.info(f"{url.split('/')[-1]}: parsed {len(rows)} rows (date={dt})")
        return rows
    except Exception as e:
        logger.warning(f"Failed {url}: {e}")
        return []


def extract():
    ensure_datasets_dir()
    s = _session()
    urls = _discover_pdfs(s)
    if not urls:
        raise RuntimeError("No Cesta Básica PDFs discovered; PROCON-SP site structure may have changed.")
    all_rows = []
    with ThreadPoolExecutor(max_workers=6) as ex:
        futures = [ex.submit(_fetch_one, s, u) for u in urls]
        for f in as_completed(futures):
            all_rows.extend(f.result())
    if not all_rows:
        raise RuntimeError("No rows parsed from any bulletin.")
    df = pd.DataFrame(all_rows)
    df = df.drop_duplicates(subset=['survey_date', 'item']).sort_values(['survey_date', 'item']).reset_index(drop=True)
    df['last_updated'] = datetime.utcnow().isoformat()
    out = df[['survey_date', 'item', 'item_category',
              'price_brl_min', 'price_brl_max', 'price_brl_avg',
              'price_brl_prev_month', 'mom_pct',
              'unit', 'n_chains_surveyed', 'city',
              'source_bulletin_url', 'last_updated']]
    path = save_dataset(out, FILENAME, index=False)
    logger.info(f"Saved {len(out)} rows to {path}")
    logger.info(f"Date range {out['survey_date'].min()} to {out['survey_date'].max()} | items: {out['item'].nunique()}")
    return out


def run():
    t0 = datetime.now()
    with track_run("br_procon_sp_retail_prices") as stats:
        df = extract()

        # Compatibility conversion: write one row per (survey_date, item, metric) with
        # dims.{item, item_category, unit, city, metric}. The numeric fields
        # (avg/min/max/prev_month/mom_pct) are melted into the metric axis.
        metric_cols = ["price_brl_avg", "price_brl_min", "price_brl_max",
                       "price_brl_prev_month", "mom_pct"]
        available = [c for c in metric_cols if c in df.columns]
        long = (
            df.melt(
                id_vars=["survey_date", "item", "item_category", "unit", "city"],
                value_vars=available,
                var_name="metric",
                value_name="value",
            )
            .dropna(subset=["value"])
        )
        long = long.assign(
            date=pd.to_datetime(long["survey_date"]).dt.date,
            dims=long.apply(
                lambda r: {
                    "item": r["item"],
                    "item_category": r["item_category"],
                    "unit": r["unit"],
                    "city": r["city"],
                    "metric": r["metric"],
                },
                axis=1,
            ),
        )[["date", "value", "dims"]]
        result = record_series(
            long, series_id="BR_PROCON_SP_RETAIL_PRICES",
            run_id=stats["run_id"],
        )
        stats["rows_written"] += result.rows_written
        stats["rows_added"]   += result.rows_added
        stats["rows_revised"] += result.rows_revised
        logger.info(
            f"Compatibility hook: processed {result.rows_written}, added {result.rows_added}, "
            f"revised {result.rows_revised}"
        )

    logger.info(f"Done in {(datetime.now()-t0).total_seconds():.1f}s")
    return df


if __name__ == '__main__':
    run()

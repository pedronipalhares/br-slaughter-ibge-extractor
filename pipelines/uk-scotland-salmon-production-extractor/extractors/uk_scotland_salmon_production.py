"""
Extractor for Scotland's annual Atlantic salmon production and smolt input
(Scottish Government Marine Directorate, Scottish Fish Farm Production Survey).

Source: the survey's supplementary tables (xlsx), published each autumn for the
previous year on
    https://www.gov.scot/publications/scottish-fish-farm-production-survey-<YEAR>/documents/
The extractor tries the last few survey years, takes the newest workbook it
finds, and locates the tables by title, not by sheet number (numbering has
changed between editions):
    "Annual production of Atlantic salmon"                (Table 24 in 2024: 1979-)
    "Actual and projected smolt production and smolts put to sea" (Table 19: 1987-)
The workbook carries the full history, so one edition is enough.

Output (date = 31 December):
    UK_SCOTLAND_SALMON_PRODUCTION_ANNUAL.csv
        date, year
        production_t              Atlantic salmon production, tonnes (the survey's
                                  headline figure; weight basis not stated in the tables)
        smolts_put_to_sea_mn      actual smolts put to sea, million fish
        smolts_produced_mn        smolts produced in Scottish hatcheries, million fish
        smolts_produced_est_mn    previous survey's estimate of smolts to be produced

Publication lag: ~10 months (2024 survey published October 2025). No monthly
official series exists; Scotland's monthly site biomass reports are per-site
returns, not national aggregates, and are not extracted here.

Usage:
    python extractors/uk_scotland_salmon_production.py --csv-only   # fetch + save CSV only
    python extractors/uk_scotland_salmon_production.py              # pipeline entry (CSV + offline_io hook)
"""
import io
import logging
import re
import sys
from datetime import date
from pathlib import Path

import pandas as pd
import requests

from import_utils import save_dataset

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)

BASE = "https://www.gov.scot"
PUB = BASE + "/publications/scottish-fish-farm-production-survey-{year}/documents/"


class ScotlandSalmonProductionExtractor:
    """Annual Scottish Atlantic salmon production and smolts from the Fish Farm Production Survey."""

    FILENAME = "UK_SCOTLAND_SALMON_PRODUCTION_ANNUAL.csv"

    def __init__(self):
        self.session = requests.Session()
        self.session.headers["User-Agent"] = "Mozilla/5.0 (data-extractors)"

    def _workbook(self) -> tuple[int, bytes]:
        this = date.today().year
        for year in range(this, this - 4, -1):
            r = self.session.get(PUB.format(year=year), timeout=(30, 60))
            if r.status_code != 200:
                continue
            links = re.findall(r'href="([^"]+\.xlsx)"', r.text)
            links = [u for u in links if "scottish-fish-farm-production-survey" in u]
            if not links:
                continue
            url = links[0] if links[0].startswith("http") else BASE + links[0]
            logger.info(f"Survey {year}: {url.rsplit('/', 1)[-1]}")
            x = self.session.get(url, timeout=(30, 120))
            x.raise_for_status()
            return year, x.content
        raise RuntimeError("No Scottish Fish Farm Production Survey workbook found")

    @staticmethod
    def _table(book: dict[str, pd.DataFrame], title_part: str) -> pd.DataFrame:
        for name, raw in book.items():
            if title_part.lower() in str(raw.iloc[0, 0]).lower():
                hdr = raw.index[raw.iloc[:, 0].astype(str).str.strip().str.lower() == "year"][0]
                df = raw.iloc[hdr + 1:].copy()
                df.columns = [str(c).strip() for c in raw.iloc[hdr]]
                df = df[pd.to_numeric(df["Year"], errors="coerce").notna()]
                df["Year"] = df["Year"].astype(int)
                return df.set_index("Year")
        raise RuntimeError(f"Table '{title_part}' not found")

    def fetch_data(self) -> pd.DataFrame:
        survey_year, content = self._workbook()
        book = pd.read_excel(io.BytesIO(content), sheet_name=None, header=None)
        prod = self._table(book, "Annual production of Atlantic salmon")
        smolt = self._table(book, "Actual and projected smolt production")

        def col(df, pat):
            c = [c for c in df.columns if re.search(pat, c, re.I)]
            if not c:
                raise RuntimeError(f"No column matching {pat!r} in {list(df.columns)}")
            return pd.to_numeric(df[c[0]], errors="coerce")

        out = pd.DataFrame({
            "production_t": col(prod, r"^tonnes"),
            "smolts_put_to_sea_mn": col(smolt, r"put to sea") / 1e6,
            "smolts_produced_mn": col(smolt, r"^number of smolts produced") / 1e6,
            "smolts_produced_est_mn": col(smolt, r"estimated number") / 1e6,
        })
        out.index.name = "year"
        out = out.reset_index().sort_values("year")
        out.insert(0, "date", pd.to_datetime(out["year"].astype(str) + "-12-31"))
        vals = ["production_t", "smolts_put_to_sea_mn", "smolts_produced_mn", "smolts_produced_est_mn"]
        out[vals] = out[vals].round(4)
        out = out.reset_index(drop=True)
        logger.info(f"Survey {survey_year}: {len(out)} years, {out['year'].min()}-{out['year'].max()}")
        return out

    def save_to_csv(self, df: pd.DataFrame):
        o = df.copy()
        o["date"] = o["date"].dt.strftime("%Y-%m-%d")
        path = save_dataset(o, self.FILENAME, index=False)
        logger.info(f"Saved {len(o)} rows to {path}")

    def extract(self) -> pd.DataFrame:
        df = self.fetch_data()
        self.save_to_csv(df)
        return df


def run():
    """Fetch, save CSV and pass the series to the offline_io hook (pipeline entry point)."""
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from offline_io import track_run, record_series  # noqa: E402

    with track_run("uk_scotland_salmon_production") as stats:
        df = ScotlandSalmonProductionExtractor().extract()
        for c in ["production_t", "smolts_put_to_sea_mn", "smolts_produced_mn", "smolts_produced_est_mn"]:
            db = df.assign(date=df["date"].dt.date, value=pd.to_numeric(df[c], errors="coerce"))
            db = db.dropna(subset=["value"])
            db["dims"] = [{"metric": c}] * len(db)
            res = record_series(db[["date", "value", "dims"]], series_id="UK_SCOTLAND_SALMON_PRODUCTION_ANNUAL",
                                run_id=stats["run_id"])
            stats["rows_written"] += res.rows_written
            stats["rows_added"] += res.rows_added
            stats["rows_revised"] += res.rows_revised
        return df


if __name__ == "__main__":
    if "--csv-only" in sys.argv:
        ScotlandSalmonProductionExtractor().extract()
    else:
        run()

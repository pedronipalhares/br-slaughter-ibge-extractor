"""US EPA Renewable Fuel Standard — RIN generation extractor.

EPA publishes one cumulative monthly CSV at
``/fuels-registration-reporting-and-compliance-help/spreadsheet-rin-generation-data-renewable-fuel``
where each file (``generationbreakout_<mon><yyyy>.csv``) contains the FULL
historical RIN-generation breakdown by D-code (3, 4, 5, 6, 7) and origin
(domestic, importer, foreign generation).

We scrape the listing page, pick the most recent file, parse it, attach
fuel-category labels for each D-code, and write a long-format CSV.

EPA does not publish RIN prices — only OPIS / Argus do (paid). This
extractor covers RIN generation volumes only.

Output
------
``US_EPA_RFS_RIN_GENERATION_MONTHLY.csv`` (annual cadence per RIN year, but
EPA refreshes monthly) with columns:
``Year, D_Code, Fuel_Category, Domestic_RINs, Importer_RINs,
Foreign_Generation_RINs, Total_RINs, Source_File``
"""
from __future__ import annotations

import logging
import os
import re
import sys
from io import StringIO
from pathlib import Path
from urllib.parse import urljoin

import pandas as pd
import requests

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from import_utils import save_dataset  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from offline_io import track_run, record_series  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)

OUTPUT_FILENAME = "US_EPA_RFS_RIN_GENERATION_MONTHLY.csv"

INDEX_URL = (
    "https://www.epa.gov/fuels-registration-reporting-and-compliance-help/"
    "spreadsheet-rin-generation-data-renewable-fuel"
)

# D-code -> RFS fuel category mapping (per 40 CFR 80.1426).
D_CODE_LABELS: dict[int, str] = {
    3: "Cellulosic biofuel",
    4: "Biomass-based diesel",
    5: "Advanced biofuel (non-cellulosic, non-BBD)",
    6: "Renewable fuel (conventional, e.g. corn ethanol)",
    7: "Cellulosic diesel",
}

UA = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36"
}


def _list_generation_csvs() -> list[tuple[str, str]]:
    """Return list of (filename, absolute URL) sorted newest first."""
    resp = requests.get(INDEX_URL, headers=UA, timeout=30)
    resp.raise_for_status()
    links = re.findall(r'href="([^"]+\.csv)"', resp.text, re.IGNORECASE)
    gens = []
    for href in links:
        url = urljoin(INDEX_URL, href)
        fname = url.rsplit("/", 1)[-1]
        if fname.lower().startswith("generationbreakout"):
            gens.append((fname, url))
    if not gens:
        raise RuntimeError("No generationbreakout_*.csv files found on EPA index page")

    # Sort by parsed (year, month) extracted from filename (e.g. "generationbreakout_mar2026.csv")
    month_map = {
        "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
        "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
    }

    def keyfn(item: tuple[str, str]) -> tuple[int, int]:
        m = re.search(r"generationbreakout_([a-z]{3})(\d{4})", item[0], re.IGNORECASE)
        if not m:
            return (0, 0)
        return (int(m.group(2)), month_map.get(m.group(1).lower(), 0))

    gens.sort(key=keyfn, reverse=True)
    return gens


def _download_csv(url: str) -> pd.DataFrame:
    logger.info("Downloading %s", url)
    resp = requests.get(url, headers=UA, timeout=60)
    resp.raise_for_status()
    df = pd.read_csv(StringIO(resp.text))
    return df


def _normalize(df: pd.DataFrame, source_file: str) -> pd.DataFrame:
    """Standardize the EPA generation breakout schema to our long-ish format.

    Columns observed: ``RIN_YEAR, Fuel Code, DOMESTIC, IMPORTER,
    Foreign Generation, Total RINs``.
    """
    rename = {
        "RIN_YEAR": "Year",
        "RIN Year": "Year",
        "Fuel Code": "D_Code",
        "Fuel_Code": "D_Code",
        "DOMESTIC": "Domestic_RINs",
        "Domestic": "Domestic_RINs",
        "IMPORTER": "Importer_RINs",
        "Importer": "Importer_RINs",
        "Foreign Generation": "Foreign_Generation_RINs",
        "Foreign_Generation": "Foreign_Generation_RINs",
        "Total RINs": "Total_RINs",
        "Total_RINs": "Total_RINs",
    }
    df = df.rename(columns={k: v for k, v in rename.items() if k in df.columns})

    # Coerce numeric.
    for col in ("Year", "D_Code", "Domestic_RINs", "Importer_RINs", "Foreign_Generation_RINs", "Total_RINs"):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")

    df["Fuel_Category"] = df["D_Code"].astype("Int64").map(D_CODE_LABELS).fillna("Unknown")
    df["Source_File"] = source_file

    keep = [
        "Year",
        "D_Code",
        "Fuel_Category",
        "Domestic_RINs",
        "Importer_RINs",
        "Foreign_Generation_RINs",
        "Total_RINs",
        "Source_File",
    ]
    keep = [c for c in keep if c in df.columns]
    df = df[keep].dropna(subset=["Year", "D_Code"]).reset_index(drop=True)
    df["Year"] = df["Year"].astype(int)
    df["D_Code"] = df["D_Code"].astype(int)
    return df.sort_values(["Year", "D_Code"]).reset_index(drop=True)


def run() -> pd.DataFrame:
    with track_run("us_epa_rfs_rins") as stats:
        candidates = _list_generation_csvs()
        latest_name, latest_url = candidates[0]
        logger.info("Latest EPA RIN-generation file: %s", latest_name)
        raw = _download_csv(latest_url)
        df = _normalize(raw, latest_name)
        if df.empty:
            logger.error("Parsed EPA RFS file is empty")
            return df

        out_path = save_dataset(df, OUTPUT_FILENAME)
        logger.info(
            "Wrote %d rows (%d-%d) to %s",
            len(df),
            int(df["Year"].min()),
            int(df["Year"].max()),
            out_path,
        )

        # Compatibility conversion shim — long shape keyed by RIN year.
        long = df.melt(
            id_vars=["Year", "D_Code", "Fuel_Category"],
            value_vars=[c for c in ("Domestic_RINs", "Importer_RINs", "Foreign_Generation_RINs", "Total_RINs") if c in df.columns],
            var_name="Origin",
            value_name="Value",
        )
        long["date"] = pd.to_datetime(long["Year"].astype(str) + "-12-31").dt.date
        long["dims"] = long.apply(
            lambda r: {
                "d_code": int(r["D_Code"]),
                "fuel_category": r["Fuel_Category"],
                "origin": r["Origin"],
            },
            axis=1,
        )
        long = long.rename(columns={"Value": "value"})[["date", "value", "dims"]].dropna(subset=["value"])
        r = record_series(long, series_id="US_EPA_RFS_RIN_GENERATION_MONTHLY", run_id=stats["run_id"])
        stats["rows_written"] += r.rows_written
        stats["rows_added"] += r.rows_added
        stats["rows_revised"] += r.rows_revised
        return df


if __name__ == "__main__":
    run()

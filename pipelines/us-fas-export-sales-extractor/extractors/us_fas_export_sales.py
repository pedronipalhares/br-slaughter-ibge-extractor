"""
USDA FAS Export Sales (ESR) — weekly export sales & shipments by commodity and destination.

Source: USDA FAS OpenData API v1
  Docs:  https://apps.fas.usda.gov/opendataweb/home
  Base:  https://apps.fas.usda.gov/OpenData/api/esr/

ESR is the highest-frequency US grain trade signal: every Thursday (data through
the previous Thursday) USDA publishes weekly export sales, shipments, outstanding
sales, and net new sales by commodity x destination country. Marketing years
differ by commodity (corn/soybeans: Sep 1, wheat: Jun 1, cotton: Aug 1, rice:
Aug 1).

Output (long format):
  datasets/US_FAS_EXPORT_SALES_WEEKLY.csv
  Columns:
    Date, Year, Week, Marketing_Year, Commodity_Code, Commodity_Name,
    Country_Code, Country_Name,
    Weekly_Exports, Accumulated_Exports, Outstanding_Sales, Gross_New_Sales,
    Current_MY_Net_Sales, Current_MY_Total_Commitment,
    Next_MY_Outstanding_Sales, Next_MY_Net_Sales

Units: metric tons (per FAS ESR documentation), except Cotton (running bales)
       and Beef/Pork (metric tons, product weight).

Auth: requires API key from https://apps.fas.usda.gov/opendataweb/
      Env var: FAS_API_KEY  (header: API_KEY: <key>)

History strategy:
  - First run: last 5 marketing years per commodity.
  - Set ESR_MARKET_YEARS_BACK env var to override (default 5).
  - Subsequent runs: same call is idempotent; CSV is overwritten.

Standalone:
  python extractors/us_fas_export_sales.py
"""

from __future__ import annotations

import logging
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd
import requests

# Add the parent directory to the Python path
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from import_utils import get_api_key, save_dataset  # noqa: E402

# Offline compatibility (no-op shim, kept for pipeline parity).
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from offline_io import track_run, record_series  # noqa: E402

OFFLINE_ENABLED = True

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)


BASE_URL = "https://api.fas.usda.gov/api/esr"
OUTPUT_FILENAME = "US_FAS_EXPORT_SALES_WEEKLY.csv"

# Curated subset of agriculturally-relevant commodities. Names below are matched
# (case-insensitive substring) against /commodities response so we don't hard-
# code commodityCode integers (USDA reserves the right to change them). The
# canonical USDA names from /commodities are stored at runtime.
TARGET_COMMODITY_NAMES: List[str] = [
    "Wheat",                # parent + sub-classes (HRW, HRS, SRW, White, Durum)
    "Corn",
    "Soybeans",
    "Soybean Meal",
    "Soybean Oil",
    "Cotton",               # Upland Cotton + Pima
    "Sorghum",
    "Rice",                 # Long Grain Rough, Long Grain Milled, Med/Short, etc.
    "Barley",
    "Beef",                 # Fresh, Chilled, or Frozen Muscle Cuts (when ESR-tracked)
    "Pork",
]

# Commodities to skip even if matched by the substring filter (obscure / non-ag).
SKIP_COMMODITY_NAME_FRAGMENTS: List[str] = [
    "tobacco",
    "cottonseed",
]


class FASClient:
    """Thin wrapper around the FAS OpenData ESR API with polite rate limiting."""

    def __init__(self, api_key: str, calls_per_second: float = 1.0):
        self.session = requests.Session()
        self.session.headers.update({
            "X-Api-Key": api_key,
            "Accept": "application/json",
            "User-Agent": "us-fas-export-sales (+github.com/pedronipalhares)",
        })
        self.min_interval = 1.0 / calls_per_second
        self._last_call = 0.0

    def _sleep_for_rate_limit(self) -> None:
        elapsed = time.time() - self._last_call
        if elapsed < self.min_interval:
            time.sleep(self.min_interval - elapsed)

    def _get(self, path: str, max_retries: int = 4) -> Any:
        url = f"{BASE_URL}{path}"
        backoff = 2.0
        for attempt in range(1, max_retries + 1):
            self._sleep_for_rate_limit()
            try:
                resp = self.session.get(url, timeout=60)
                self._last_call = time.time()
            except requests.RequestException as e:
                logger.warning("Request error (%s) %s — attempt %d/%d", e, url, attempt, max_retries)
                time.sleep(backoff)
                backoff *= 2
                continue

            if resp.status_code == 200:
                try:
                    return resp.json()
                except ValueError:
                    logger.error("Non-JSON 200 response from %s", url)
                    return None

            if resp.status_code == 401 or resp.status_code == 403:
                # Auth issues are not transient — fail fast with a clear message.
                raise SystemExit(
                    f"FAS API returned HTTP {resp.status_code} for {url}.\n"
                    "Check that FAS_API_KEY in .env is valid. Register at "
                    "https://apps.fas.usda.gov/opendataweb/ to get a key."
                )

            if resp.status_code == 404:
                logger.info("404 for %s (commodity/MY combo not published) — skipping", url)
                return None

            if resp.status_code == 429 or 500 <= resp.status_code < 600:
                logger.warning(
                    "HTTP %d for %s — attempt %d/%d, backing off %.1fs",
                    resp.status_code, url, attempt, max_retries, backoff,
                )
                time.sleep(backoff)
                backoff *= 2
                continue

            logger.error("Unhandled HTTP %d for %s: %s", resp.status_code, url, resp.text[:200])
            return None

        logger.error("Giving up on %s after %d retries", url, max_retries)
        return None

    def commodities(self) -> List[Dict[str, Any]]:
        return self._get("/commodities") or []

    def countries(self) -> List[Dict[str, Any]]:
        return self._get("/countries") or []

    def regions(self) -> List[Dict[str, Any]]:
        return self._get("/regions") or []

    def exports(self, commodity_code: int, market_year: int) -> List[Dict[str, Any]]:
        path = f"/exports/commodityCode/{commodity_code}/allCountries/marketYear/{market_year}"
        return self._get(path) or []


def _require_api_key() -> str:
    """Read the FAS API key from env. The api.fas.usda.gov host is fronted by
    api.data.gov, so the same key used for PSD/GATS works here. We accept
    FAS_API_KEY first, then fall back to USDA_GATS_API_KEY / USDA_API_KEY.
    """
    try:
        from dotenv import load_dotenv
        load_dotenv(__import__('pathlib').Path(__file__).resolve().parents[1] / '.env')
    except ImportError:
        pass

    for var in ("FAS_API_KEY", "USDA_GATS_API_KEY", "USDA_API_KEY"):
        val = os.getenv(var)
        if val:
            return val

    raise SystemExit(
        "No api.data.gov key found. Set one of FAS_API_KEY / "
        "USDA_GATS_API_KEY / USDA_API_KEY in .env.\n"
        "Register a free api.data.gov key at https://api.data.gov/signup/ "
        "(the same key works across USDA FAS PSD, GATS, and ESR endpoints)."
    )


def _select_target_commodities(all_commodities: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Pick the agriculturally-relevant subset by name substring."""
    targets = []
    seen_codes = set()
    for c in all_commodities:
        name = (c.get("commodityName") or c.get("name") or "").strip()
        code = c.get("commodityCode") or c.get("code")
        if not name or code is None:
            continue
        if any(skip in name.lower() for skip in SKIP_COMMODITY_NAME_FRAGMENTS):
            continue
        for needle in TARGET_COMMODITY_NAMES:
            if needle.lower() in name.lower():
                if code in seen_codes:
                    break
                seen_codes.add(code)
                targets.append({"commodityCode": int(code), "commodityName": name})
                break
    return targets


def _current_market_year_for_commodity(commodity_name: str, today: Optional[datetime] = None) -> int:
    """Best-effort current marketing year by commodity (calendar year of MY start).

    USDA convention: MY is named by the calendar year in which the MY *begins*.
    """
    today = today or datetime.utcnow()
    name_l = commodity_name.lower()

    # Marketing-year start (month, day) per commodity family.
    if "wheat" in name_l or "barley" in name_l:
        my_start = (6, 1)   # Jun 1
    elif "rice" in name_l or "cotton" in name_l:
        my_start = (8, 1)   # Aug 1
    elif "sorghum" in name_l or "corn" in name_l or "soy" in name_l:
        my_start = (9, 1)   # Sep 1
    else:
        # Beef / pork are reported on calendar year for ESR purposes.
        return today.year

    if (today.month, today.day) >= my_start:
        return today.year
    return today.year - 1


def fetch_all(years_back: int = 5) -> pd.DataFrame:
    api_key = _require_api_key()
    client = FASClient(api_key=api_key, calls_per_second=1.0)

    logger.info("Fetching commodity & country reference tables...")
    commodities_raw = client.commodities()
    countries_raw = client.countries()
    if not commodities_raw or not countries_raw:
        raise SystemExit("Failed to fetch /commodities or /countries from FAS API.")

    country_map: Dict[int, str] = {}
    for c in countries_raw:
        code = c.get("countryCode") or c.get("code")
        name = c.get("countryName") or c.get("name") or ""
        if code is not None:
            country_map[int(code)] = name

    targets = _select_target_commodities(commodities_raw)
    logger.info("Selected %d commodities: %s",
                len(targets),
                ", ".join(t["commodityName"] for t in targets))

    rows: List[Dict[str, Any]] = []
    for t in targets:
        cur_my = _current_market_year_for_commodity(t["commodityName"])
        my_list = list(range(cur_my - years_back + 1, cur_my + 1))
        logger.info("[%s code=%s] fetching MYs %s",
                    t["commodityName"], t["commodityCode"], my_list)
        for my in my_list:
            data = client.exports(t["commodityCode"], my)
            if not data:
                continue
            for rec in data:
                week_end = rec.get("weekEndingDate")
                try:
                    dt = pd.to_datetime(week_end, errors="coerce")
                except Exception:
                    dt = pd.NaT
                if pd.isna(dt):
                    continue
                country_code = rec.get("country") or rec.get("countryCode")
                country_code_int = int(country_code) if country_code is not None else None
                rows.append({
                    "Date": dt.date(),
                    "Year": dt.year,
                    "Week": int(dt.isocalendar().week),
                    "Marketing_Year": my,
                    "Commodity_Code": t["commodityCode"],
                    "Commodity_Name": t["commodityName"],
                    "Country_Code": country_code_int,
                    "Country_Name": country_map.get(country_code_int, ""),
                    "Weekly_Exports": rec.get("weeklyExports"),
                    "Accumulated_Exports": rec.get("accumulatedExports"),
                    "Outstanding_Sales": rec.get("outstandingSales"),
                    "Gross_New_Sales": rec.get("grossNewSales"),
                    "Current_MY_Net_Sales": rec.get("currentMYNetSales"),
                    "Current_MY_Total_Commitment": rec.get("currentMYTotalCommitment"),
                    "Next_MY_Outstanding_Sales": rec.get("nextMYOutstandingSales"),
                    "Next_MY_Net_Sales": rec.get("nextMYNetSales"),
                })

    if not rows:
        raise SystemExit("No ESR rows returned from FAS API — aborting (nothing to write).")

    df = pd.DataFrame(rows)
    df = df.sort_values(
        ["Commodity_Code", "Marketing_Year", "Date", "Country_Code"],
        kind="stable",
    ).reset_index(drop=True)
    return df


def run() -> Optional[pd.DataFrame]:
    """Entry point matching the repo convention."""
    with track_run("us_fas_export_sales") as stats:
        years_back = int(os.getenv("ESR_MARKET_YEARS_BACK", "5"))
        df = fetch_all(years_back=years_back)
        out_path = save_dataset(df, OUTPUT_FILENAME, index=False)
        logger.info(
            "Wrote %d rows (%s commodities, %s countries) to %s",
            len(df),
            df["Commodity_Name"].nunique(),
            df["Country_Code"].nunique(),
            out_path,
        )

        # No-op shim path — keep the call so this matches every other extractor.
        try:
            df_db = (
                df.assign(
                    date=pd.to_datetime(df["Date"]).dt.date,
                    value=pd.to_numeric(df["Weekly_Exports"], errors="coerce"),
                    dims=df.apply(
                        lambda r: {
                            "commodity": r["Commodity_Name"],
                            "country": r["Country_Name"],
                            "marketing_year": int(r["Marketing_Year"]),
                            "metric": "weekly_exports",
                        },
                        axis=1,
                    ),
                )
                .dropna(subset=["value"])[["date", "value", "dims"]]
            )
            r = record_series(df_db, series_id="US_FAS_EXPORT_SALES_WEEKLY",
                              run_id=stats["run_id"])
            stats["rows_written"] += r.rows_written
            stats["rows_added"]   += r.rows_added
            stats["rows_revised"] += r.rows_revised
        except Exception as e:  # the shim shouldn't raise, but be defensive.
            logger.warning("Offline shim call failed (non-fatal): %s", e)

        return df


if __name__ == "__main__":
    run()

import csv
import io
import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit
import os
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pandas as pd
import requests

# Use project-wide import helpers
from import_utils import ensure_datasets_dir, save_dataset
import sys as _sys

# Offline compatibility.
_sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from offline_io import track_run, record_series  # noqa: E402
OFFLINE_ENABLED = True


logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)


USGS_IV_URL = "https://api.waterdata.usgs.gov/ogcapi/v1/collections/continuous/items"


@dataclass
class SiteConfig:
    site_id: str
    location: str
    state: str
    threshold_low_nav_ft: Optional[float] = None
    threshold_critical_nav_ft: Optional[float] = None


def load_site_config(config_path: Path) -> List[SiteConfig]:
    if not config_path.exists():
        raise FileNotFoundError(f"Mississippi sites config not found at {config_path}")

    sites: List[SiteConfig] = []
    with config_path.open('r', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        for row in reader:
            sites.append(
                SiteConfig(
                    site_id=str(row["site_id"]).strip(),
                    location=str(row.get("location", "")).strip(),
                    state=str(row.get("state", "")).strip(),
                    threshold_low_nav_ft=_parse_optional_float(row.get("threshold_low_nav_ft")),
                    threshold_critical_nav_ft=_parse_optional_float(row.get("threshold_critical_nav_ft")),
                )
            )
    if not sites:
        raise ValueError("No sites found in config/mississippi_sites.csv")
    return sites


def _parse_optional_float(value: Optional[str]) -> Optional[float]:
    if value is None:
        return None
    s = str(value).strip()
    if s == "" or s.lower() == "none":
        return None
    try:
        return float(s)
    except ValueError:
        return None


def fetch_usgs_iv(sites: List[str], parameters: List[str], period: str = "P365D") -> Dict:
    """Request a fixed UTC window and follow USGS pagination without drifting."""
    if not re.fullmatch(r"P[1-9][0-9]*D", period):
        raise ValueError("Use a positive number of days, such as P30D")
    end = datetime.now(timezone.utc).replace(microsecond=0)
    start = end - timedelta(days=int(period[1:-1]))
    params = {
        "monitoring_location_id": ",".join("USGS-" + s for s in sites),
        "parameter_code": ",".join(parameters),
        "time": f"{start:%Y-%m-%dT%H:%M:%SZ}/{end:%Y-%m-%dT%H:%M:%SZ}",
        "limit": 10000,
        "f": "json",
    }
    units = {"00065": "ft", "00060": "ft^3/s"}
    points = {}
    url = USGS_IV_URL
    seen = set()
    with requests.Session() as session:
        while url:
            parts = urlsplit(url)
            if parts.scheme != "https" or parts.netloc != "api.waterdata.usgs.gov" or url in seen:
                raise RuntimeError("Invalid or repeated USGS pagination link")
            seen.add(url)
            response = session.get(url, params=params, timeout=90)
            response.raise_for_status()
            page = response.json()
            for feature in page["features"]:
                row = feature["properties"]
                site = row["monitoring_location_id"].removeprefix("USGS-")
                code = row["parameter_code"]
                if site not in sites or code not in parameters or row["unit_of_measure"] != units[code]:
                    raise ValueError("Unexpected USGS site, measurement or units")
                points.setdefault((site, code), []).append({
                    "dateTime": row["time"], "value": row["value"]
                })
            params = None
            url = next((item["href"] for item in page["links"] if item["rel"] == "next"), None)
    if not points:
        raise RuntimeError("USGS returned no observations for this date range")
    missing = set(sites) - {site for site, _ in points}
    if missing:
        raise RuntimeError(f"No observations for configured sites {sorted(missing)}")
    return {"value": {"timeSeries": [
        {"sourceInfo": {"siteCode": [{"value": site}]},
         "variable": {"variableCode": [{"value": code}]},
         "values": [{"value": records}]}
        for (site, code), records in points.items()
    ]}}


def parse_iv_series(payload: Dict) -> pd.DataFrame:
    # Map USGS parameter codes to friendly names
    param_name = {"00065": "gage_height_ft", "00060": "discharge_cfs"}

    long_frames: List[pd.DataFrame] = []

    for ts in payload.get("value", {}).get("timeSeries", []):
        source_info = ts.get("sourceInfo", {})
        site_code = (source_info.get("siteCode", [{}])[0] or {}).get("value")
        variable = ts.get("variable", {})
        var_code = (variable.get("variableCode", [{}])[0] or {}).get("value")
        param = param_name.get(var_code, var_code)

        points = ts.get("values", [{}])[0].get("value", [])
        if not site_code or not points:
            continue

        df = pd.DataFrame(points)
        if df.empty:
            continue
        df = df.rename(columns={"dateTime": "timestamp", "value": "value"})
        df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
        df["value"] = pd.to_numeric(df["value"], errors="coerce")
        # USGS sometimes emits sentinel missing values like -999999; treat as NaN
        df.loc[df["value"] <= -99999, "value"] = pd.NA
        df["site_id"] = site_code
        df["param"] = param
        long_frames.append(df[["site_id", "timestamp", "param", "value"]])

    if not long_frames:
        return pd.DataFrame(columns=["site_id", "timestamp", "gage_height_ft", "discharge_cfs"]) 

    long_df = pd.concat(long_frames, ignore_index=True)
    # Aggregate duplicates (multiple series per param) by taking first non-null
    agg_df = (
        long_df.sort_values(["site_id", "timestamp"]) 
        .groupby(["site_id", "timestamp", "param"], as_index=False)["value"].first()
    )
    wide = (
        agg_df.pivot(index=["site_id", "timestamp"], columns="param", values="value")
        .reset_index()
    )
    # Ensure both columns exist
    for col in ["gage_height_ft", "discharge_cfs"]:
        if col not in wide.columns:
            wide[col] = pd.NA
    return wide[["site_id", "timestamp", "gage_height_ft", "discharge_cfs"]]


def enrich_with_thresholds(df: pd.DataFrame, site_map: Dict[str, SiteConfig]) -> pd.DataFrame:
    df = df.copy()
    df["location"] = df["site_id"].map(lambda s: site_map.get(s).location if s in site_map else None)
    df["state"] = df["site_id"].map(lambda s: site_map.get(s).state if s in site_map else None)
    df["threshold_low_nav_ft"] = pd.to_numeric(
        df["site_id"].map(lambda s: site_map.get(s).threshold_low_nav_ft if s in site_map else None), errors="coerce"
    )
    df["threshold_critical_nav_ft"] = pd.to_numeric(
        df["site_id"].map(lambda s: site_map.get(s).threshold_critical_nav_ft if s in site_map else None), errors="coerce"
    )

    # Flags
    df["below_low_nav"] = (df["gage_height_ft"].notna()) & (df["threshold_low_nav_ft"].notna()) & (df["gage_height_ft"] < df["threshold_low_nav_ft"]) 
    df["below_critical_nav"] = (df["gage_height_ft"].notna()) & (df["threshold_critical_nav_ft"].notna()) & (df["gage_height_ft"] < df["threshold_critical_nav_ft"]) 
    return df


def build_rollups(df: pd.DataFrame) -> Tuple[pd.DataFrame, pd.DataFrame]:
    if df.empty:
        return df, df
    base = df.copy()
    base["date"] = base["timestamp"].dt.tz_convert(None).dt.date

    daily = (
        base.groupby(["site_id", "location", "state", "date"], dropna=False)
        .agg(
            gage_height_ft_max=("gage_height_ft", "max"),
            gage_height_ft_min=("gage_height_ft", "min"),
            gage_height_ft_mean=("gage_height_ft", "mean"),
            discharge_cfs_mean=("discharge_cfs", "mean"),
            below_low_nav_any=("below_low_nav", "any"),
            below_critical_nav_any=("below_critical_nav", "any"),
        )
        .reset_index()
    )

    latest_ts = (
        base.sort_values(["site_id", "timestamp"]).groupby("site_id", as_index=False).tail(1)
    )

    return daily, latest_ts


def save_outputs(consolidated: pd.DataFrame, daily: pd.DataFrame, latest: pd.DataFrame) -> None:
    out_dir = ensure_datasets_dir()
    save_dataset(consolidated, "US_RIVER_MISSISSIPPI_LEVELS_RAW.csv", index=False)
    save_dataset(daily, "US_RIVER_MISSISSIPPI_LEVELS_DAILY.csv", index=False)
    save_dataset(latest, "US_RIVER_MISSISSIPPI_LEVELS_LATEST.csv", index=False)
    logger.info("Saved consolidated, daily and latest outputs to datasets dir")


def extract(period: str = "P365D") -> Dict[str, pd.DataFrame]:
    config_path = Path(__file__).parent.parent / "config" / "mississippi_sites.csv"
    sites_cfg = load_site_config(config_path)
    site_map = {s.site_id: s for s in sites_cfg}

    payload = fetch_usgs_iv([s.site_id for s in sites_cfg], ["00065", "00060"], period=period)
    df = parse_iv_series(payload)
    df = enrich_with_thresholds(df, site_map)
    daily, latest = build_rollups(df)
    save_outputs(df, daily, latest)
    return {"raw": df, "daily": daily, "latest": latest}


def run():
    with track_run("us_mississippi_river_levels") as stats:
        try:
            results = extract(period=os.getenv("USGS_PERIOD", "P365D"))

            # Compatibility conversion: daily rollup series
            daily = results["daily"].copy()
            if not daily.empty:
                metric_cols = [
                    "gage_height_ft_max", "gage_height_ft_min", "gage_height_ft_mean",
                    "discharge_cfs_mean",
                    "below_low_nav_any", "below_critical_nav_any",
                ]
                # Cast boolean flag columns to numeric (0/1) so they round-trip
                # through the numeric compatibility value column.
                for bool_col in ("below_low_nav_any", "below_critical_nav_any"):
                    if bool_col in daily.columns:
                        daily[bool_col] = daily[bool_col].astype("float64")
                long = (
                    daily.melt(
                        id_vars=["date", "site_id", "location", "state"],
                        value_vars=[c for c in metric_cols if c in daily.columns],
                        var_name="metric",
                        value_name="value",
                    )
                    .dropna(subset=["value"])
                )
                long["dims"] = long.apply(
                    lambda r: {
                        "metric": r["metric"],
                        "site_id": r["site_id"],
                        "location": r["location"],
                        "state": r["state"],
                    },
                    axis=1,
                )
                long["date"] = pd.to_datetime(long["date"]).dt.date
                long = long[["date", "value", "dims"]]
                r = record_series(long, series_id="US_RIVER_MISSISSIPPI_LEVELS_DAILY",
                                  run_id=stats["run_id"])
                stats["rows_written"] += r.rows_written
                stats["rows_added"]   += r.rows_added
                stats["rows_revised"] += r.rows_revised

            logger.info(
                "Extraction complete. Latest timestamps by site: %s",
                results["latest"][["site_id", "timestamp"]].to_dict(orient="records"),
            )
            return results
        except Exception as e:
            logger.error(f"Mississippi river levels extraction failed: {e}")
            raise


if __name__ == "__main__":
    run()


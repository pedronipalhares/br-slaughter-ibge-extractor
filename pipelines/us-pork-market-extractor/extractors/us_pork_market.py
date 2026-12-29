"""USDA AMS public hog and pork market reports with reference and release dates."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
import re
from urllib.parse import quote
from zoneinfo import ZoneInfo

import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from import_utils import get_api_key, get_datasets_dir, save_dataset

MPR = "https://mpr.datamart.ams.usda.gov/services/v1.1/reports"
MMN = "https://marsapi.ams.usda.gov/services/v1.2/reports"
OUTPUT = "US_PORK_MARKET.csv"
COLUMNS = ["DATE", "REPORT_DATE", "SERIES", "UNIT", "VALUE"]
CARCASS = "USD/dressed cwt"
PRIMALS = ("loin", "butt", "picnic", "rib", "ham", "belly")

# Report, section, processor. Report numbers identify fixed USDA definitions.
FEEDS = (
    (2498, "Cutout and Primal Values", "daily_pork"),
    (2511, "Barrows/Gilts", "daily_hogs"),
    (2680, "Weekly Average Cutout and Primal Values", "weekly_pork"),
    (2680, "Current Volume", "weekly_volume"),
    (2680, "Primal Volumes", "weekly_primals"),
    (2810, "Report Details", "feeder_pigs"),
    (2835, "Report Totals", "byproduct"),
    (2868, "Report Metrics", "retail_features"),
)


def fetch(feed, start, end, key):
    report, section, _ = feed
    is_mmn = report in (2810, 2835, 2868)
    params = {"q": f"report_date={start:%m/%d/%Y}:{end:%m/%d/%Y}"}
    endpoint = MMN if is_mmn else MPR
    if report == 2511:  # Its section name contains a slash, rejected as a URL component.
        url = f"{endpoint}/{report}"
        params["allSections"] = "true"
    else:
        url = f"{endpoint}/{report}/{quote(section, safe='')}"
    retry = Retry(total=2, backoff_factor=1, status_forcelist=[429, 500, 502, 503, 504])
    with requests.Session() as session:
        session.mount("https://", HTTPAdapter(max_retries=retry))
        response = session.get(url, params=params, auth=(key, ""), timeout=(10, 45))
        response.raise_for_status()
        payload = response.json()
    if isinstance(payload, str) and payload.strip() == "No Results Found.":
        return []
    reports = payload if isinstance(payload, list) else [payload]
    for item in reports:
        if isinstance(item, dict) and item.get("reportSection") == section:
            return item["results"]
    if payload in (None, []) or (isinstance(payload, dict) and not payload.get("results")):
        # The MARS rolling archive can predate a valid report section.
        return []
    raise ValueError(f"Missing AMS {report} section {section} ({start} to {end})")


def us_date(value):
    return datetime.strptime(value, "%m/%d/%Y").date()


def measurements(kind, row):
    if kind == "daily_pork":
        yield "cutout", CARCASS, "pork_carcass"
        yield from ((p, CARCASS, f"pork_{p}") for p in PRIMALS)
        yield "negotiated_loads", "loads", "total_loads_date_1"
    elif kind == "daily_hogs":
        category = row["purchase_type"]
        if category == "Prod. Sold (All Purchase Types)":
            yield "hog_carcass_price", CARCASS, "avg_net_price"
            yield "hog_carcass_weight", "lb/head", "avg_carcass_weight"
            yield "hog_producer_sold_heads", "head", "head_count"
        elif category == "Prod. Sold Negotiated":
            yield "hog_negotiated_price", CARCASS, "avg_net_price"
            yield "hog_negotiated_heads", "head", "head_count"
        elif category == "Prod. Sold Swine or Pork Market Formula":
            yield "hog_formula_price", CARCASS, "avg_net_price"
            yield "hog_formula_heads", "head", "head_count"
    elif kind == "weekly_pork":
        yield "weekly_cutout", CARCASS, "avg_cutout_carcass"
        yield from ((f"weekly_{p}", CARCASS, f"avg_cutout_{p}") for p in PRIMALS)
    elif kind == "weekly_volume":
        yield "weekly_loads", "loads", "total_loads"
    elif kind == "weekly_primals":
        yield from ((f"weekly_{p}_lb", "lb", f"pounds_{p}") for p in PRIMALS)
    elif kind == "feeder_pigs":
        if (row["lot_size"], row["delivery_period"], row["purchase_type"]) == ("Total Composite", "Current", "Cash"):
            if row["class"] == "Pigs Early Weaned":
                yield "feeder_early_wean", "USD/head", "wtd_avg_price"
            elif row["weight_basis"] == "40 lb":
                yield "feeder_40_lb", "USD/head", "wtd_avg_price"
    elif kind == "byproduct":
        yield "byproduct_value", CARCASS, "dressed_equivalent_value"
    elif kind == "retail_features" and row.get("region") == "NATIONAL":
        yield "retail_feature_rate", "share of sampled stores", "feature"
        yield "retail_feature_activity", "store-item advertisements", "activity_Index"


def normalize(kind, records):
    for row in records:
        reference_field = {
            "daily_hogs": "for_date_begin", "weekly_pork": "report_for_date",
            "weekly_volume": "report_for_date", "weekly_primals": "report_for_date",
            "feeder_pigs": "report_end_date", "byproduct": "report_end_date",
            "retail_features": "report_end_date",
        }.get(kind, "report_date")
        # MARS report_date is the reference Monday, not the issue date.
        report_date = us_date(row["published_date"][:10]) if "report_end_date" in row else us_date(row["report_date"])
        reference = us_date(row[reference_field])
        for series, unit, field in measurements(kind, row):
            raw = str(row.get(field, "")).replace(",", "").strip()
            if not re.fullmatch(r"\d+(?:\.\d+)?", raw):
                continue
            value = float(raw)
            if value > 0 or unit in {"loads", "lb", "head"}:
                yield reference, report_date, series, unit, value, row.get("published_date", "")


def get_window(task, key):
    feed, start, end = task
    return list(normalize(feed[2], fetch(feed, start, end, key)))


def requested_windows(start, end):
    cursor = start
    while cursor <= end:
        # Both AMS APIs cap date range requests at 180 days.
        last = min(end, cursor + timedelta(days=178))
        yield cursor, last
        cursor = last + timedelta(days=1)


def run():
    key = get_api_key("AMS_API_KEY")
    end = pd.Timestamp.now(tz=ZoneInfo("America/Chicago")).date()
    path = get_datasets_dir() / OUTPUT
    retained = pd.read_csv(path, parse_dates=["DATE", "REPORT_DATE"]) if path.is_file() else None
    tasks = []
    for feed in FEEDS:
        if retained is None:
            # These archives have different start dates. MPR retains a longer
            # archive than the voluntary MARS reports.
            start = date(2018 if feed[0] < 2800 else 2020, 1, 1)
        else:
            start = retained.REPORT_DATE.max().date() - timedelta(days=45)
        tasks.extend((feed, first, last) for first, last in requested_windows(start, end))
    with ThreadPoolExecutor(max_workers=4) as pool:
        groups = pool.map(lambda task: get_window(task, key), tasks)
        data = pd.DataFrame((row for group in groups for row in group), columns=COLUMNS + ["PUBLISHED"])
    if data.empty:
        raise ValueError("AMS returned no usable market data")
    for col in ("DATE", "REPORT_DATE"):
        data[col] = pd.to_datetime(data[col])
    data["PUBLISHED"] = pd.to_datetime(data["PUBLISHED"], format="mixed", errors="coerce")
    newest = data.groupby("SERIES")["REPORT_DATE"].max()
    # Reject stale or truncated core responses instead of accepting old retained
    # prices as a fresh update. Weeklies may be shifted by market holidays.
    for series, max_age in (("cutout", 8), ("hog_carcass_price", 8), ("weekly_cutout", 15),
                            ("weekly_ham_lb", 15), ("feeder_early_wean", 16), ("byproduct_value", 16),
                            ("retail_feature_rate", 16)):
        if series not in newest or (end - newest[series].date()).days > max_age:
            raise ValueError(f"Missing or stale AMS {series}")
    data = data.sort_values(["REPORT_DATE", "PUBLISHED"], na_position="first").drop(columns="PUBLISHED")
    if retained is not None:
        data = pd.concat([retained, data], ignore_index=True)
    return data.drop_duplicates(["DATE", "SERIES"], keep="last").sort_values(["DATE", "SERIES"])


if __name__ == "__main__":
    market = run()
    print(f"{OUTPUT}: {len(market)} rows -> {save_dataset(market, OUTPUT)}")

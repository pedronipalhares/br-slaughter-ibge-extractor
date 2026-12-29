"""BLS retail prices and Kansas State's price-adjusted demand indicators."""

from io import StringIO
from zoneinfo import ZoneInfo

import pandas as pd
import requests
from bs4 import BeautifulSoup

from import_utils import get_api_key, save_dataset

BLS = "https://api.bls.gov/publicAPI/v2/timeseries/data/"
KSU = ("https://www.agmanager.info/livestock-meat/meat-demand/"
       "monthly-domestic-meat-demand-indices-usdabls-data/historical-domestic")
OUTPUT = "US_MEAT_RETAIL.csv"
COLUMNS = ["DATE", "PROTEIN", "SERIES", "UNIT", "VALUE"]
PRICES = {
    "APU0000704111": ("Pork", "Bacon"),
    "APU0000FD3101": ("Pork", "Pork chops"),
    "APU0000FD2101": ("Pork", "Ham"),
    "APU0000FD4101": ("Pork", "Other pork"),
    "APU0000703112": ("Beef", "Ground beef"),
    "APU0000FC3101": ("Beef", "Beefsteaks"),
    "APU0000706111": ("Chicken", "Whole chicken"),
    "APU0000FF1101": ("Chicken", "Boneless chicken breast"),
    "APU0000706212": ("Chicken", "Bone-in chicken legs"),
}


def get_bls(start, end, key):
    response = requests.post(BLS, json={"seriesid": list(PRICES), "startyear": str(start),
                             "endyear": str(end), "registrationkey": key}, timeout=(8, 30))
    if not response.ok:
        raise RuntimeError(f"BLS retail prices HTTP {response.status_code}")
    result = response.json()
    if result.get("status") != "REQUEST_SUCCEEDED":
        raise ValueError(f"BLS rejected retail price request for {start}–{end}")
    for series in result["Results"]["series"]:
        protein, item = PRICES[series["seriesID"]]
        for row in series["data"]:
            if row["period"].startswith("M") and row["period"] != "M13" and row["value"] != "-":
                date = pd.Timestamp(int(row["year"]), int(row["period"][1:]), 1)
                yield date, protein, item, "USD/lb", float(row["value"])


def parse_demand(html):
    soup = BeautifulSoup(html, "html.parser")
    table = next((table for table in soup.find_all("table") if "all-fresh" in table.get_text(" ", strip=True).lower()
                  and "retail chicken" in table.get_text(" ", strip=True).lower()), None)
    if table is None:
        raise ValueError("Missing Kansas State historical meat demand table")
    frame = pd.read_html(StringIO(str(table)), header=None)[0]
    if frame.shape[1] != 14:
        raise ValueError("Unexpected Kansas State meat demand columns")
    year = pd.to_numeric(frame.iloc[:, 0], errors="coerce")
    month = pd.to_numeric(frame.iloc[:, 1], errors="coerce")
    dates = pd.to_datetime({"year": year, "month": month, "day": 1}, errors="coerce")
    frames = []
    for index, protein in ((5, "Beef"), (8, "Pork"), (11, "Chicken")):
        values = pd.to_numeric(frame.iloc[:, index], errors="coerce")
        if len(values[dates.eq("1988-01-01")]) != 1 or values[dates.eq("1988-01-01")].item() != 100:
            raise ValueError("Kansas State demand index base shifted")
        frames.append(pd.DataFrame({"DATE": dates, "PROTEIN": protein,
                                    "SERIES": "Retail demand index", "UNIT": "Jan 1988 = 100",
                                    "VALUE": values}))
    return pd.concat(frames, ignore_index=True).dropna(subset=["DATE", "VALUE"])


def run():
    key = get_api_key("BLS_API_KEY")
    year = pd.Timestamp.now(tz=ZoneInfo("America/New_York")).year
    retail = pd.DataFrame(
        (row for first in range(1990, year + 1, 20) for row in get_bls(first, min(first + 19, year), key)),
        columns=COLUMNS,
    )
    if set(retail["SERIES"]) != {item for _, item in PRICES.values()}:
        raise ValueError("Missing BLS retail price series")
    # Projected use and retail prices answer different questions. The K-State
    # quantity/real-price model is a third, separately labeled demand measure.
    response = requests.get(KSU, timeout=(8, 30))
    response.raise_for_status()
    demand = parse_demand(response.text)
    frame = pd.concat([retail, demand], ignore_index=True)
    if frame.duplicated(["DATE", "PROTEIN", "SERIES"]).any():
        raise ValueError("Duplicate monthly retail observation")
    return frame.sort_values(["DATE", "PROTEIN", "SERIES"])


if __name__ == "__main__":
    data = run()
    print(f"{OUTPUT}: {len(data)} rows -> {save_dataset(data, OUTPUT)}")

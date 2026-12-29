"""US monthly fresh-produce imports from Census International Trade data."""
from __future__ import annotations

from datetime import date
import os

import pandas as pd
from dotenv import load_dotenv

from import_utils import _ensure_utils_import  # bootstrap when run as a script
from produce_sources.common import get, publish

IMPORTS_URL = "https://api.census.gov/data/timeseries/intltrade/imports/hs"
# These are headings, intentionally not a claim that every HS10 item is a single fruit.
PRODUCTS = {
    "avocado": "080440*", "mango_guava_mangosteen": "080450*",
    "vaccinium_fruit": "081040*", "papaya": "080720*", "tomato": "0702*",
}
FIELDS = ["I_COMMODITY", "I_COMMODITY_LDESC", "GEN_VAL_MO", "CON_VAL_MO", "GEN_CIF_MO",
          "GEN_QY1_MO", "UNIT_QY1", "CTY_CODE", "CTY_NAME", "COMM_LVL", "time"]


def parse_imports(payload: list, product_group: str) -> pd.DataFrame:
    """Turn a Census array response into country/HS10 observations.

    Census emits regional and world totals beside countries; its individual-country
    codes begin with 1 through 7, which excludes the 0000/world and aggregate rows.
    """
    if not payload or len(payload) < 2:
        return pd.DataFrame()
    df = pd.DataFrame(payload[1:], columns=payload[0])
    # The Census API occasionally repeats requested field names in its header.
    # Keep the first occurrence rather than letting pandas return a 2-D column.
    df = df.loc[:, ~df.columns.duplicated()].copy()
    if not set(FIELDS).issubset(df.columns):
        return pd.DataFrame()
    code = df["CTY_CODE"].astype(str).str.strip()
    df = df[code.str.fullmatch(r"[1-7]\d{3}", na=False)].copy()
    df = df[df["I_COMMODITY"].astype(str).str.fullmatch(r"\d{10}", na=False)].copy()
    df = df[df["UNIT_QY1"].astype(str).str.upper().eq("KG")].copy()
    if df.empty:
        return df
    result = pd.DataFrame({
        "DATE": df["time"].astype(str) + "-01",
        "PRODUCT_GROUP": product_group,
        "HS10": df["I_COMMODITY"].astype(str),
        "DESCRIPTION": df["I_COMMODITY_LDESC"].astype(str),
        "COUNTRY_CODE": code.loc[df.index],
        "COUNTRY": df["CTY_NAME"].astype(str),
        "COMM_LVL": df["COMM_LVL"].astype(str),
        "QUANTITY_UNIT": "KG",
        "VALUE_USD": pd.to_numeric(df["GEN_VAL_MO"], errors="coerce"),
        "CONSUMPTION_VALUE_USD": pd.to_numeric(df["CON_VAL_MO"], errors="coerce"),
        "CIF_VALUE_USD": pd.to_numeric(df["GEN_CIF_MO"], errors="coerce"),
        "QUANTITY_KG": pd.to_numeric(df["GEN_QY1_MO"], errors="coerce"),
    })
    result["UNIT_VALUE_USD_KG"] = result["VALUE_USD"].div(result["QUANTITY_KG"].where(result["QUANTITY_KG"] > 0))
    # Census structural zeros are emitted for unavailable combinations. A positive
    # value with zero quantity is retained because it is a reported value, not a
    # zero observation suitable for deletion.
    result = result.dropna(subset=["DATE", "VALUE_USD"])
    return result[~((result["VALUE_USD"] == 0) & (result["QUANTITY_KG"] == 0))].copy()


def fetch_imports(start: str = "2020-01", end: str | None = None) -> pd.DataFrame:
    """Fetch all approved product headings, with one request per heading."""
    end = end or date.today().strftime("%Y-%m")
    load_dotenv(__import__('pathlib').Path(__file__).resolve().parents[1] / '.env')
    frames = []
    for group, commodity in PRODUCTS.items():
        # `time` is returned by this Census timeseries endpoint but is not valid
        # in its `get=` variable list.
        params = {"get": ",".join(field for field in FIELDS if field != "time"), "I_COMMODITY": commodity, "COMM_LVL": "HS10",
                  "time": f"from {start} to {end}"}
        key = os.getenv("US_CENSUS_API_KEY")
        if key:
            params["key"] = key
        payload = get(IMPORTS_URL, params=params).json()
        frame = parse_imports(payload, group)
        if frame.empty:
            raise RuntimeError(f"Census returned no usable KG country data for {group}")
        frames.append(frame)
    return pd.concat(frames, ignore_index=True)


def run() -> pd.DataFrame:
    data = fetch_imports()
    return publish(data, "US_PRODUCE_TRADE_MONTHLY",
                   keys=["DATE", "PRODUCT_GROUP", "HS10", "COUNTRY_CODE", "QUANTITY_UNIT"],
                   numeric=["VALUE_USD", "CONSUMPTION_VALUE_USD", "CIF_VALUE_USD", "QUANTITY_KG", "UNIT_VALUE_USD_KG"],
                   source="US Census International Trade imports/hs",
                   note="Country HS10 imports; quantity only where Census native unit is KG.")


if __name__ == "__main__":
    run()

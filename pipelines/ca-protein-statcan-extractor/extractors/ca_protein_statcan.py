"""
Canada protein production, consumption and cycle statistics (Statistics Canada, keyless WDS API).

Source: Statistics Canada Web Data Service full-table CSV downloads
    https://www150.statcan.gc.ca/t1/wds/rest/getFullTableDownloadCSV/{pid}/en
Tables (national "Canada" rows unless stated):
    32-10-0054  Food available in Canada (kg per person per year; annual, 1960+)
    32-10-0125  Cattle and calves, farm and meat production (annual)
    32-10-0126  Hogs, sheep and lambs, farm and meat production (annual)
    32-10-0117  Production and disposition of poultry meat (annual)
    32-10-0130  Number of cattle by class, all cattle operations (Jan 1 / Jul 1)
    32-10-0160  Hogs on farms by class (Jan 1 / Jul 1; Jan 1 is the Dec-31 count)
    32-10-0139  Supply and disposition of cattle (half-years)
    32-10-0200  Supply and disposition of hogs (half-years)
    32-10-0201  Sows bred to farrow, sows farrowed, pigs born (half-years)
    32-10-0120  Placements of chicks and turkey poults (monthly)
    32-10-0121  Production and disposition of eggs (monthly)
    32-10-0122  Stocks of frozen poultry meat (monthly, first of month)
    32-10-0077  Farm product prices, livestock (monthly, by province; no national row)

All values are converted to base units (StatCan's SCALAR_FACTOR applied):
head, tonnes (from kilograms or tonnes), birds, eggs, dozens, CAD.

Outputs:
    CA_PROTEIN_CONSUMPTION_ANNUAL.csv    date, year, commodity, basis, kg_per_capita
    CA_PROTEIN_PRODUCTION_ANNUAL.csv     date, year, species, item, unit, value
    CA_LIVESTOCK_INVENTORY.csv           date, species, category, head
    CA_LIVESTOCK_SUPPLY_DISPOSITION.csv  date (half start), period (H1/H2), species, item, head
    CA_POULTRY_EGGS_MONTHLY.csv          date, group (placements/eggs/storage), item, unit, value
    CA_LIVESTOCK_FARM_PRICES_MONTHLY.csv date, geo, product, unit, price

Usage:
    python extractors/ca_protein_statcan.py --csv-only   # fetch + save CSVs only
    python extractors/ca_protein_statcan.py              # pipeline entry (CSVs + offline_io hook)
"""
import io
import logging
import re
import sys
import time
import zipfile
from pathlib import Path

import pandas as pd
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
from import_utils import save_dataset  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)

WDS = "https://www150.statcan.gc.ca/t1/wds/rest/getFullTableDownloadCSV/{pid}/en"

CONSUMPTION_FILE = "CA_PROTEIN_CONSUMPTION_ANNUAL.csv"
PRODUCTION_FILE = "CA_PROTEIN_PRODUCTION_ANNUAL.csv"
INVENTORY_FILE = "CA_LIVESTOCK_INVENTORY.csv"
SUPPLY_FILE = "CA_LIVESTOCK_SUPPLY_DISPOSITION.csv"
POULTRY_FILE = "CA_POULTRY_EGGS_MONTHLY.csv"
PRICES_FILE = "CA_LIVESTOCK_FARM_PRICES_MONTHLY.csv"

PROTEIN_COMMODITY = re.compile(r"^(Beef|Veal|Pork|Chicken|Turkey|Eggs)\b")
SCALE = {"units": 1, "tens": 10, "hundreds": 100, "thousands": 1_000, "millions": 1_000_000}


def fetch_table(pid: str) -> pd.DataFrame:
    """Full table as a DataFrame; VALUE converted to base units via SCALAR_FACTOR."""
    last = None
    for attempt in range(1, 4):
        try:
            meta = requests.get(WDS.format(pid=pid), timeout=60)
            meta.raise_for_status()
            url = meta.json()["object"]
            z = requests.get(url, timeout=(30, 300))
            z.raise_for_status()
            with zipfile.ZipFile(io.BytesIO(z.content)) as zf:
                df = pd.read_csv(zf.open(f"{pid}.csv"), low_memory=False)
            df["VALUE"] = pd.to_numeric(df["VALUE"], errors="coerce") * df["SCALAR_FACTOR"].str.lower().map(SCALE).fillna(1)
            logger.info(f"{pid}: {len(df)} rows, {df['REF_DATE'].min()}..{df['REF_DATE'].max()}")
            return df
        except (requests.RequestException, ValueError, KeyError, zipfile.BadZipFile) as exc:
            last = exc
            logger.warning(f"{pid} attempt {attempt}: {exc}")
            time.sleep(5 * attempt)
    raise RuntimeError(f"Statistics Canada table {pid} unavailable: {last}")


def _to_base_unit(value: pd.Series, uom: pd.Series) -> tuple[pd.Series, pd.Series]:
    """Kilograms of meat -> tonnes; everything else unchanged."""
    kg = uom.eq("Kilograms")
    return value.where(~kg, value / 1e3), uom.where(~kg, "Tonnes")


def build_consumption(t54: pd.DataFrame) -> pd.DataFrame:
    df = t54[(t54["GEO"] == "Canada") & t54["Commodity"].str.match(PROTEIN_COMMODITY)
             & ~t54["Commodity"].str.startswith("Eggplant")]
    out = pd.DataFrame({"year": df["REF_DATE"].astype(int), "commodity": df["Commodity"],
                        "basis": df["Food categories"], "kg_per_capita": df["VALUE"]}).dropna(subset=["kg_per_capita"])
    out.insert(0, "date", pd.to_datetime(out["year"].astype(str) + "-01-01"))
    return out


def build_production(t125: pd.DataFrame, t126: pd.DataFrame, t117: pd.DataFrame) -> pd.DataFrame:
    frames = []
    for t in (t125, t126):
        df = t[(t["GEO"] == "Canada") & t["Livestock"].isin(["Cattle", "Calves", "Hogs"])]
        val, unit = df["VALUE"], df["UOM"]
        # average dressed weights stay in kg per head; aggregate weights become tonnes
        is_avg = df["Livestock estimates"].str.startswith("Average")
        conv_val, conv_unit = _to_base_unit(val, unit)
        frames.append(pd.DataFrame({
            "year": df["REF_DATE"].astype(int), "species": df["Livestock"].str.lower(),
            "item": df["Livestock estimates"],
            "unit": unit.where(is_avg, conv_unit).replace({"Kilograms": "Kilograms per head"}),
            "value": val.where(is_avg, conv_val)}))
    df = t117[(t117["GEO"] == "Canada") & (t117["Production and disposition"] == "Production, total")
              & t117["Commodity"].isin(["Chicken (including stewing hen)", "Turkey"])]
    val, unit = _to_base_unit(df["VALUE"], df["UOM"])
    frames.append(pd.DataFrame({
        "year": df["REF_DATE"].astype(int),
        "species": df["Commodity"].map({"Chicken (including stewing hen)": "chicken", "Turkey": "turkey"}),
        "item": "Production, " + df["Estimates"].str.lower(), "unit": unit, "value": val}))
    out = pd.concat(frames, ignore_index=True).dropna(subset=["value"])
    out.insert(0, "date", pd.to_datetime(out["year"].astype(str) + "-01-01"))
    return out


def build_inventory(t130: pd.DataFrame, t160: pd.DataFrame) -> pd.DataFrame:
    survey = {"At January 1": "01-01", "At July 1": "07-01"}
    c = t130[(t130["GEO"] == "Canada") & (t130["Farm type"] == "On all cattle operations")]
    h = t160[t160["GEO"] == "Canada"]
    out = pd.concat([
        pd.DataFrame({"date": c["REF_DATE"].astype(str) + "-" + c["Survey date"].map(survey),
                      "species": "cattle", "category": c["Livestock"], "head": c["VALUE"]}),
        pd.DataFrame({"date": h["REF_DATE"].astype(str) + "-" + h["Survey date"].map(survey),
                      "species": "hogs", "category": h["Livestock"], "head": h["VALUE"]}),
    ], ignore_index=True).dropna(subset=["head"])
    out["date"] = pd.to_datetime(out["date"])
    return out


def build_supply(t139: pd.DataFrame, t200: pd.DataFrame, t201: pd.DataFrame) -> pd.DataFrame:
    half = {"January to June": ("01-01", "H1"), "July to December": ("07-01", "H2")}
    frames = []
    for t, species, item_col in ((t139, "cattle", "Supply and disposition of cattle"),
                                 (t200, "hogs", "Supply and disposition of hogs"),
                                 (t201, "hogs", "Livestock")):
        df = t[t["GEO"] == "Canada"]
        frames.append(pd.DataFrame({
            "date": df["REF_DATE"].astype(str) + "-" + df["Survey date"].map(lambda s: half[s][0]),
            "period": df["Survey date"].map(lambda s: half[s][1]),
            "species": species, "item": df[item_col], "head": df["VALUE"]}))
    out = pd.concat(frames, ignore_index=True).dropna(subset=["head"])
    out["date"] = pd.to_datetime(out["date"])
    return out


def build_poultry_eggs(t120: pd.DataFrame, t121: pd.DataFrame, t122: pd.DataFrame) -> pd.DataFrame:
    egg_items = {
        "Average number of layers": "Average number of layers",
        "Production of eggs in shell  [116111]": "Production of eggs in shell",
        "Farm price of eggs sold for consumption": "Farm price of eggs sold for consumption",
        "Average prices of eggs sold for consumption": "Average price of eggs sold for consumption",
    }
    storage_items = ["Chickens, total", "Chicken cuts, total", "Processed chicken, total", "Turkeys, total",
                     "All poultry meat, total"]
    p = t120[t120["GEO"] == "Canada"]
    e = t121[(t121["GEO"] == "Canada") & t121["Production and disposition"].isin(egg_items)]
    s = t122[(t122["GEO"] == "Canada") & t122["Commodity"].isin(storage_items)]
    out = pd.concat([
        pd.DataFrame({"date": p["REF_DATE"], "group": "placements", "item": p["Commodity"],
                      "unit": p["UOM"], "value": p["VALUE"]}),
        pd.DataFrame({"date": e["REF_DATE"], "group": "eggs", "item": e["Production and disposition"].map(egg_items),
                      "unit": e["UOM"], "value": e["VALUE"]}),
        pd.DataFrame({"date": s["REF_DATE"], "group": "storage", "item": s["Commodity"],
                      "unit": s["UOM"], "value": s["VALUE"]}),
    ], ignore_index=True).dropna(subset=["value"])
    out["date"] = pd.to_datetime(out["date"] + "-01")
    return out


def build_prices(t77: pd.DataFrame) -> pd.DataFrame:
    products = {
        "Cattle for slaughter [11111111]": "Cattle for slaughter", "Calves for slaughter [111111211]": "Calves for slaughter",
        "Cattle for feeding [11111112]": "Cattle for feeding", "Calves for feeding [11111122]": "Calves for feeding",
        "Hogs [111121]": "Hogs", "Chickens for meat [11113131]": "Chickens for meat",
        "Turkeys for meat [111132211]": "Turkeys for meat", "Eggs in shell [116111]": "Eggs in shell",
    }
    df = t77[t77["Farm products"].isin(products)]
    out = pd.DataFrame({"date": pd.to_datetime(df["REF_DATE"] + "-01"), "geo": df["GEO"],
                        "product": df["Farm products"].map(products), "unit": df["UOM"],
                        "price": df["VALUE"]}).dropna(subset=["price"])
    return out


def _save(df: pd.DataFrame, filename: str, sort: list[str]):
    out = df.sort_values(sort).reset_index(drop=True).copy()
    out["date"] = out["date"].dt.strftime("%Y-%m-%d")
    for c in out.select_dtypes("float").columns:
        out[c] = out[c].round(4)
    path = save_dataset(out, filename, index=False)
    logger.info(f"Saved {len(out)} rows to {path}")


def extract() -> dict[str, pd.DataFrame]:
    t = {pid: fetch_table(pid) for pid in ["32100054", "32100125", "32100126", "32100117", "32100130",
                                           "32100160", "32100139", "32100200", "32100201", "32100120",
                                           "32100121", "32100122", "32100077"]}
    out = {
        CONSUMPTION_FILE: (build_consumption(t["32100054"]), ["date", "commodity", "basis"]),
        PRODUCTION_FILE: (build_production(t["32100125"], t["32100126"], t["32100117"]), ["date", "species", "item"]),
        INVENTORY_FILE: (build_inventory(t["32100130"], t["32100160"]), ["date", "species", "category"]),
        SUPPLY_FILE: (build_supply(t["32100139"], t["32100200"], t["32100201"]), ["date", "species", "item"]),
        POULTRY_FILE: (build_poultry_eggs(t["32100120"], t["32100121"], t["32100122"]), ["date", "group", "item"]),
        PRICES_FILE: (build_prices(t["32100077"]), ["date", "geo", "product"]),
    }
    for name, (df, sort) in out.items():
        _save(df, name, sort)
    return {name: df for name, (df, _) in out.items()}


def run():
    """Fetch, save CSVs and pass headline inventories to the offline_io hook (pipeline entry point)."""
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from offline_io import track_run, record_series  # noqa: E402

    with track_run("ca_protein_statcan") as stats:
        out = extract()
        inv = out[INVENTORY_FILE]
        inv = inv[inv["category"].isin(["Total cattle", "Beef cows", "Hogs, total", "Sows and gilts, 6 months and over"])]
        db = inv.assign(date=inv["date"].dt.date, value=inv["head"])
        db["dims"] = [{"species": s, "category": c} for s, c in zip(db["species"], db["category"])]
        res = record_series(db[["date", "value", "dims"]], series_id="CA_LIVESTOCK_INVENTORY", run_id=stats["run_id"])
        stats["rows_written"] += res.rows_written
        stats["rows_added"] += res.rows_added
        stats["rows_revised"] += res.rows_revised
        return out


if __name__ == "__main__":
    if "--csv-only" in sys.argv:
        extract()
    else:
        run()

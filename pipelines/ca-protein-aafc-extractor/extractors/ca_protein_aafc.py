"""
Canada weekly protein slaughter and meat trade volumes (Agriculture and Agri-Food Canada open data).

Source: AAFC market-information open data files (Open Government Licence - Canada),
listed on open.canada.ca and served as full-history CSVs from https://od-do.agr.gc.ca/:
    WeeklyRedMeatSlaughter_AbattageAnimauxViandeRougeHebdomadaire.csv
        federally inspected slaughter, head, by class:
        cattle (steers, heifers, cows, bulls), calves (male, female),
        hogs (market hogs, sows, boars), sheep/lambs. 1997+.
    WeeklyPoultrySlaughter_AbattageVolailleHebdomadaire.csv
        federally/provincially registered poultry slaughter by bird origin x
        slaughter province x weight class: head, live kg, eviscerated kg.
        Chicken, turkey, mature chicken (fowl), duck, goose. 2005+.
        Rows are additive (no embedded totals; "Canada" only appears for
        species reported nationally), so national = sum of all rows.
    MeatImportExport_ImportationExportationViande.csv
        weekly trade volumes (kg) from CFIA certification, by species,
        product category, fresh/frozen/processed and country (ISO-2).
        Exports cover poultry only; imports cover every species. 2016+.
All three are refreshed weekly (week ending Saturday) with about a one-week lag.

The weekly red-meat "Total Approved Hogs Slaughtered" category is a zero
placeholder since 2020 and is dropped. Head counts are federally inspected
only (provincially inspected plants are ~5% of cattle and ~2% of hogs).

Outputs:
    CA_SLAUGHTER_WEEKLY.csv
        date (week ending), species (cattle, calves, hogs, sheep_lambs, chicken,
        turkey, mature_chicken, duck, goose), category, head,
        live_weight_t, eviscerated_t (poultry only)
    CA_MEAT_TRADE_WEEKLY.csv
        date (week ending), flow (import/export), species, category,
        state (fresh/chilled, frozen, processed...), country_iso2, volume_t

Usage:
    python extractors/ca_protein_aafc.py --csv-only   # fetch + save CSVs only
    python extractors/ca_protein_aafc.py              # pipeline entry (CSVs + offline_io hook)
"""
import io
import logging
import sys
from pathlib import Path

import pandas as pd
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
from import_utils import save_dataset  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)

BASE = "https://od-do.agr.gc.ca/"
RED_MEAT = "WeeklyRedMeatSlaughter_AbattageAnimauxViandeRougeHebdomadaire.csv"
POULTRY = "WeeklyPoultrySlaughter_AbattageVolailleHebdomadaire.csv"
TRADE = "MeatImportExport_ImportationExportationViande.csv"
SLAUGHTER_FILE = "CA_SLAUGHTER_WEEKLY.csv"
TRADE_FILE = "CA_MEAT_TRADE_WEEKLY.csv"

SPECIES = {"Cattle": "cattle", "Calves": "calves", "Hogs": "hogs", "Sheep/Lamb": "sheep_lambs",
           "Chicken": "chicken", "Turkey": "turkey", "Mature Chicken": "mature_chicken", "Duck": "duck",
           "Goose": "goose"}
TRADE_SPECIES = {"Beef": "beef", "Veal": "veal", "Pork": "pork", "Chicken": "chicken", "Turkey": "turkey",
                 "Mature Chicken": "mature_chicken", "Lamb": "lamb", "Mutton": "mutton", "Goat": "goat",
                 "Ducks/Geese": "ducks_geese", "Bison/Buffalo": "bison", "Horsemeat": "horsemeat"}


def _download(name: str, **read_kw) -> pd.DataFrame:
    last = None
    for attempt in range(1, 4):
        try:
            r = requests.get(BASE + name, timeout=(30, 300))
            r.raise_for_status()
            df = pd.read_csv(io.BytesIO(r.content), encoding="utf-8-sig", low_memory=False, **read_kw)
            for c in df.select_dtypes("object"):
                df[c] = df[c].str.strip()
            logger.info(f"{name}: {len(df)} rows, through {df['EndDt_DtFin'].max()}")
            return df
        except (requests.RequestException, ValueError) as exc:
            last = exc
            logger.warning(f"{name} attempt {attempt}: {exc}")
    raise RuntimeError(f"Could not download {name}: {last}")


def build_red_meat(raw: pd.DataFrame) -> pd.DataFrame:
    df = raw[raw["CtgryEn_CtgrieAn"] != "Total Approved Hogs Slaughtered"]
    out = pd.DataFrame({
        "date": pd.to_datetime(df["EndDt_DtFin"]),
        "species": df["MjrCmdtyEn_PrdtPrncplAn"].map(SPECIES),
        "category": df["CtgryEn_CtgrieAn"],
        "head": pd.to_numeric(df["NumHd_NmbTetes"], errors="coerce"),
    }).dropna(subset=["species"])
    out = out.groupby(["date", "species", "category"], as_index=False)["head"].sum(min_count=1)
    out["live_weight_t"] = float("nan")
    out["eviscerated_t"] = float("nan")
    return out


def build_poultry(raw: pd.DataFrame) -> pd.DataFrame:
    df = pd.DataFrame({
        "date": pd.to_datetime(raw["EndDt_DtFin"]),
        "species": raw["MjrCmdtyEn_PrdtPrncplAn"].map(SPECIES),
        "head": pd.to_numeric(raw["NumHd_NmbTetes"], errors="coerce"),
        "live_weight_t": pd.to_numeric(raw["LvWt_PdsVif"], errors="coerce") / 1e3,
        "eviscerated_t": pd.to_numeric(raw["EviWt_PdsEvi"], errors="coerce") / 1e3,
    }).dropna(subset=["species"])
    out = df.groupby(["date", "species"], as_index=False)[["head", "live_weight_t", "eviscerated_t"]].sum(min_count=1)
    out.insert(2, "category", "All")
    return out


def build_trade(raw: pd.DataFrame) -> pd.DataFrame:
    out = pd.DataFrame({
        "date": pd.to_datetime(raw["EndDt_DtFin"]),
        "flow": raw["TrdTpEn_TpCmmEn"].str.lower(),
        "species": raw["MjrCmdtyEn_PrdtPrncplAn"].map(TRADE_SPECIES).fillna(raw["MjrCmdtyEn_PrdtPrncplAn"].str.lower()),
        "category": raw["CtgryEn1_CtgrieAn1"],
        "state": raw["CtgryEn2_CtgrieAn2"].fillna(""),
        # Blank origin -> XX (unspecified). Namibia is ISO-2 "NA", which CSV readers
        # take as missing; the registry contract allows that key to read back empty.
        "country_iso2": raw["ISOCntry_ISOPys"].fillna("").replace("", "XX"),
        "volume_t": pd.to_numeric(raw["Weight_Poids"], errors="coerce") / 1e3,
    })
    keys = ["date", "flow", "species", "category", "state", "country_iso2"]
    return out.groupby(keys, as_index=False)["volume_t"].sum(min_count=1)


def _save(df: pd.DataFrame, filename: str, sort: list[str]):
    out = df.sort_values(sort).reset_index(drop=True).copy()
    out["date"] = out["date"].dt.strftime("%Y-%m-%d")
    for c in out.select_dtypes("float").columns:
        out[c] = out[c].round(4)
    path = save_dataset(out, filename, index=False)
    logger.info(f"Saved {len(out)} rows to {path}")


def extract() -> dict[str, pd.DataFrame]:
    slaughter = pd.concat([build_red_meat(_download(RED_MEAT)), build_poultry(_download(POULTRY))],
                          ignore_index=True)
    # Country codes include Namibia ("NA"), which pandas' default NA parsing would turn into NaN.
    trade_raw = _download(TRADE, keep_default_na=False, na_values={"Weight_Poids": [""]})
    trade = build_trade(trade_raw)
    _save(slaughter, SLAUGHTER_FILE, ["date", "species", "category"])
    _save(trade, TRADE_FILE, ["date", "flow", "species", "category", "state", "country_iso2"])
    return {"slaughter": slaughter, "trade": trade}


def run():
    """Fetch, save CSVs and pass national weekly totals to the offline_io hook (pipeline entry point)."""
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from offline_io import track_run, record_series  # noqa: E402

    with track_run("ca_protein_aafc") as stats:
        out = extract()
        s = out["slaughter"].groupby(["date", "species"], as_index=False)["head"].sum(min_count=1)
        db = s.assign(date=s["date"].dt.date, value=s["head"]).dropna(subset=["value"])
        db["dims"] = [{"species": sp, "metric": "head"} for sp in db["species"]]
        res = record_series(db[["date", "value", "dims"]], series_id="CA_SLAUGHTER_WEEKLY", run_id=stats["run_id"])
        stats["rows_written"] += res.rows_written
        stats["rows_added"] += res.rows_added
        stats["rows_revised"] += res.rows_revised
        return out


if __name__ == "__main__":
    if "--csv-only" in sys.argv:
        extract()
    else:
        run()

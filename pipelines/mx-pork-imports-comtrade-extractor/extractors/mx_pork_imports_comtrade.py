"""
Mexico's monthly pork imports by origin country and cut (Mexican customs data via UN Comtrade).

Source: UN Comtrade public preview API (keyless), reporter Mexico (M49 484),
flow M (imports), every partner, customs procedure C00, all transport modes.
Mexico files these from its customs (SAT/ANAM) records, as also published by
INEGI/SE. Values are Comtrade's primaryValue, which for Mexico is the FOB
value in USD (Mexico values imports FOB at the border); weights are net kg.
One call per month covers all 16 HS-6 codes and every origin (~30-60 records).

HS-6 codes and the cut taxonomy used by the dashboard:
    0203.11 / 0203.21  carcasses and half-carcasses (fresh / frozen)
    0203.12 / 0203.22  hams, shoulders and cuts thereof, bone in (fresh / frozen)
                       -> the bulk of Mexico's imports: US/Canadian bone-in hams
    0203.19 / 0203.29  other cuts (boneless hams, loins, bellies, ribs, trimmings...)
    0206.30            edible pork offal, fresh/chilled
    0206.41 / 0206.49  frozen livers / other frozen offal (skins/rinds, feet, tongues...)
    0209.10            pig fat (back fat), unrendered
    0210.11/.12/.19    salted, dried or smoked: hams/shoulders, bellies (bacon), other
    1602.41/.42/.49    prepared/preserved: hams, shoulders, other (incl. sausages meat)
Finer US-origin cut detail (HS-10, e.g. processed vs not, tongues/feet/rinds)
is in US_GATS_TRADE_MONTHLY (US Census exports to Mexico) and is read
directly by the dashboard.

Output (long; partner-level rows only, the World total is the sum):
    MX_PORK_IMPORTS_MONTHLY.csv
        date (first day of month), year, month,
        partner_code (M49), partner_iso3, partner,
        hs6, cut, cut_group, state,
        volume_t (net tonnes), value_usd, price_usd_kg

History starts 2021-07. Before that Comtrade carries Mexico's monthly data only
as estimated aggregates with whole HS codes missing in many months (e.g. 2016-04
has only 0203.29, ~23 kt against ~90 kt in a complete month), so earlier
months are not comparable. For the earlier US share of the flow, use the
US-reported series in US_GATS_TRADE_MONTHLY (2020+).

Publication lag: Mexico's months reach Comtrade ~3-4 months after month end
(Aug-2026 was available mid-December 2026). Re-runs refetch the trailing 12
months plus any missing month (~13 calls). A cold backfill from 2021-07 is
~65 calls; run it by hand with a larger quota budget:
    python extractors/mx_pork_imports_comtrade.py --csv-only --max-quota-wait 3600

Usage:
    python extractors/mx_pork_imports_comtrade.py --csv-only   # fetch + save CSV only
    python extractors/mx_pork_imports_comtrade.py              # pipeline entry (CSV + offline_io hook)
"""
import logging
import os
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from comtrade_client import ComtradePreviewClient, MonthlyPanel, record_weight_kg  # noqa: E402
from import_utils import get_datasets_dir, save_dataset  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)

FILENAME = "MX_PORK_IMPORTS_MONTHLY.csv"
REPORTER = 484
START = os.getenv("COMTRADE_START", "2021-07")  # first month from which Comtrade's Mexico series is complete (see docstring)

# hs6 -> (cut, cut_group, state)
PRODUCTS = {
    "020311": ("Carcasses", "Carcasses", "fresh"),
    "020312": ("Hams & shoulders, bone-in", "Hams & shoulders (bone-in)", "fresh"),
    "020319": ("Other cuts", "Other cuts", "fresh"),
    "020321": ("Carcasses", "Carcasses", "frozen"),
    "020322": ("Hams & shoulders, bone-in", "Hams & shoulders (bone-in)", "frozen"),
    "020329": ("Other cuts", "Other cuts", "frozen"),
    "020630": ("Offal", "Offal", "fresh"),
    "020641": ("Livers", "Offal", "frozen"),
    "020649": ("Other offal (skins, feet, tongues...)", "Offal", "frozen"),
    "020910": ("Pig fat", "Fat", "fresh/frozen"),
    "021011": ("Hams & shoulders, cured", "Cured & prepared", "cured"),
    "021012": ("Bellies (bacon), cured", "Cured & prepared", "cured"),
    "021019": ("Other cured", "Cured & prepared", "cured"),
    "160241": ("Prepared hams", "Cured & prepared", "prepared"),
    "160242": ("Prepared shoulders", "Cured & prepared", "prepared"),
    "160249": ("Other prepared pork", "Cured & prepared", "prepared"),
}
COLUMNS = ["date", "year", "month", "partner_code", "partner_iso3", "partner", "hs6", "cut",
           "cut_group", "state", "volume_t", "value_usd", "price_usd_kg"]


def parse_records(records: list[dict], period: str, partners: dict[int, tuple[str, str]]) -> pd.DataFrame:
    """Raw Comtrade records for one month -> long partner x HS-6 rows (World rows dropped)."""
    rows = []
    for r in records:
        hs6 = str(r.get("cmdCode"))
        pc = int(r.get("partnerCode") or 0)
        if hs6 not in PRODUCTS or pc == 0:
            continue
        cut, group, state = PRODUCTS[hs6]
        name, iso3 = partners.get(pc, (r.get("partnerDesc") or str(pc), r.get("partnerISO") or ""))
        kg = record_weight_kg(r)
        rows.append({"partner_code": pc, "partner_iso3": iso3, "partner": name, "hs6": hs6, "cut": cut,
                     "cut_group": group, "state": state,
                     "volume_t": kg / 1e3 if kg else None, "value_usd": r.get("primaryValue")})
    df = pd.DataFrame(rows, columns=COLUMNS[3:12])
    df = (df.groupby(["partner_code", "partner_iso3", "partner", "hs6", "cut", "cut_group", "state"],
                     as_index=False)[["volume_t", "value_usd"]].sum(min_count=1))
    dt = pd.Timestamp(f"{period[:4]}-{period[4:]}-01")
    df.insert(0, "date", dt)
    df.insert(1, "year", dt.year)
    df.insert(2, "month", dt.month)
    df["price_usd_kg"] = (df["value_usd"] / (df["volume_t"] * 1e3)).where(df["volume_t"] > 0)
    return df[COLUMNS]


class MexicoPorkImportsExtractor:
    def __init__(self, max_quota_wait: int | None = None):
        self.client = ComtradePreviewClient(240 if max_quota_wait is None else max_quota_wait)

    def save_to_csv(self, df: pd.DataFrame):
        out = df.copy()
        out["date"] = pd.to_datetime(out["date"]).dt.strftime("%Y-%m-%d")
        out["hs6"] = out["hs6"].astype(str).str.zfill(6)
        out = out.sort_values(["date", "partner", "hs6"]).reset_index(drop=True)
        out[["volume_t", "price_usd_kg"]] = out[["volume_t", "price_usd_kg"]].astype(float).round(4)
        out["value_usd"] = out["value_usd"].astype(float).round(0)
        path = save_dataset(out[COLUMNS], FILENAME, index=False)
        logger.info(f"Saved {len(out)} rows to {path}")

    def extract(self) -> pd.DataFrame:
        partners = self.client.partner_names()
        panel = MonthlyPanel(
            self.client, START, Path(get_datasets_dir()) / FILENAME,
            fetch=lambda p: self.client.fetch_month(REPORTER, p, "M", list(PRODUCTS)),
            parse=lambda recs, p: parse_records(recs, p, partners),
            save=self.save_to_csv,
        )
        df = panel.run()
        df = df[pd.to_datetime(df["date"]) >= pd.Timestamp(START)].copy()
        df["hs6"] = df["hs6"].astype(str).str.zfill(6)
        self.save_to_csv(df)
        return df


def run(max_quota_wait: int | None = None):
    """Fetch, save CSV and pass monthly totals to the offline_io hook (pipeline entry point)."""
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from offline_io import track_run, record_series  # noqa: E402

    with track_run("mx_pork_imports_comtrade") as stats:
        df = MexicoPorkImportsExtractor(max_quota_wait).extract()
        tot = df.groupby("date", as_index=False)[["volume_t", "value_usd"]].sum(min_count=1)
        for metric in ["volume_t", "value_usd"]:
            db = tot.assign(date=pd.to_datetime(tot["date"]).dt.date, value=tot[metric]).dropna(subset=["value"])
            db["dims"] = [{"partner": "World", "metric": metric}] * len(db)
            res = record_series(db[["date", "value", "dims"]], series_id="MX_PORK_IMPORTS_MONTHLY",
                                run_id=stats["run_id"])
            stats["rows_written"] += res.rows_written
            stats["rows_added"] += res.rows_added
            stats["rows_revised"] += res.rows_revised
        return df


def _arg(name: str) -> int | None:
    if name in sys.argv:
        return int(sys.argv[sys.argv.index(name) + 1])
    return None


if __name__ == "__main__":
    wait_budget = _arg("--max-quota-wait")
    if "--csv-only" in sys.argv:
        MexicoPorkImportsExtractor(wait_budget).extract()
    else:
        run(wait_budget)

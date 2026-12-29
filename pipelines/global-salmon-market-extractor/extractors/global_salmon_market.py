"""Mowi quarterly market review, Kontali industry volumes and Mowi Feed economics.

Keep the units and growth rates as published for each period. The volume
table headers switch from GWT to WFE in Q3 2026. Do not splice tonnage.
"""

from pathlib import Path
import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup
import pandas as pd
import pymupdf
import requests

if __package__:
    from .import_utils import get_datasets_dir, save_dataset
else:
    from import_utils import get_datasets_dir, save_dataset

URL = "https://mowi.com/investors/reports/"
FILE = "GLOBAL_SALMON_MARKET_QUARTERLY.csv"
SUPPLY = {
    "Norway": "norway",
    "Scotland": "scotland",
    "Faroe Islands": "faroes",
    "Chile": "chile",
    "North America": "north_america",
    "Australia": "australia",
    "Other Europe": "other_europe",
    "Other": "other",
    "Total": "world",
}
DEMAND = {
    "EU + UK": "eu_uk",
    "USA": "usa",
    "Brazil": "brazil",
    "Japan": "japan",
    "China/Hong Kong": "china_hk",
    "Total Asia": "asia",
    "Total": "world",
}


def match(pattern, txt):
    found = re.search(pattern, txt, re.I)
    if not found:
        raise ValueError(f"Missing report field: {pattern}")
    return found.group(1)


def market_rows(txt, mapping, prefix):
    txt = re.sub(r"\((\d+\.\d+)\) *%", r"-\1 %", txt)
    row = {}
    for label, key in mapping.items():
        pattern = re.escape(label) + r" (\d{1,3} \d{3}) (-?\d+\.?\d*) *%"
        found = re.search(pattern, txt)
        if not found:
            raise ValueError(f"Missing {prefix} row: {label}")
        row[f"{prefix}_{key}_t"] = int(found[1].replace(" ", ""))
        row[f"{prefix}_{key}_yoy"] = float(found[2])
    return row


def parse(pages, url):
    market = " ".join(pages[3:7])
    supply = market[market.index("Supply Q") :]
    q = match(r"Supply Q([1-4] 20\d\d)", supply)
    stamp = pd.Period(f"{q[2:]}Q{q[0]}", freq="Q").end_time.date().isoformat()
    demand = market[market.index("EU + UK ") :]
    row = {"date": stamp, "basis": match(r"\b(GWT|WFE)\b", supply[:120]), "report_url": url}
    row.update(market_rows(supply, SUPPLY, "supply"))
    row.update(market_rows(demand, DEMAND, "demand"))
    total = sum(row[f"supply_{k}_t"] for k in SUPPLY.values() if k != "world")
    if abs(total - row["supply_world_t"]) > 500:
        raise ValueError(f"Inconsistent harvest breakdown in {stamp}")
    feed = next(p for p in pages if "feed sold volume" in p.lower())
    if f"Q{q}" not in feed[:80]:
        raise ValueError("Inconsistent quarter in Feed segment")
    row["feed_sales_eur_m"] = float(match(r"Operati(?:onal|ng) revenues? (\d+\.\d+)", feed))
    row["feed_sold_t"] = int(match(r"Feed sold volume \(tonnes\) (\d+ \d{3})", feed).replace(" ", ""))
    row["feed_ebit_eur_m"] = float(match(r"Operational EBIT (-?\d+\.\d+)", feed))
    row["no_ref_eur_kg"] = float(match(r"Norway 1\) EUR (\d+\.\d+)", market))
    row["cl_fillet_usd_lb"] = float(match(r"Chile 2\) USD (\d+\.\d+)", market))
    row["cl_gwe_usd_kg"] = float(match(r"Chile, GWE 3\) USD (\d+\.\d+)", market))
    group = pages[1].split("Harvest volume (GWT) ")[-1]
    row["mowi_harvest_gwt"] = int(match(r"^(\d+ \d{3})", group).replace(" ", ""))
    for label, key in {
        "Total": "group",
        "Norway": "norway",
        "Scotland": "scotland",
        "Chile": "chile",
        "Canada": "canada",
    }.items():
        row[f"mowi_{key}_ebit_kg"] = float(match(label + r" (?:\d+\) )?(-?\d+\.\d+)", group))
    return row


def download(url):
    response = requests.get(url, timeout=(12, 95))
    response.raise_for_status()
    return response.content


def run():
    prior = Path(get_datasets_dir()) / FILE
    saved = pd.read_csv(prior).to_dict("records") if prior.exists() else []
    latest = max((s["date"] for s in saved), default="")
    known = {s["report_url"] for s in saved if s["date"] != latest}
    html = BeautifulSoup(download(URL), "html.parser")
    links = dict.fromkeys(urljoin(URL, a["href"]) for a in html.select("a[href]"))
    for url in links:
        if url in known or not re.search(r"/20(?:2[3-9]|[3-9]\d)/\d+/[^/]*q[1-4][^/]*\.pdf$", url, re.I):
            continue
        if "report" not in url.lower():
            continue
        with pymupdf.open(stream=download(url), filetype="pdf") as pdf:
            pages = [" ".join(pdf[i].get_text().split()) for i in range(min(18, len(pdf)))]
        saved.append(parse(pages, url))
    df = pd.DataFrame(saved).drop_duplicates("date", keep="last").sort_values("date")
    periods = pd.PeriodIndex(df.date, freq="Q")
    if not periods.equals(pd.period_range("2023Q1", periods.max(), freq="Q")):
        raise ValueError("Missing quarter in Mowi history")
    save_dataset(df, FILE, index=False)
    return df


if __name__ == "__main__":
    run()

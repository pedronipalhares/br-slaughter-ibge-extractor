"""Weekly US calf/fed-cattle price ratio, mirroring the Brazil cycle indicator.

This is a relative-price indicator, not cow-calf accounting profit. Calves are
Oklahoma M&L 1 ordinary steer lots, with fixed 50/50 weights on 500–550 and
550–600 lb quotes. Finished steers are five-area negotiated live FOB, all grades.
Both prices are USD per live hundredweight. The joins use reference Mondays:
AMS 1831's report_date versus AMS 2477's explicitly reported week-ending Sunday.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pdfplumber
import requests
from dotenv import load_dotenv

from import_utils import get_datasets_dir, save_dataset
from utils.atomic_io import atomic_json

CALF_URL = "https://marsapi.ams.usda.gov/services/v1.2/reports/1831"
FED_URL = "https://www.ams.usda.gov/mnreports/ams_2477.pdf"
CALF_FILE = "US_CALF_AUCTION_WEEKLY.csv"
FED_FILE = "US_FED_STEER_PRICE_WEEKLY.csv"
CYCLE_FILE = "US_CALF_CATTLE_CYCLE_WEEKLY.csv"
RATIO_FILE = "US_CALF_CATTLE_PRICE_RATIO.csv"
BOOTSTRAP_FILE = "US_AMS_CATTLE_DIRECT_SLAUGHTER_2477.csv"
START = date(2025, 1, 1)
VERSION = "1.0"
CALF_KEYS = ["DATE", "SEX", "WEIGHT_LOW_LB", "WEIGHT_HIGH_LB"]


def number(s: pd.Series) -> pd.Series:
    return pd.to_numeric(s.astype("string").str.replace(",", "", regex=False), errors="raise")


def calf_prices(payload: list[dict], *, today: date) -> pd.DataFrame:
    if not isinstance(payload, list):
        raise ValueError("AMS 1831 did not return report sections")
    raw = pd.DataFrame([r for s in payload for r in s.get("results", [])])
    required = {"report_date", "report_begin_date", "report_end_date", "published_date",
                "commodity", "class", "frame", "muscle_grade", "lot_desc", "final_ind",
                "price_unit", "weight_collect", "freight", "weight_break_low", "weight_break_high",
                "head_count", "avg_price", "avg_weight"}
    if required - set(raw):
        raise ValueError(f"Missing AMS columns: {sorted(required - set(raw))}")
    for col in ["weight_break_low", "weight_break_high", "head_count", "avg_price", "avg_weight"]:
        raw[col] = number(raw[col])
    # MARS uses the literal string 'None' for ordinary, unqualified lots.
    ordinary = raw.lot_desc.isna() | raw.lot_desc.astype("string").str.strip().isin(["", "None"])
    mask = (raw.commodity.eq("Feeder Cattle") & raw["class"].isin(["Steers", "Heifers"])
            & raw.frame.eq("Medium and Large") & raw.muscle_grade.eq("1") & ordinary
            & raw.final_ind.eq("Final") & raw.price_unit.eq("Per Cwt")
            & raw.weight_collect.eq("Actual") & raw.freight.eq("F.O.B.")
            & ((raw.weight_break_low.eq(500) & raw.weight_break_high.eq(550))
               | (raw.weight_break_low.eq(550) & raw.weight_break_high.eq(600))))
    d = raw[mask].copy()
    if d.empty:
        raise ValueError("No ordinary 500–600 lb M&L 1 calf prices")
    for c in ["report_date", "report_begin_date", "report_end_date"]:
        d[c] = pd.to_datetime(d[c], format="%m/%d/%Y", errors="raise")
    d["published_date"] = pd.to_datetime(d.published_date, format="%m/%d/%Y %H:%M:%S", errors="raise")
    if (d.report_date.dt.weekday != 0).any():
        raise ValueError("AMS 1831 reference date is no longer a Monday")
    if ((d.report_date.dt.date > today) | (d.published_date.dt.date > today)).any():
        raise ValueError("Future actual calf quote")
    # Retain the complete latest published version of each weekly report.
    latest = d.groupby("report_date").published_date.transform("max")
    d = d[d.published_date.eq(latest)].drop_duplicates()
    d = d.rename(columns={"report_date": "DATE", "class": "SEX", "weight_break_low": "WEIGHT_LOW_LB",
                          "weight_break_high": "WEIGHT_HIGH_LB", "head_count": "HEAD_COUNT",
                          "avg_price": "PRICE_USD_CWT", "avg_weight": "AVG_WEIGHT_LB",
                          "report_begin_date": "REPORT_BEGIN_DATE", "report_end_date": "REPORT_END_DATE",
                          "published_date": "PUBLISHED_AT"})
    if d.duplicated(CALF_KEYS).any():
        raise ValueError("Ambiguous duplicate calf price cells")
    if d[["PRICE_USD_CWT", "HEAD_COUNT", "AVG_WEIGHT_LB"]].isna().any(axis=None):
        raise ValueError("Missing calf price, weight or volume")
    if not np.isfinite(d[["PRICE_USD_CWT", "HEAD_COUNT", "AVG_WEIGHT_LB"]]).all(axis=None):
        raise ValueError("Non-finite calf observation")
    if (d.PRICE_USD_CWT <= 0).any() or (d.HEAD_COUNT <= 0).any():
        raise ValueError("Non-positive calf price or volume")
    if ((d.AVG_WEIGHT_LB < d.WEIGHT_LOW_LB) | (d.AVG_WEIGHT_LB > d.WEIGHT_HIGH_LB)).any():
        raise ValueError("Calf weights outside declared band")
    for c in ["DATE", "REPORT_BEGIN_DATE", "REPORT_END_DATE"]:
        d[c] = d[c].dt.strftime("%Y-%m-%d")
    d["PUBLISHED_AT"] = d.PUBLISHED_AT.dt.strftime("%Y-%m-%d %H:%M:%S")
    d["UNIT"] = "USD/live cwt"
    d["MARKET"] = "Oklahoma weekly auction summary; M&L 1; ordinary lots"
    cols = [*CALF_KEYS, "PRICE_USD_CWT", "HEAD_COUNT", "AVG_WEIGHT_LB", "REPORT_BEGIN_DATE",
            "REPORT_END_DATE", "PUBLISHED_AT", "UNIT", "MARKET"]
    return d[cols].sort_values(CALF_KEYS).reset_index(drop=True)


def fed_from_history(raw: pd.DataFrame) -> pd.DataFrame:
    """Normalize retained 2477 Detail rows; never use the repeated History section."""
    fields = {"report_date", "class_description", "selling_basis_description",
              "grade_description", "weighted_avg_price", "head_count"}
    if fields - set(raw):
        raise ValueError("Missing historical 2477 Detail columns")
    d = raw[raw.class_description.eq("STEER") & raw.selling_basis_description.eq("LIVE FOB")
            & raw.grade_description.eq("Total all grades")].copy()
    d["REPORT_DATE"] = pd.to_datetime(d.report_date, format="mixed", errors="raise")
    if (d.REPORT_DATE.dt.weekday != 0).any():
        raise ValueError("Historical 2477 reference-week mapping needs review")
    d["DATE"] = (d.REPORT_DATE - pd.Timedelta(days=7)).dt.strftime("%Y-%m-%d")
    d["REPORT_DATE"] = d.REPORT_DATE.dt.strftime("%Y-%m-%d")
    d["PRICE_USD_CWT"] = number(d.weighted_avg_price)
    d["HEAD_COUNT"] = number(d.head_count)
    d = d[["DATE", "REPORT_DATE", "PRICE_USD_CWT", "HEAD_COUNT"]].drop_duplicates()
    if d.DATE.duplicated().any():
        raise ValueError("Duplicate weekly steer total; cannot mix sections")
    d["UNIT"] = "USD/live cwt"
    return d.sort_values("DATE").reset_index(drop=True)


def fed_from_pdf(content: bytes, *, today: date) -> pd.DataFrame:
    with pdfplumber.open(io.BytesIO(content)) as pdf:
        text = "\n".join(page.extract_text() or "" for page in pdf.pages)
    end = re.search(r"For:\s*Week Ending Sunday,\s*(\d{1,2}/\d{1,2}/\d{4})", text)
    released = re.search(r"Agricultural Marketing Service\s+([A-Z][a-z]+ \d{1,2}, \d{4})", text)
    block = re.search(r"STEERS:\s*LIVE FOB\s*\n(.*?)STEERS:\s*LIVE DELIVERED", text, re.S)
    total = re.search(r"Total all grades\s+([\d,]+)\s+([^\n]+)", block.group(1)) if block else None
    if not end or not released or not total:
        raise ValueError("2477 PDF layout/identities changed")
    ending = pd.to_datetime(end.group(1), format="%m/%d/%Y")
    report = pd.to_datetime(released.group(1), format="%B %d, %Y")
    price_match = re.search(r"(\d+\.\d{2})\s*$", total.group(2))
    if not price_match or ending.weekday() != 6 or report.date() > today or ending.date() > today:
        raise ValueError("Invalid/future 2477 reference period")
    price = float(price_match.group(1))
    heads = int(total.group(1).replace(",", ""))
    if not (1 < price < 1000) or heads <= 0 or not 0 <= (report - ending).days <= 3:
        raise ValueError("Invalid steer price, volume or release lag")
    return pd.DataFrame([{"DATE": (ending - pd.Timedelta(days=6)).strftime("%Y-%m-%d"),
                          "REPORT_DATE": report.strftime("%Y-%m-%d"), "PRICE_USD_CWT": price,
                          "HEAD_COUNT": heads, "UNIT": "USD/live cwt"}])


def merge_history(previous: pd.DataFrame, new: pd.DataFrame, keys: list[str]) -> pd.DataFrame:
    return pd.concat([previous, new], ignore_index=True).drop_duplicates(keys, keep="last").sort_values(keys).reset_index(drop=True)


def cycle_index(calves: pd.DataFrame, fed: pd.DataFrame, *, today: date) -> pd.DataFrame:
    if calves.duplicated(CALF_KEYS).any() or fed.DATE.duplicated().any():
        raise ValueError("Duplicate price identities")
    if not calves.UNIT.eq("USD/live cwt").all() or not fed.UNIT.eq("USD/live cwt").all():
        raise ValueError("Prices must both be USD per live cwt")
    if (calves.PRICE_USD_CWT <= 0).any() or (fed.PRICE_USD_CWT <= 0).any():
        raise ValueError("Prices must be positive")
    for d in [calves, fed]:
        if not np.isfinite(d.PRICE_USD_CWT).all() or (pd.to_datetime(d.DATE).dt.date > today).any():
            raise ValueError("Invalid/future price observations")
    cells = calves.pivot(index="DATE", columns=["SEX", "WEIGHT_LOW_LB"], values="PRICE_USD_CWT")
    required = [("Steers", 500), ("Steers", 550)]
    if set(required) - set(cells.columns):
        raise ValueError("Missing steer weight-band coverage")
    out = cells[required].dropna().mean(axis=1).rename("US_CALF_PRICE_500_600LB").reset_index()
    if all(c in cells.columns for c in [("Heifers", 500), ("Heifers", 550)]):
        female = cells[[("Heifers", 500), ("Heifers", 550)]].mean(axis=1, skipna=False)
        out["US_HEIFER_CALF_PRICE_500_600LB"] = out.DATE.map(female)
    out = out.merge(fed[["DATE", "PRICE_USD_CWT", "REPORT_DATE"]], on="DATE", how="inner", validate="one_to_one")
    out = out.rename(columns={"PRICE_USD_CWT": "US_FED_STEER_PRICE_WEEKLY", "REPORT_DATE": "FED_REPORT_DATE"})
    out = out.sort_values("DATE").reset_index(drop=True)
    if len(out) < 2:
        raise ValueError("Insufficient overlapping reference weeks")
    dates = pd.to_datetime(out.DATE)
    if (pd.Timestamp(today) - dates.max()).days > 21:
        raise ValueError("Latest overlapping reference week is more than 21 days old")
    out["US_CALF_CATTLE_PRICE_RATIO"] = out.US_CALF_PRICE_500_600LB / out.US_FED_STEER_PRICE_WEEKLY
    ratio = pd.Series(out.US_CALF_CATTLE_PRICE_RATIO.to_numpy(), index=dates)
    out["US_CALF_CATTLE_RATIO_4W"] = ratio.rolling("28D", min_periods=4).mean().to_numpy()
    ltm = ratio.rolling("365D", min_periods=45).mean()
    ltm[ltm.index < ltm.index.min() + pd.Timedelta(days=365)] = np.nan
    out["US_CALF_CATTLE_RATIO_LTM"] = ltm.to_numpy()
    base = out[dates.dt.year.eq(2025)]
    if len(base) < 45:
        raise ValueError("Need at least 45 overlapping weeks for fixed 2025 index base")
    base_mean = float(base.US_CALF_CATTLE_PRICE_RATIO.mean())
    out["US_CALF_CATTLE_RATIO_INDEX"] = 100 * out.US_CALF_CATTLE_PRICE_RATIO / base_mean
    out["INDEX_BASE"] = "2025 mean = 100"
    out["CALF_UNIT"] = "USD/live cwt"
    out["FED_UNIT"] = "USD/live cwt"
    out["CALF_MARKET"] = "Oklahoma; M&L 1 ordinary steers; equal 500-550/550-600 lb weights"
    out["FED_MARKET"] = "5-area negotiated STEER LIVE FOB; Total all grades"
    out["DEFINITION"] = "Relative-price cycle indicator; not cow-calf accounting profit"
    return out


def run() -> pd.DataFrame:
    today, root = date.today(), get_datasets_dir()
    root.mkdir(parents=True, exist_ok=True)
    previous = pd.read_csv(root / CALF_FILE, keep_default_na=False) if (root / CALF_FILE).exists() else pd.DataFrame()
    start = START
    if not previous.empty and os.getenv("US_CATTLE_CYCLE_FULL_REFRESH") != "1":
        start = max(START, pd.to_datetime(previous.DATE).max().date() - timedelta(days=42))
    load_dotenv(__import__('pathlib').Path(__file__).resolve().parents[1] / '.env')
    key = os.getenv("AMS_API_KEY")
    if not key:
        raise RuntimeError("AMS_API_KEY is required for calf auction prices")
    # The API filters on the report's Sunday beginning, one day before its
    # reference Monday. Include that Sunday at the revision-window boundary.
    query_start = start - timedelta(days=1)
    with requests.Session() as session:
        response = session.get(CALF_URL, params={"q": f"report_begin_date={query_start:%m/%d/%Y}:{today:%m/%d/%Y}",
                                                "allSections": "true"}, auth=(key, ""), timeout=(20, 180))
        response.raise_for_status()
        new_calves = calf_prices(response.json(), today=today)
        pdf = session.get(FED_URL, timeout=(20, 90))
        pdf.raise_for_status()
        latest_fed = fed_from_pdf(pdf.content, today=today)
    # Replace the complete requested revision window, rather than retaining a
    # deleted weight cell and silently constructing a composite from stale data.
    retained_calves = previous[previous.DATE.lt(start.isoformat())] if not previous.empty else previous
    calves = merge_history(retained_calves, new_calves, CALF_KEYS)
    # Initial historical backfill comes from the already registered/accepted
    # 2477 source. Subsequent runs retain this source's own normalized history.
    history = pd.read_csv(root / FED_FILE) if (root / FED_FILE).exists() else pd.DataFrame()
    bootstrap = root / BOOTSTRAP_FILE
    if bootstrap.exists():
        # The registered source can revise older weeks; its accepted records
        # supersede retained history. The current PDF supersedes both below.
        history = merge_history(history, fed_from_history(pd.read_csv(bootstrap)), ["DATE"])
    fed = merge_history(history, latest_fed, ["DATE"])
    if len(fed) < 2:
        raise ValueError("Seed 2477 accepted history before the first live cycle run")
    out = cycle_index(calves, fed, today=today)
    hashes = {"calf_response_sha256": hashlib.sha256(response.content).hexdigest(),
              "fed_pdf_sha256": hashlib.sha256(pdf.content).hexdigest(),
              "normalized_fed_history_sha256": hashlib.sha256(fed.to_csv(index=False).encode()).hexdigest(),
              "retained_calf_sha256": hashlib.sha256(previous.to_csv(index=False).encode()).hexdigest(),
              "bootstrap_sha256": hashlib.sha256(bootstrap.read_bytes()).hexdigest() if bootstrap.exists() else None}
    recipe = {"formula_version": VERSION, "ratio": "500-600 lb steer price / finished-steer live FOB price",
              "calf_weights": {"500-550": 0.5, "550-600": 0.5},
              "reference_week": "1831 report Monday; 2477 explicit ending Sunday minus 6 days",
              "missing_prices": "no forward fill; exact reference-week inner join",
              "other_expenses": "not included in a price ratio", "index_base": "2025 mean ratio = 100"}
    lineage = {"generation_id": os.getenv("DATA_EXTRATOS_GENERATION_ID", "standalone"),
               "sources": {"calves": CALF_URL, "fed": FED_URL, "bootstrap": BOOTSTRAP_FILE},
               "fetched_at": pd.Timestamp.now(tz="UTC").isoformat(), "hashes": hashes, "recipe": recipe,
               "implementation_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
    identity = hashlib.sha256(json.dumps([hashes, recipe], sort_keys=True).encode()).hexdigest()[:20]
    out["LINEAGE_ID"] = identity
    lineage["lineage_id"] = identity
    for name, frame in [(CALF_FILE, calves), (FED_FILE, fed), (CYCLE_FILE, out),
                        (RATIO_FILE, out[["DATE", "US_CALF_CATTLE_PRICE_RATIO"]])]:
        save_dataset(frame, name)
    atomic_json(root / f"{CYCLE_FILE}.lineage.json", lineage)
    print(json.dumps({"rows": len(out), "latest": out.iloc[-1].to_dict()}, default=str))
    return out


if __name__ == "__main__":
    run()

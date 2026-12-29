"""
Brazil Northern-Arc River Levels Extractor (grain barge corridors)

Monitors the two waterway corridors that move Mato Grosso / Rondonia grain
to the northern-arc ports:

  1) Tapajos:  Miritituba/Itaituba -> Santarem -> Barcarena (Vila do Conde)
     Reference gauge: ITAITUBA (ANA 17730000) - the draft-rule gauge for the
     Itaituba-Santarem stretch.
  2) Madeira:  Porto Velho -> Itacoatiara / Manaus
     Reference gauge: PORTO_VELHO (ANA 15400000); ITACOATIARA (16030000) is
     the downstream Amazonas main-stem reference; MANAUS (14990000, Rio Negro)
     is the classic Manaus-harbor gauge kept as regional context.

Primary source - ANA telemetric web service (no auth, XML over HTTP GET):
  http://telemetriaws1.ana.gov.br/ServiceANA.asmx/DadosHidrometeorologicos
      ?codEstacao=<code>&dataInicio=DD/MM/YYYY&dataFim=DD/MM/YYYY
  Returns ~15-minute readings; rows are <DadosHidrometereologicos> elements
  (note the upstream misspelling, extra 'e') with DataHora, Nivel (cota, cm),
  Vazao (m3/s, only some stations). Telemetric history reaches back to
  ~2008-2010 with station-specific outage gaps (Itaituba is patchy 2013-2016).

Fallback source (recent window only) - SGB/CPRM SACE, no auth, CSV:
  https://www.sgb.gov.br/sace/sace_nivel/api/dados/amazonas_<pm>_cota.csv
  Rolling ~3-5 month window of 15-min cota readings; used per-station when
  the ANA service returns nothing for the recent window.

Why this matters: low water on the Tapajos (Itaituba gauge) and Madeira
(Porto Velho gauge) forces barge convoys to cut draft or stop, squeezing
northern-arc grain export capacity and widening interior basis. Industry
reference points (indicative, unverified): Itaituba full ops above ~150 cm,
halts near record low ~41 cm (Oct-2024); Porto Velho restrictions building
below ~300 cm, record low ~48 cm (Sep-2024).

Output:
  BR_RIVER_LEVELS_GRAIN_CORRIDORS.csv
    Date, Station, Station_Code, River, Corridor, Level_cm (daily mean),
    Level_Min_cm, Level_Max_cm, Level_Close_cm (last reading of the day),
    Flow_m3s (daily mean, when available), N_Readings, Source

History strategy:
  - First run / station missing from CSV: backfill from 2008-01-01 in 90-day
    chunks (empty chunks are normal - station outages).
  - Subsequent runs: refetch the last RECENT_DAYS days per station, merge,
    dedupe on (Date, Station_Code) keeping the newest pull.
"""

import sys
import os
import io
import logging
import time
import xml.etree.ElementTree as ET
from datetime import datetime, date, timedelta
from concurrent.futures import ThreadPoolExecutor, as_completed

import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# Standard import header (per repo convention).
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from import_utils import save_dataset, get_datasets_dir  # noqa: E402,F401
sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parent.parent))
from offline_io import track_run, record_series  # noqa: E402

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

ANA_URL = ("http://telemetriaws1.ana.gov.br/ServiceANA.asmx/DadosHidrometeorologicos"
           "?codEstacao={code}&dataInicio={start}&dataFim={end}")
SACE_URL = "https://www.sgb.gov.br/sace/sace_nivel/api/dados/amazonas_{pm}_cota.csv"

BACKFILL_START = date(2008, 1, 1)
CHUNK_DAYS = 90
RECENT_DAYS = 10

OUT_FILE = "BR_RIVER_LEVELS_GRAIN_CORRIDORS.csv"

STATIONS = [
    {
        "key": "ITAITUBA", "code": "17730000", "river": "Tapajos",
        "corridor": "Miritituba-Barcarena", "sace_pm": 49,
    },
    {
        "key": "PORTO_VELHO", "code": "15400000", "river": "Madeira",
        "corridor": "PortoVelho-Itacoatiara", "sace_pm": 33,
    },
    {
        "key": "ITACOATIARA", "code": "16030000", "river": "Amazonas",
        "corridor": "PortoVelho-Itacoatiara", "sace_pm": 26,
    },
    {
        "key": "MANAUS", "code": "14990000", "river": "Negro",
        "corridor": "PortoVelho-Itacoatiara", "sace_pm": 8,
    },
]


def _build_session() -> requests.Session:
    session = requests.Session()
    retry = Retry(
        total=4,
        backoff_factor=1.5,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET"],
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    session.headers.update({"User-Agent": "Mozilla/5.0 data-extratos/br_river_levels_grain_corridors"})
    return session


def _parse_ana_xml(content: bytes) -> pd.DataFrame:
    """Parse the ADO.NET diffgram XML into raw 15-min readings."""
    try:
        root = ET.fromstring(content)
    except ET.ParseError as e:
        raise ValueError(f"Unparseable ANA XML: {e}")
    rows = []
    for el in root.iter():
        # Upstream row tag is misspelled 'DadosHidrometereologicos'; match loosely.
        if not el.tag.split('}')[-1].startswith("DadosHidromet"):
            continue
        rec = {child.tag.split('}')[-1]: (child.text or "").strip() for child in el}
        if "DataHora" not in rec:
            continue
        rows.append(rec)
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows)
    df["DataHora"] = pd.to_datetime(df["DataHora"], errors="coerce")
    df["Nivel"] = pd.to_numeric(df.get("Nivel"), errors="coerce")
    df["Vazao"] = pd.to_numeric(df.get("Vazao"), errors="coerce")
    df = df.dropna(subset=["DataHora", "Nivel"])
    return df[["DataHora", "Nivel", "Vazao"]]


def _fetch_ana_chunk(session: requests.Session, code: str, start: date, end: date) -> pd.DataFrame:
    url = ANA_URL.format(code=code, start=start.strftime("%d/%m/%Y"), end=end.strftime("%d/%m/%Y"))
    for attempt in range(3):
        try:
            resp = session.get(url, timeout=90)
            resp.raise_for_status()
            return _parse_ana_xml(resp.content)
        except Exception as e:
            if attempt == 2:
                logger.warning(f"ANA chunk failed {code} {start}..{end}: {e}")
                return pd.DataFrame()
            time.sleep(2 ** attempt)


def _fetch_sace(session: requests.Session, pm: int) -> pd.DataFrame:
    """SACE fallback: rolling-window 15-min cota CSV (data_hora_medicao;indice)."""
    try:
        resp = session.get(SACE_URL.format(pm=pm), timeout=60)
        resp.raise_for_status()
        df = pd.read_csv(io.BytesIO(resp.content), sep=";")
        df = df.rename(columns={"data_hora_medicao": "DataHora", "indice": "Nivel"})
        df["DataHora"] = pd.to_datetime(df["DataHora"], errors="coerce")
        df["Nivel"] = pd.to_numeric(df["Nivel"], errors="coerce")
        df["Vazao"] = pd.NA
        return df.dropna(subset=["DataHora", "Nivel"])[["DataHora", "Nivel", "Vazao"]]
    except Exception as e:
        logger.warning(f"SACE fallback failed (pm={pm}): {e}")
        return pd.DataFrame()


def _to_daily(readings: pd.DataFrame, station: dict, source: str) -> pd.DataFrame:
    """Aggregate 15-min readings to one row per day."""
    if readings.empty:
        return pd.DataFrame()
    df = readings.sort_values("DataHora").drop_duplicates(subset=["DataHora"], keep="last")
    df["Date"] = df["DataHora"].dt.normalize()
    agg = df.groupby("Date").agg(
        Level_cm=("Nivel", "mean"),
        Level_Min_cm=("Nivel", "min"),
        Level_Max_cm=("Nivel", "max"),
        Level_Close_cm=("Nivel", "last"),
        Flow_m3s=("Vazao", "mean"),
        N_Readings=("Nivel", "size"),
    ).reset_index()
    agg["Level_cm"] = agg["Level_cm"].round(1)
    agg["Flow_m3s"] = pd.to_numeric(agg["Flow_m3s"], errors="coerce").round(1)
    agg["Station"] = station["key"]
    agg["Station_Code"] = station["code"]
    agg["River"] = station["river"]
    agg["Corridor"] = station["corridor"]
    agg["Source"] = source
    return agg[["Date", "Station", "Station_Code", "River", "Corridor",
                "Level_cm", "Level_Min_cm", "Level_Max_cm", "Level_Close_cm",
                "Flow_m3s", "N_Readings", "Source"]]


def _date_chunks(start: date, end: date, days: int):
    cur = start
    while cur <= end:
        nxt = min(cur + timedelta(days=days - 1), end)
        yield cur, nxt
        cur = nxt + timedelta(days=1)


def _fetch_station(session: requests.Session, station: dict, start: date, end: date,
                   max_workers: int = 6) -> pd.DataFrame:
    """Pull ANA readings for one station over [start, end], chunked in parallel."""
    chunks = list(_date_chunks(start, end, CHUNK_DAYS))
    frames = []
    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        futures = {ex.submit(_fetch_ana_chunk, session, station["code"], c0, c1): (c0, c1)
                   for c0, c1 in chunks}
        for fut in as_completed(futures):
            df = fut.result()
            if not df.empty:
                frames.append(df)
    if not frames:
        return pd.DataFrame()
    readings = pd.concat(frames, ignore_index=True)
    logger.info(f"  {station['key']}: {len(readings)} readings "
                f"({readings['DataHora'].min():%Y-%m-%d} .. {readings['DataHora'].max():%Y-%m-%d})")
    return readings


def _existing() -> pd.DataFrame:
    path = get_datasets_dir() / OUT_FILE
    if not path.exists():
        return pd.DataFrame()
    try:
        df = pd.read_csv(path)
        df["Date"] = pd.to_datetime(df["Date"], errors="coerce")
        return df.dropna(subset=["Date"])
    except Exception as e:
        logger.warning(f"Could not read existing {OUT_FILE}: {e}")
        return pd.DataFrame()


def run():
    """Entry point."""
    with track_run("br_river_levels_grain_corridors") as stats:
        t0 = datetime.now()
        logger.info("Starting northern-arc river levels extraction")
        session = _build_session()
        today = date.today()

        existing = _existing()
        new_frames = []
        for station in STATIONS:
            have = existing[existing["Station_Code"].astype(str) == station["code"]] \
                if not existing.empty else pd.DataFrame()
            if have.empty:
                start = BACKFILL_START
                logger.info(f"{station['key']}: full backfill {start} .. {today}")
            else:
                start = max(BACKFILL_START,
                            (have["Date"].max() - pd.Timedelta(days=RECENT_DAYS)).date())
                logger.info(f"{station['key']}: incremental {start} .. {today}")

            readings = _fetch_station(session, station, start, today)
            src = "ANA"
            if readings.empty or readings["DataHora"].max().date() < today - timedelta(days=2):
                logger.warning(f"{station['key']}: ANA stale/empty for recent window, "
                               f"trying SACE fallback")
                sace = _fetch_sace(session, station["sace_pm"])
                if not sace.empty and (readings.empty or
                                       sace["DataHora"].max() > readings["DataHora"].max()):
                    cutoff = readings["DataHora"].max() if not readings.empty else pd.Timestamp.min
                    sace = sace[sace["DataHora"] > cutoff]
                    readings = pd.concat([readings, sace], ignore_index=True)
                    src = "ANA+SACE" if src == "ANA" and not readings.empty else "SACE"

            daily = _to_daily(readings, station, src)
            if not daily.empty:
                new_frames.append(daily)

        if not new_frames:
            raise RuntimeError("No river level data pulled for any station")
        new_df = pd.concat(new_frames, ignore_index=True)

        combined = pd.concat([existing, new_df], ignore_index=True) if not existing.empty else new_df
        combined["Station_Code"] = combined["Station_Code"].astype(str)
        combined = (
            combined.sort_values(["Date"])
            .drop_duplicates(subset=["Date", "Station_Code"], keep="last")
            .sort_values(["Station_Code", "Date"])
            .reset_index(drop=True)
        )
        combined["Date"] = pd.to_datetime(combined["Date"]).dt.strftime("%Y-%m-%d")
        save_dataset(combined, OUT_FILE, index=False)
        logger.info(f"Saved {OUT_FILE} ({len(combined)} rows, "
                    f"{combined['Station'].nunique()} stations)")

        # Offline compatibility: one daily level series per station.
        try:
            tmp = new_df.copy()
            tmp["Date"] = pd.to_datetime(tmp["Date"])
            for key, g in tmp.groupby("Station"):
                sid = f"BR_RIVER_LEVEL_CM_{key}"
                payload = g[["Date", "Level_cm"]].rename(
                    columns={"Date": "date", "Level_cm": "value"}
                ).dropna(subset=["value"])
                if not payload.empty:
                    r = record_series(payload, series_id=sid, run_id=stats["run_id"])
                    stats["rows_written"] += r.rows_written
                    stats["rows_added"]   += r.rows_added
                    stats["rows_revised"] += r.rows_revised
        except Exception as e:
            logger.warning(f"Offline compatibility hook step skipped: {e}")

        elapsed = (datetime.now() - t0).total_seconds()
        logger.info(f"Done in {elapsed:.1f}s")


if __name__ == "__main__":
    run()

"""
Paraguay beef exports (HS 0201 fresh/chilled bovine + HS 0202 frozen bovine),
monthly, by destination, sourced from the UN Comtrade public preview API.

Reporter: Paraguay (M49 code 600). Flow: exports (X). Frequency: monthly.
The public preview endpoint is keyless, JSON, ~1 req/s, capped at 500 records
per call — which is well above Paraguay's monthly row count (~60-80 rows).

Outputs two datasets:
  - PY_BEEF_EXPORTS_BREAKDOWN.csv: one row per (month, HS code, destination)
  - PY_BEEF_EXPORTS_SUMMARY.csv:   one row per month (aggregated volume + value)
"""

import logging
import os
import sys
import time
from datetime import date
from pathlib import Path

import pandas as pd
import requests
import urllib3

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from import_utils import ensure_datasets_dir, save_dataset

# Offline compatibility (tolerant import).
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from offline_io import track_run, record_series  # noqa: E402
OFFLINE_ENABLED = True

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)


class ParaguayBeefExportsExtractor:
    API_URL = 'https://comtradeapi.un.org/public/v1/preview/C/M/HS'
    PARTNER_REF_URL = 'https://comtradeapi.un.org/files/v1/app/reference/partnerAreas.json'
    REPORTER_CODE = 600  # Paraguay (M49)
    HS_CODES = '0201,0202'
    HS_DESC = {
        '0201': 'Bovine meat, fresh or chilled',
        '0202': 'Bovine meat, frozen',
    }
    FLOW_CODE = 'X'  # exports
    START_PERIOD = os.getenv("COMTRADE_START", "201401").replace("-", "")  # Jan 2014 — adjust if deeper history is needed
    REQUEST_SLEEP = 1.8  # seconds between calls; preview throttles to ~1 req/s
    MAX_RETRIES = 3

    BREAKDOWN_FILENAME = 'PY_BEEF_EXPORTS_BREAKDOWN.csv'
    SUMMARY_FILENAME = 'PY_BEEF_EXPORTS_SUMMARY.csv'

    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update({
            'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 '
                          '(KHTML, like Gecko) Version/17.4 Safari/605.1.15',
            'Accept': 'application/json',
        })
        self._partner_lookup: dict[int, dict] | None = None

    def _load_partner_lookup(self) -> dict[int, dict]:
        if self._partner_lookup is not None:
            return self._partner_lookup
        logger.info('Loading Comtrade partner reference list...')
        r = self.session.get(self.PARTNER_REF_URL, timeout=30, verify=True)
        r.raise_for_status()
        results = r.json().get('results', [])
        self._partner_lookup = {
            int(row['id']): {
                'desc': row.get('PartnerDesc') or row.get('text'),
                'iso3': row.get('PartnerCodeIsoAlpha3'),
            }
            for row in results
            if row.get('id') is not None
        }
        logger.info(f'Loaded {len(self._partner_lookup)} partner codes')
        return self._partner_lookup

    @staticmethod
    def _month_range(start: str, end: str) -> list[str]:
        start_dt = pd.to_datetime(start + '01', format='%Y%m%d')
        end_dt = pd.to_datetime(end + '01', format='%Y%m%d')
        return [d.strftime('%Y%m') for d in pd.date_range(start_dt, end_dt, freq='MS')]

    def _fetch_period(self, period: str) -> list[dict]:
        params = {
            'reporterCode': self.REPORTER_CODE,
            'period': period,
            'cmdCode': self.HS_CODES,
            'flowCode': self.FLOW_CODE,
            'maxRecords': 500,
        }
        for attempt in range(1, self.MAX_RETRIES + 1):
            try:
                r = self.session.get(self.API_URL, params=params, timeout=60, verify=True)
                if r.status_code == 429:
                    wait = 2 * attempt
                    logger.warning(f'{period}: 429, sleeping {wait}s')
                    time.sleep(wait)
                    continue
                r.raise_for_status()
                data = r.json()
                rows = data.get('data') or []
                count = data.get('count', len(rows))
                if count >= 500:
                    logger.warning(f'{period}: hit 500-row cap — data may be truncated')
                return rows
            except requests.RequestException as exc:
                logger.warning(f'{period} attempt {attempt}: {exc}')
                time.sleep(2 * attempt)
        logger.error(f'{period}: giving up after {self.MAX_RETRIES} attempts')
        return []

    def _determine_periods(self, existing: pd.DataFrame | None) -> list[str]:
        today = date.today()
        # Comtrade typically publishes Paraguay monthly ~2-3 months after the
        # reference month. Probe up to current month; empty responses are skipped.
        end = pd.Period(os.getenv("COMTRADE_END", f"{today.year}-{today.month:02d}"), freq="M")
        end_period = end.strftime("%Y%m")
        if end_period < self.START_PERIOD:
            raise ValueError("COMTRADE_END must be on or after COMTRADE_START")
        if existing is None or existing.empty:
            return self._month_range(self.START_PERIOD, end_period)
        # Incremental: re-fetch the most recent 3 months (to catch revisions)
        # plus any gap between the last saved month and current month.
        latest = existing['Period'].max()
        latest_dt = pd.to_datetime(str(latest) + '01', format='%Y%m%d')
        refetch_start = (latest_dt - pd.DateOffset(months=3)).strftime('%Y%m')
        return self._month_range(refetch_start, end_period)

    def _load_existing(self) -> pd.DataFrame | None:
        path = ensure_datasets_dir() / self.BREAKDOWN_FILENAME
        if not path.exists():
            return None
        try:
            df = pd.read_csv(path)
            df['Period'] = df['Period'].astype(str).str.zfill(6)
            df['Date'] = pd.to_datetime(df['Date'])
            return df
        except Exception as exc:
            logger.warning(f'Could not read existing breakdown file: {exc}')
            return None

    def _rows_to_df(self, rows: list[dict]) -> pd.DataFrame:
        partners = self._load_partner_lookup()
        records = []
        for row in rows:
            partner_code = row.get('partnerCode')
            # Skip the aggregate "World" row if Comtrade ever returns it alongside
            # bilateral rows (it would double-count on sum).
            if partner_code in (None, 0):
                continue
            # Partner2 ≠ 899 ("World, nes") indicates a re-export / intermediate
            # partner split — keep only the primary partner rows.
            if row.get('partner2Code') not in (None, 0, 899):
                continue
            hs_code = str(row.get('cmdCode') or '').zfill(4)
            if hs_code not in self.HS_DESC:
                continue
            net_kg = row.get('netWgt') or 0
            fob = row.get('fobvalue') or row.get('primaryValue') or 0
            if net_kg <= 0 and fob <= 0:
                continue
            period = str(row.get('period'))
            date_val = pd.to_datetime(period + '01', format='%Y%m%d')
            partner_meta = partners.get(int(partner_code), {})
            records.append({
                'Date': date_val,
                'Period': period,
                'HS_Code': hs_code,
                'HS_Desc': self.HS_DESC[hs_code],
                'Partner_Code': int(partner_code),
                'Partner': partner_meta.get('desc') or f'code_{partner_code}',
                'Partner_ISO3': partner_meta.get('iso3'),
                'NetWeight_kg': float(net_kg),
                'FOB_Value_USD': float(fob),
            })
        if not records:
            return pd.DataFrame()
        df = pd.DataFrame(records)
        df['Price_USD_per_kg'] = (df['FOB_Value_USD'] / df['NetWeight_kg']).where(df['NetWeight_kg'] > 0)
        return df

    def _build_summary(self, breakdown: pd.DataFrame) -> pd.DataFrame:
        if breakdown.empty:
            return pd.DataFrame()
        grouped = (
            breakdown.groupby(['Date', 'Period'], as_index=False)
            .agg(
                NetWeight_tons=('NetWeight_kg', lambda s: s.sum() / 1000.0),
                FOB_Value_USD=('FOB_Value_USD', 'sum'),
                N_Destinations=('Partner_Code', 'nunique'),
            )
            .sort_values('Date')
        )
        grouped['Price_USD_per_ton'] = (
            grouped['FOB_Value_USD'] / (grouped['NetWeight_tons'].where(grouped['NetWeight_tons'] > 0))
        )
        return grouped

    def extract(self) -> pd.DataFrame:
        existing = self._load_existing()
        periods = self._determine_periods(existing)
        logger.info(f'Fetching {len(periods)} periods ({periods[0]} → {periods[-1]})')

        all_rows: list[dict] = []
        empty_streak = 0
        for period in periods:
            rows = self._fetch_period(period)
            logger.info(f'{period}: {len(rows)} rows')
            if rows:
                all_rows.extend(rows)
                empty_streak = 0
            else:
                empty_streak += 1
                # If we hit 3 consecutive empty months at the tail, the rest of
                # the future hasn't been published yet — stop hammering the API.
                if empty_streak >= 3 and period >= f'{date.today().year}01':
                    logger.info(f'{period}: 3 empty months in a row at tail — stopping')
                    break
            time.sleep(self.REQUEST_SLEEP)

        new_df = self._rows_to_df(all_rows)

        if existing is not None and not existing.empty:
            refetched_periods = set(new_df['Period'].unique()) if not new_df.empty else set()
            kept = existing[~existing['Period'].isin(refetched_periods)]
            combined = pd.concat([kept, new_df], ignore_index=True)
        else:
            combined = new_df

        if combined.empty:
            logger.error('No data extracted')
            return combined

        combined = (
            combined.sort_values(['Date', 'HS_Code', 'Partner'])
            .drop_duplicates(subset=['Period', 'HS_Code', 'Partner_Code'], keep='last')
            .reset_index(drop=True)
        )

        save_dataset(combined, self.BREAKDOWN_FILENAME, index=False)
        logger.info(
            f'Saved {self.BREAKDOWN_FILENAME}: {len(combined)} rows, '
            f'{combined.Date.min().date()} → {combined.Date.max().date()}'
        )

        summary = self._build_summary(combined)
        save_dataset(summary, self.SUMMARY_FILENAME, index=False)
        logger.info(
            f'Saved {self.SUMMARY_FILENAME}: {len(summary)} months, '
            f'latest {summary.Date.max().date()} = '
            f'{summary.iloc[-1].NetWeight_tons:,.0f} t / USD {summary.iloc[-1].FOB_Value_USD:,.0f}'
        )
        return combined


def run():
    with track_run("py_beef_exports") as stats:
        extractor = ParaguayBeefExportsExtractor()
        breakdown = extractor.extract()
        if breakdown is None or breakdown.empty:
            return breakdown

        bd = breakdown.copy()
        bd["date"] = pd.to_datetime(bd["Date"]).dt.date

        def _dims(row, metric: str) -> dict:
            return {
                "hs_code": str(row["HS_Code"]),
                "partner_iso3": (row["Partner_ISO3"] or "") if pd.notna(row.get("Partner_ISO3")) else "",
                "partner": str(row["Partner"]) if pd.notna(row.get("Partner")) else "",
                "metric": metric,
            }

        value_dims = bd.apply(lambda r: _dims(r, "FOB_Value_USD"), axis=1)
        vol_dims = bd.apply(lambda r: _dims(r, "NetWeight_kg"), axis=1)
        value_df = bd.assign(value=bd["FOB_Value_USD"], dims=value_dims)[["date", "value", "dims"]]
        vol_df = bd.assign(value=bd["NetWeight_kg"], dims=vol_dims)[["date", "value", "dims"]]
        long_bd = pd.concat([value_df, vol_df], ignore_index=True).dropna(subset=["value"])
        if not long_bd.empty:
            result = record_series(long_bd, series_id="PY_BEEF_EXPORTS_BREAKDOWN", run_id=stats["run_id"])
            stats["rows_written"] += result.rows_written
            stats["rows_added"] += result.rows_added
            stats["rows_revised"] += result.rows_revised

        summary = extractor._build_summary(breakdown)
        if not summary.empty:
            sm = summary.copy()
            sm["date"] = pd.to_datetime(sm["Date"]).dt.date
            records = []
            for col in ["NetWeight_tons", "FOB_Value_USD", "N_Destinations", "Price_USD_per_ton"]:
                chunk = sm[["date", col]].copy()
                chunk["value"] = pd.to_numeric(chunk[col], errors="coerce")
                chunk["dims"] = [{"metric": col}] * len(chunk)
                records.append(chunk[["date", "value", "dims"]])
            long_sm = pd.concat(records, ignore_index=True).dropna(subset=["value"])
            if not long_sm.empty:
                result_sm = record_series(long_sm, series_id="PY_BEEF_EXPORTS_SUMMARY", run_id=stats["run_id"])
                stats["rows_written"] += result_sm.rows_written
                stats["rows_added"] += result_sm.rows_added
                stats["rows_revised"] += result_sm.rows_revised
        return breakdown


def main():
    run()


if __name__ == '__main__':
    main()

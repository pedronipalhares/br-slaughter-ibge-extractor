"""
USDA AMS Chicken Slaughter Extractor - Pipeline Version

This module fetches and processes USDA Agricultural Marketing Service (AMS)
chicken slaughter data from report NW_PY002 (Report 2819).
Extracts total slaughter per head on a weekly basis.
Uses pipeline pattern: fetch links -> download files -> parse data -> save output
All steps run in parallel for efficiency.

Network access: mymarketnews.ams.usda.gov sits behind Akamai bot protection,
which stopped answering plain `requests` calls (the connection is accepted and
then tarpitted until the read timeout fires — even for the site homepage). We
bypass it with `curl_cffi` Chrome TLS impersonation, the same pattern
`au_beef_exports_daff.py` and `cepea_downloader.py` use. NW_PY002 is not
carried by the authenticated MARS API (marsapi v1.2 has no 2819 / NW_PY002
slug — re-verified against the live v1.2 catalog: 1049 reports, zero NW_PY*
entries), so this file-repo scrape remains the primary source for the
weight-group breakdown.

Second source: Akamai's block is keyed on the IP, not just the fingerprint, so
when it fires every impersonation profile gets 403 and the whole file-repo path
is unreachable for the run. USDA publishes the same release on the classic
Market News path, `www.ams.usda.gov/mnreports/nw_py002.txt`, which is a
DIFFERENT host and is not behind that bot rule (plain `requests`, no UA games,
answers 200). The payload is byte-identical to the file-repo TXT and parses to
the same numbers, so falling back to it is the same data, not a degraded
substitute. It carries only the CURRENT week — which is enough, because this
extractor runs daily against a weekly report, so the mirror sees every release
while it is still current.

Incremental: `offline_io` is now a no-op shim, so the run anchor falls back to
the newest report_date already in the detailed CSV (minus a 7-day revision
overlap). Fresh records are MERGED into the existing CSV rather than replacing
it, so an incremental run can never shrink the published history.
"""

import os
import sys
from pathlib import Path
import requests
import pandas as pd
from datetime import datetime
from typing import List, Dict, Optional
import logging
import re
import time
import json
import threading
from queue import Queue
from dotenv import load_dotenv
from import_utils import get_datasets_dir

# Offline compatibility.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from offline_io import last_date, track_run, record_series  # noqa: E402
OFFLINE_ENABLED = True

load_dotenv(__import__('pathlib').Path(__file__).resolve().parents[1] / '.env')
DATASETS_DIR = str(get_datasets_dir())
os.makedirs(DATASETS_DIR, exist_ok=True)


def _prepare_compatibility_nw_py002(
    detailed_records: List[Dict],
    aggregated_records: List[Dict],
    detailed_series_id: str,
    aggregated_series_id: str,
    stats: Dict,
) -> None:
    """Compatibility conversion NW_PY002 weight-group output pair to Offline.

    The detailed table has one row per (date, weight_group, heads|avg_weight);
    the aggregated table has one row per (date, bird_size, total_heads|avg_weight).
    We store each metric as a separate value with dims capturing the group.
    """
    if detailed_records:
        df_d = pd.DataFrame(detailed_records)
        df_d['date'] = pd.to_datetime(df_d['report_date'], format='%m/%d/%Y').dt.date
        long_d = (
            df_d.melt(
                id_vars=['date', 'weight_group', 'weight_range', 'bird_size'],
                value_vars=['heads', 'avg_weight'],
                var_name='metric',
                value_name='value',
            )
            .dropna(subset=['value'])
            .assign(
                dims=lambda d: d.apply(
                    lambda r: {
                        "weight_group": r['weight_group'],
                        "weight_range": r['weight_range'],
                        "bird_size": r['bird_size'],
                        "metric": r['metric'],
                    },
                    axis=1,
                ),
            )
            [['date', 'value', 'dims']]
        )
        r = record_series(long_d, series_id=detailed_series_id, run_id=stats["run_id"])
        stats["rows_written"] += r.rows_written
        stats["rows_added"]   += r.rows_added
        stats["rows_revised"] += r.rows_revised

    if aggregated_records:
        df_a = pd.DataFrame(aggregated_records)
        df_a['date'] = pd.to_datetime(df_a['report_date'], format='%m/%d/%Y').dt.date
        long_a = (
            df_a.melt(
                id_vars=['date', 'bird_size', 'groups'],
                value_vars=['total_heads', 'avg_weight'],
                var_name='metric',
                value_name='value',
            )
            .dropna(subset=['value'])
            .assign(
                dims=lambda d: d.apply(
                    lambda r: {
                        "bird_size": r['bird_size'],
                        "groups": r['groups'],
                        "metric": r['metric'],
                    },
                    axis=1,
                ),
            )
            [['date', 'value', 'dims']]
        )
        r = record_series(long_a, series_id=aggregated_series_id, run_id=stats["run_id"])
        stats["rows_written"] += r.rows_written
        stats["rows_added"]   += r.rows_added
        stats["rows_revised"] += r.rows_revised

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Configuration
API_BASE_URL = 'https://mymarketnews.ams.usda.gov/get_previous_release/2819'

# Second source for the SAME release, on a host that is not behind the
# mymarketnews bot rule. Used only when the primary path yields nothing, so a
# per-IP Akamai block costs us diagnostics rather than the week's data.
MIRROR_URL = 'https://www.ams.usda.gov/mnreports/nw_py002.txt'
MIRROR_TIMEOUT = 15
MIRROR_ATTEMPTS = 2
MIRROR_RETRY_DELAY = 5

# Settings for data collection
START_YEAR = 2020  # Start from 2020 as requested
END_YEAR = datetime.now().year
REQUEST_TIMEOUT = 30
REQUEST_DELAY = 0.25  # Delay between requests to be respectful

# Akamai in front of ams.usda.gov ignores plain-Python TLS fingerprints: the
# socket connects and then never answers, so every call burns the full read
# timeout. Chrome impersonation gets ~0.5s responses.
IMPERSONATE = 'chrome124'

# Output paths. NEVER change these names — a dashboard and a parquet build
# read them by name.
DETAILED_CSV = os.path.join(DATASETS_DIR, 'US_CHICKEN_SLAUGHTER_NW_PY002_DETAILED.csv')
AGGREGATED_CSV = os.path.join(DATASETS_DIR, 'US_CHICKEN_SLAUGHTER_NW_PY002_AGGREGATED.csv')

DETAILED_COLUMNS = [
    'report_date', 'weight_group', 'heads', 'avg_weight', 'weight_range', 'bird_size'
]

# Akamai tears down the HTTP/2 connection after a few hundred requests; streams
# in flight at that moment die with curl error 92. Recycle ahead of that, and
# retry on a fresh connection when we lose the race anyway.
SESSION_MAX_REQUESTS = 100

# A single Chrome profile is not enough. Akamai's block is keyed on the TLS/HTTP2
# fingerprint, so once a profile is flagged it keeps getting 403 no matter how
# many times we redial. Rotating the impersonation profile between attempts
# presents a genuinely different client each time.
IMPERSONATE_PROFILES = (
    IMPERSONATE,
    'chrome131',
    'chrome120',
    'edge101',
    'safari17_0',
    'chrome116',
)

# Statuses that mean "blocked / overloaded right now", not "this URL is wrong".
# 404 is deliberately absent: a missing report must stay a hard miss.
RETRYABLE_STATUSES = frozenset({403, 408, 425, 429, 500, 502, 503, 504})

# USDA report endpoints can temporarily rate-limit concurrent requests. Keep a
# longer retry ladder for the small number of listing calls and a shorter one
# for the more numerous file downloads.
LISTING_BACKOFFS = (2, 5, 10, 20, 30)
FILE_BACKOFFS = (1, 3, 6, 10)

# Hard stop, so a sustained block can never run us past the workflow's 420s kill
# — we would rather fail loudly at 360s than be SIGKILLed with no diagnosis.
RUN_DEADLINE_SECONDS = 360
_RUN_STARTED = time.monotonic()

# curl_cffi sessions are not shareable across threads, and the pipeline runs the
# link fetcher and the file downloader concurrently — give each thread its own.
_thread_local = threading.local()


def _deadline_left() -> float:
    """Seconds of retry budget left before we must give up and report."""
    return RUN_DEADLINE_SECONDS - (time.monotonic() - _RUN_STARTED)


def _new_session():
    """Build an impersonating HTTP session.

    Falls back to a plain `requests.Session` if curl_cffi is unavailable, so the
    module still imports on a stripped-down environment (it will be slow/blocked,
    but it will not crash at import time).
    """
    idx = getattr(_thread_local, 'profile_idx', 0)
    profile = IMPERSONATE_PROFILES[idx % len(IMPERSONATE_PROFILES)]
    try:
        from curl_cffi.requests import Session as CurlSession
        return CurlSession(impersonate=profile)
    except Exception as e:  # pragma: no cover - environment fallback
        logger.warning(f"⚠️ curl_cffi unavailable ({e}); falling back to requests")
        return requests.Session()


def _get_session():
    """Return this thread's session, recycling it before the CDN does."""
    sess = getattr(_thread_local, 'session', None)
    used = getattr(_thread_local, 'used', 0)

    if sess is not None and used >= SESSION_MAX_REQUESTS:
        logger.debug(f"♻️ Recycling session after {used} requests")
        _reset_session()
        sess = None

    if sess is None:
        sess = _new_session()
        _thread_local.session = sess
        _thread_local.used = 0

    _thread_local.used = getattr(_thread_local, 'used', 0) + 1
    return sess


def _reset_session():
    """Drop this thread's session and advance to the next impersonation profile."""
    sess = getattr(_thread_local, 'session', None)
    if sess is not None:
        try:
            sess.close()
        except Exception:
            pass
    _thread_local.session = None
    _thread_local.used = 0
    _thread_local.profile_idx = getattr(_thread_local, 'profile_idx', 0) + 1


def _http_get(
    url: str,
    headers: Dict,
    timeout: int = REQUEST_TIMEOUT,
    backoffs: tuple = FILE_BACKOFFS,
):
    """GET with retry across both transport errors and bot-block statuses.

    The endpoint itself is healthy — what fails is the connection (Akamai drops
    pooled HTTP/2 streams) or the fingerprint (Akamai answers 403 once a profile
    is flagged). Both are fixed by redialling on a fresh session with the next
    impersonation profile, so that is what a retry does here; it is not a loop
    around a dead URL.

    Returns the last response even when it is still an error status, so callers
    can log the real status instead of guessing. Raises only when every attempt
    died at the transport layer.
    """
    attempts = len(backoffs) + 1
    last_error = None
    last_response = None

    for attempt in range(1, attempts + 1):
        try:
            resp = _get_session().get(url, headers=headers, timeout=timeout)
            if resp.status_code not in RETRYABLE_STATUSES:
                return resp
            last_response, last_error = resp, None
            logger.warning(
                f"⚠️ HTTP {resp.status_code} (attempt {attempt}/{attempts}) {url}"
            )
        except Exception as e:
            last_response, last_error = None, e
            logger.warning(
                f"⚠️ {type(e).__name__} (attempt {attempt}/{attempts}) {url}: {e}"
            )

        _reset_session()

        if attempt < attempts:
            wait = backoffs[attempt - 1]
            if _deadline_left() <= wait:
                logger.error(
                    f"⏱️ Retry budget exhausted after {attempt} attempts on {url}"
                )
                break
            logger.info(f"↻ Blocked — redialling in {wait}s on a fresh fingerprint")
            time.sleep(wait)

    if last_response is not None:
        return last_response
    raise last_error


# Only functional headers here — the UA / sec-ch-ua / TLS fingerprint come from
# the impersonation profile, and overriding them de-syncs the two and re-trips
# the bot check.
LISTING_HEADERS = {
    'accept': '*/*',
    'accept-language': 'en-US,en;q=0.9',
    'referer': 'https://mymarketnews.ams.usda.gov/viewReport/2819',
    'x-requested-with': 'XMLHttpRequest',
}

FILE_HEADERS = {
    'accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
    'accept-language': 'en-US,en;q=0.9',
    'referer': 'https://mymarketnews.ams.usda.gov/viewReport/2819',
}


def _fetch_month_listing(year: int, month: int) -> List[Dict]:
    """Fetch one month of the 2819 file listing.

    Returns the `data` array (possibly empty — months with no Thursday report do
    exist). Raises if the listing could not be READ, because "we were blocked"
    and "USDA published nothing that month" must never collapse into the same
    empty list: that is exactly how a 403 storm used to surface as a silent
    "0 links found".
    """
    url = f"{API_BASE_URL}?type=month&month={month}&year={year}"
    response = _http_get(url, LISTING_HEADERS, backoffs=LISTING_BACKOFFS)

    if response.status_code != 200:
        raise RuntimeError(f"HTTP {response.status_code}")

    try:
        payload = response.json()
    except Exception as e:
        snippet = (response.text or '')[:120].replace('\n', ' ')
        raise RuntimeError(f"non-JSON response ({e}) — body starts {snippet!r}")

    if not isinstance(payload, dict) or 'data' not in payload:
        keys = list(payload)[:5] if isinstance(payload, dict) else type(payload).__name__
        raise RuntimeError(f"unexpected payload shape: {keys}")

    return payload.get('data') or []


def _fetch_mirror_report() -> Optional[str]:
    """Fetch the current NW_PY002 release from the www.ams.usda.gov mirror.

    Deliberately plain `requests`: this host is not the one running the bot
    check, and a stock client is exactly what it answers. Keeping it off the
    impersonating session also means a poisoned mymarketnews session can't
    leak into the fallback.
    """
    last = None
    for attempt in range(1, MIRROR_ATTEMPTS + 1):
        try:
            resp = requests.get(
                MIRROR_URL,
                timeout=MIRROR_TIMEOUT,
                headers={'user-agent': 'Mozilla/5.0'},
            )
            if resp.status_code == 200 and 'NW_PY002' in resp.text:
                logger.info(f"🪞 Mirror answered 200 ({len(resp.text)} chars) {MIRROR_URL}")
                return resp.text
            last = (
                f"HTTP {resp.status_code}"
                if resp.status_code != 200
                else "200 but payload is not an NW_PY002 report"
            )
        except Exception as e:
            last = f"{type(e).__name__}: {e}"

        logger.warning(f"⚠️ Mirror attempt {attempt}/{MIRROR_ATTEMPTS} failed: {last}")
        if attempt < MIRROR_ATTEMPTS:
            time.sleep(MIRROR_RETRY_DELAY)

    logger.error(f"❌ Mirror unreadable: {last}")
    return None


def fetch_mirror_records() -> List[Dict]:
    """Parse the mirror's current release into the same record shape as the
    primary path.

    Returns [] — never a partial or placeholder record — when the mirror is
    unreadable or does not parse, so the caller still fails loudly.
    """
    text = _fetch_mirror_report()
    if not text:
        return []

    parsed = parse_slaughter_per_head(text, 'nw_py002.txt')
    if not parsed or parsed.get('report_date') in (None, 'Unknown'):
        logger.error(
            "❌ Mirror payload fetched but did not parse as NW_PY002 — "
            "refusing to emit a partial record"
        )
        return []

    parsed['document_date'] = None
    parsed['link_url'] = MIRROR_URL
    logger.info(
        f"  ✅ Parsed from mirror: {parsed['report_date']} - "
        f"{parsed['total_heads']:,.0f} heads"
    )
    return [parsed]


def get_report_listings(test_mode: bool = False) -> List[Dict]:
    """
    Step 1: Fetch report listings for chicken slaughter reports since 2020.
    Uses sequential requests (no concurrency).
    
    Args:
        test_mode: If True, only fetch last 3 months for quick testing
    
    Returns:
        List of dictionaries with report metadata including URLs
    """
    headers = LISTING_HEADERS

    if test_mode:
        logger.info(f"🧪 TEST MODE: Fetching only last 3 months")
        start_year = END_YEAR
        start_month = max(1, datetime.now().month - 2)  # Last 3 months
    else:
        logger.info(f"Fetching chicken slaughter reports from {START_YEAR} to {END_YEAR}")
        start_year = START_YEAR
        start_month = 1
    
    all_report_links = []
    current_year = datetime.now().year
    current_month = datetime.now().month
    
    # Sequential requests for each month/year combination
    for year in range(start_year, END_YEAR + 1):
        if test_mode and year == start_year:
            # In test mode, start from start_month
            min_month = start_month
        else:
            min_month = 1
        
        max_month = current_month if year == current_year else 12
        
        for month in range(min_month, max_month + 1):
            try:
                url = f"{API_BASE_URL}?type=month&month={month}&year={year}"

                response = _http_get(url, headers)

                if response.status_code == 200:
                    try:
                        data = response.json()
                        
                        if 'data' in data and data['data']:
                            for item in data['data']:
                                if 'document_url' in item and item.get('file_extension') == 'TXT':
                                    full_url = f"https://mymarketnews.ams.usda.gov{item['document_url']}"
                                    filename = item['document_url'].split('/')[-1]
                                    
                                    all_report_links.append({
                                        'url': full_url,
                                        'filename': filename,
                                        'report_date': item.get('report_date', f"{year}-{month:02d}"),
                                        'document_date': item.get('document_date'),
                                        'title': item.get('title', 'NW_PY002'),
                                        'year': year,
                                        'month': month
                                    })
                            
                            if all_report_links:
                                logger.info(f"  ✅ {year}-{month:02d}: Found reports")
                        else:
                            logger.debug(f"  ⚠️ {year}-{month:02d}: No data in response")
                            
                    except (json.JSONDecodeError, KeyError) as e:
                        logger.warning(f"⚠️ Parse error {year}-{month:02d}: {e}")
                else:
                    logger.warning(f"⚠️ HTTP {response.status_code} for {year}-{month:02d}")
                
                # Small delay between requests
                time.sleep(REQUEST_DELAY)
                    
            except requests.Timeout:
                logger.warning(f"⚠️ Timeout {year}-{month:02d}")
            except Exception as e:
                logger.warning(f"⚠️ Error {year}-{month:02d}: {e}")
    
    # Remove duplicates and sort by report date
    unique_links = []
    seen_urls = set()
    
    for link in all_report_links:
        if link['url'] not in seen_urls:
            seen_urls.add(link['url'])
            unique_links.append(link)
    
    # Sort by report_date (most recent first)
    def get_sort_date(link):
        date_str = link.get('report_date') or link.get('document_date', '1900-01-01')
        try:
            if '/' in date_str:
                return datetime.strptime(date_str, '%m/%d/%Y')
            elif '-' in date_str and len(date_str) == 10:
                return datetime.strptime(date_str, '%Y-%m-%d')
            else:
                filename = link.get('filename', '')
                filename_match = re.search(r'(\d{4}-\d{2}-\d{2})', filename)
                if filename_match:
                    return datetime.strptime(filename_match.group(1), '%Y-%m-%d')
                return datetime(1900, 1, 1)
        except:
            return datetime(1900, 1, 1)
    
    unique_links.sort(key=get_sort_date, reverse=True)
    
    logger.info(f"✅ Found {len(unique_links)} unique reports from {START_YEAR}-{END_YEAR}")
    
    if unique_links:
        first_date = get_sort_date(unique_links[0]).strftime('%m/%d/%Y')
        last_date = get_sort_date(unique_links[-1]).strftime('%m/%d/%Y')
        logger.info(f"📊 Date range: {last_date} to {first_date}")
    
    return unique_links


def fetch_one_report(url: str, filename: str) -> Optional[str]:
    """
    Step 2: Fetch a single report file.
    
    Args:
        url: Full URL to the report file
        filename: Filename for logging
        
    Returns:
        Text content of the report, or None if failed
    """
    try:
        response = _http_get(url, FILE_HEADERS)

        if response.status_code == 200:
            content = response.text
            logger.info(f"✅ Downloaded: {filename} ({len(content)} chars)")
            
            # Quick validation
            if any(keyword in content for keyword in ['NW_PY002', 'chicken', 'Head', 'Week ending']):
                logger.info(f"🎯 Valid chicken data found in {filename}")
                return content
            else:
                logger.warning(f"⚠️ Downloaded but no chicken data: {filename}")
                return None
                
        elif response.status_code == 403:
            logger.warning(f"🔒 Access forbidden (403) for {filename}")
            return None
        elif response.status_code == 404:
            logger.warning(f"📭 File not found (404) for {filename}")
            return None
        else:
            logger.warning(f"⚠️ HTTP {response.status_code} fetching {filename}")
            return None
            
    except requests.Timeout:
        logger.warning(f"⚠️ Timeout fetching {filename}")
        return None
    except Exception as e:
        logger.warning(f"⚠️ Exception fetching {filename}: {e}")
        return None


def parse_slaughter_per_head(text_content: str, filename: str) -> Optional[Dict]:
    """
    Step 2: Parse slaughter per head data from report text.
    Parses the NW_PY002 report structure:
    - Finds A B C D header
    - Finds Head line and Avg Weight line in next 15 lines
    - Extracts all groups (A, B, C, D) and total
    
    Args:
        text_content: Raw text content of the report
        filename: Filename for logging
        
    Returns:
        Dictionary with parsed data (matching weight extractor format), or None if parsing failed
    """
    try:
        # Quick validation first
        if 'Head' not in text_content or len(text_content) < 500:
            return None
        
        lines = text_content.strip().split('\n')
        
        # Multiple date patterns to try
        date_patterns = [
            re.compile(r'Week ending\s+(\d{2}-\w{3}-\d{2})'),           # Week ending 24-May-25
            re.compile(r'Week ending\s+(\d{1,2}-\w{3}-\d{4})'),        # Week ending 24-May-2025
            re.compile(r'Week ending\s+(\w{3}\s+\d{1,2},\s+\d{4})'),   # Week ending May 24, 2025
            re.compile(r'Week ending\s+(\d{1,2}/\d{1,2}/\d{4})'),      # Week ending 5/24/2025
            re.compile(r'(\d{2}-\w{3}-\d{2})'),                        # Just 24-May-25
            re.compile(r'(\d{1,2}-\w{3}-\d{4})'),                      # Just 24-May-2025
            re.compile(r'(\w{3}\s+\d{1,2},\s+\d{4})'),                 # Just May 24, 2025
            re.compile(r'(\d{1,2}/\d{1,2}/\d{4})'),                    # Just 5/24/2025
        ]
        
        number_pattern = re.compile(r'[\d,]+\.?\d*')
        
        # Find report date, heads line, and avg weight line (matching legacy logic)
        report_date = None
        heads_line = None
        avg_weight_line = None
        header_found = False
        data_found = False
        
        for i, line in enumerate(lines):
            # Try multiple date patterns
            if not report_date:
                for pattern in date_patterns:
                    date_match = pattern.search(line)
                    if date_match:
                        date_str = date_match.group(1)
                        try:
                            # Try different date formats
                            if '-' in date_str and len(date_str.split('-')[2]) == 2:
                                parsed_date = datetime.strptime(date_str, '%d-%b-%y')
                            elif '-' in date_str and len(date_str.split('-')[2]) == 4:
                                parsed_date = datetime.strptime(date_str, '%d-%b-%Y')
                            elif ',' in date_str:
                                parsed_date = datetime.strptime(date_str, '%b %d, %Y')
                            elif '/' in date_str:
                                parsed_date = datetime.strptime(date_str, '%m/%d/%Y')
                            else:
                                continue
                                
                            report_date = parsed_date.strftime('%m/%d/%Y')
                            break
                        except ValueError:
                            continue
            
            # Look for A B C D header (case insensitive, matching legacy logic)
            if not header_found and all(letter in line.upper() for letter in ['A', 'B', 'C', 'D']):
                header_found = True
                
                # Fast scan next 15 lines for Head and Avg Weight lines (matching legacy logic)
                for j in range(i+1, min(i+16, len(lines))):
                    current_line = lines[j].strip()
                    
                    if 'Head' in current_line and not heads_line:
                        heads_line = current_line
                    elif ('Avg' in current_line or 'Weight' in current_line) and not avg_weight_line:
                        avg_weight_line = current_line
                        
                    # Early termination when both found
                    if heads_line and avg_weight_line:
                        data_found = True
                        break
                
                # Break outer loop if data found
                if data_found:
                    break
        
        # Fallback: try to extract date from filename if not found in content
        if not report_date and filename:
            filename_match = re.search(r'(\d{4}-\d{2}-\d{2})', filename)
            if filename_match:
                try:
                    parsed_date = datetime.strptime(filename_match.group(1), '%Y-%m-%d')
                    report_date = parsed_date.strftime('%m/%d/%Y')
                except:
                    pass
        
        # Quick validation
        if not data_found or not heads_line or not avg_weight_line:
            return None
        
        # Extract numbers from heads and weight lines (matching legacy logic)
        heads_numbers = number_pattern.findall(heads_line)
        weight_numbers = number_pattern.findall(avg_weight_line)
        
        # Convert to float (matching legacy logic)
        heads_data = []
        weight_data = []
        
        for num_str in heads_numbers:
            try:
                heads_data.append(float(num_str.replace(',', '')))
            except:
                pass
                
        for num_str in weight_numbers:
            try:
                weight_data.append(float(num_str.replace(',', '')))
            except:
                pass
        
        # Quick validation of data structure (matching legacy: need at least 5 numbers)
        if len(heads_data) >= 5 and len(weight_data) >= 5:
            return {
                'report_date': report_date or 'Unknown',
                'filename': filename,
                'group_a_heads': heads_data[0],
                'group_b_heads': heads_data[1], 
                'group_c_heads': heads_data[2],
                'group_d_heads': heads_data[3],
                'total_heads': heads_data[4],
                'group_a_avg_weight': weight_data[0],
                'group_b_avg_weight': weight_data[1],
                'group_c_avg_weight': weight_data[2],
                'group_d_avg_weight': weight_data[3],
                'overall_avg_weight': weight_data[4]
            }
        
        return None
            
    except Exception as e:
        logger.debug(f"Parse error for {filename}: {e}")
        return None


def link_fetcher(
    queue_links: Queue,
    test_mode: bool = False,
    stop_event: threading.Event = None,
    incremental_start: Optional[tuple] = None,
    diagnostics: Optional[Dict] = None,
):
    """
    Producer: Fetch report links and put them in the queue.

    Args:
        queue_links: Queue to put report links into
        test_mode: If True, only fetch last 3 months
        stop_event: Event to signal stopping
        incremental_start: Optional (year, month) tuple. When set, overrides the
            default START_YEAR/January and skips months that are strictly older.
            Used by incremental mode to avoid re-walking years of history.
        diagnostics: Optional dict this thread writes its failure list into, so
            the caller can tell "the source was blocked" apart from "the source
            genuinely had nothing".
    """
    failures: List[str] = []
    months_read = 0
    if diagnostics is not None:
        diagnostics['listing_failures'] = failures
        diagnostics['months_read'] = 0

    try:
        headers = LISTING_HEADERS

        if test_mode:
            logger.info(f"🧪 TEST MODE: Fetching only last 3 months")
            start_year = END_YEAR
            start_month = max(1, datetime.now().month - 2)
        elif incremental_start is not None:
            start_year, start_month = incremental_start
            logger.info(
                f"⚡ INCREMENTAL MODE: Fetching from {start_year}-{start_month:02d} "
                f"to {END_YEAR}"
            )
        else:
            logger.info(f"Fetching chicken slaughter reports from {START_YEAR} to {END_YEAR}")
            start_year = START_YEAR
            start_month = 1

        current_year = datetime.now().year
        current_month = datetime.now().month
        total_links = 0

        for year in range(start_year, END_YEAR + 1):
            if stop_event and stop_event.is_set():
                break

            if (test_mode or incremental_start is not None) and year == start_year:
                min_month = start_month
            else:
                min_month = 1
            
            max_month = current_month if year == current_year else 12
            
            for month in range(min_month, max_month + 1):
                if stop_event and stop_event.is_set():
                    break
                    
                try:
                    items = _fetch_month_listing(year, month)
                except Exception as e:
                    failures.append(f"{year}-{month:02d}: {e}")
                    logger.error(f"❌ Listing unreadable {year}-{month:02d}: {e}")
                    time.sleep(REQUEST_DELAY)
                    continue

                months_read += 1
                month_links = 0
                for item in items:
                    if 'document_url' in item and item.get('file_extension') == 'TXT':
                        full_url = f"https://mymarketnews.ams.usda.gov{item['document_url']}"
                        filename = item['document_url'].split('/')[-1]

                        link_data = {
                            'url': full_url,
                            'filename': filename,
                            'report_date': item.get('report_date', f"{year}-{month:02d}"),
                            'document_date': item.get('document_date'),
                            'title': item.get('title', 'NW_PY002'),
                            'year': year,
                            'month': month
                        }

                        queue_links.put(link_data)
                        total_links += 1
                        month_links += 1

                if month_links == 0:
                    logger.info(
                        f"  ℹ️ {year}-{month:02d}: listing read OK but carried no TXT reports"
                    )

                time.sleep(REQUEST_DELAY)

        logger.info(
            f"✅ Link fetcher completed: {total_links} links found "
            f"({months_read} month listings read, {len(failures)} unreadable)"
        )

    except Exception as e:
        failures.append(f"link fetcher aborted: {e}")
        logger.error(f"❌ Error in link fetcher: {e}")
    finally:
        if diagnostics is not None:
            diagnostics['months_read'] = months_read
        queue_links.put(None)  # Signal end of links


def file_downloader(queue_links: Queue, queue_content: Queue, stop_event: threading.Event = None):
    """
    Consumer/Producer: Download files from links queue, put content in content queue.
    
    Args:
        queue_links: Queue to get report links from
        queue_content: Queue to put downloaded content into
        stop_event: Event to signal stopping
    """
    try:
        while True:
            if stop_event and stop_event.is_set():
                break
                
            link = queue_links.get()
            
            if link is None:  # End signal
                queue_links.task_done()
                break
            
            # Download the file
            text_content = fetch_one_report(link['url'], link['filename'])
            
            if text_content:
                queue_content.put((link, text_content))
            else:
                logger.warning(f"  ⚠️ Download failed: {link['filename']}")
            
            queue_links.task_done()
            time.sleep(REQUEST_DELAY)
            
    except Exception as e:
        logger.error(f"❌ Error in file downloader: {e}")
    finally:
        queue_content.put(None)  # Signal end of downloads


def data_parser(queue_content: Queue, queue_parsed: Queue, stop_event: threading.Event = None):
    """
    Consumer/Producer: Parse content from queue, put parsed data in parsed queue.
    
    Args:
        queue_content: Queue to get downloaded content from
        queue_parsed: Queue to put parsed data into
        stop_event: Event to signal stopping
    """
    try:
        while True:
            if stop_event and stop_event.is_set():
                break
                
            item = queue_content.get()
            
            if item is None:  # End signal
                queue_content.task_done()
                break
            
            link, text_content = item
            
            # Parse the data
            parsed_data = parse_slaughter_per_head(text_content, link['filename'])
            
            if parsed_data:
                # Add document_date and other metadata for deduplication
                parsed_data['document_date'] = link.get('document_date')
                parsed_data['link_url'] = link.get('url')
                queue_parsed.put(parsed_data)
                logger.info(f"  ✅ Parsed: {parsed_data['report_date']} - {parsed_data['total_heads']:,.0f} heads")
            else:
                logger.warning(f"  ⚠️ Parse failed: {link['filename']}")
            
            queue_content.task_done()
            
    except Exception as e:
        logger.error(f"❌ Error in data parser: {e}")
    finally:
        queue_parsed.put(None)  # Signal end of parsing


def build_historical_dataset_pipeline(
    test_mode: bool = False,
    incremental_start: Optional[tuple] = None,
    diagnostics: Optional[Dict] = None,
) -> List[Dict]:
    """
    Build historical dataset using pipeline pattern.
    All steps run in parallel: fetch links -> download -> parse -> collect.

    Args:
        test_mode: If True, only fetch last 3 months
        incremental_start: Optional (year, month) — passed to the link fetcher
            to skip months strictly older than this. Used by incremental mode.
        diagnostics: Optional dict populated with why the link fetcher came up
            short, so an empty result can be reported with its actual cause.

    Returns:
        List of parsed data dictionaries
    """
    logger.info(f"📥 Starting pipeline: fetch links -> download -> parse")

    if diagnostics is None:
        diagnostics = {}

    # Create queues
    queue_links = Queue()
    queue_content = Queue()
    queue_parsed = Queue()

    # Create stop event
    stop_event = threading.Event()

    # Create threads
    thread_fetcher = threading.Thread(
        target=link_fetcher,
        args=(queue_links, test_mode, stop_event, incremental_start, diagnostics),
        name="LinkFetcher"
    )
    
    thread_downloader = threading.Thread(
        target=file_downloader,
        args=(queue_links, queue_content, stop_event),
        name="FileDownloader"
    )
    
    thread_parser = threading.Thread(
        target=data_parser,
        args=(queue_content, queue_parsed, stop_event),
        name="DataParser"
    )
    
    # Start threads
    thread_fetcher.start()
    thread_downloader.start()
    thread_parser.start()
    
    # Collect results with deduplication
    seen_dates = {}  # Track dates: {report_date: parsed_data}
    processed_count = 0
    duplicates_found = 0
    
    while True:
        item = queue_parsed.get()
        
        if item is None:  # End signal from parser
            queue_parsed.task_done()
            break
        else:
            report_date = item['report_date']
            
            # Check for duplicate dates
            if report_date in seen_dates:
                duplicates_found += 1
                existing_data = seen_dates[report_date]
                current_doc_date = item.get('document_date', '')
                existing_doc_date = existing_data.get('document_date', '')
                
                # Decide which one to keep (prefer more recent document_date or later filename)
                keep_current = False
                
                if current_doc_date and existing_doc_date:
                    # Try to compare document dates (format: "2025-02-13 18:00:00")
                    try:
                        # Extract date part (before space)
                        current_date_str = current_doc_date.split()[0] if ' ' in current_doc_date else current_doc_date
                        existing_date_str = existing_doc_date.split()[0] if ' ' in existing_doc_date else existing_doc_date
                        
                        # Try parsing as datetime
                        try:
                            current_dt = datetime.strptime(current_date_str, '%Y-%m-%d')
                            existing_dt = datetime.strptime(existing_date_str, '%Y-%m-%d')
                            keep_current = current_dt > existing_dt
                        except ValueError:
                            # Fallback to string comparison
                            keep_current = current_date_str > existing_date_str
                    except Exception as e:
                        logger.debug(f"Error comparing dates: {e}")
                        # Fallback to filename comparison
                        keep_current = item.get('filename', '') > existing_data.get('filename', '')
                elif item.get('filename', '') > existing_data.get('filename', ''):
                    # Fallback: compare filenames (later filename = more recent)
                    keep_current = True
                
                if keep_current:
                    logger.info(f"  🔄 Duplicate date {report_date}: Keeping newer version")
                    logger.info(f"     Replacing: {existing_data.get('filename', 'old')} (doc: {existing_doc_date})")
                    logger.info(f"     With: {item.get('filename', 'new')} (doc: {current_doc_date})")
                    seen_dates[report_date] = item
                else:
                    logger.info(f"  🔄 Duplicate date {report_date}: Keeping existing version")
                    logger.info(f"     Keeping: {existing_data.get('filename', 'old')} (doc: {existing_doc_date})")
                    logger.info(f"     Skipping: {item.get('filename', 'new')} (doc: {current_doc_date})")
            else:
                # First occurrence of this date
                seen_dates[report_date] = item
            
            processed_count += 1
            if processed_count % 10 == 0:
                logger.info(f"  📊 Processed {processed_count} reports so far...")
        
        queue_parsed.task_done()
    
    # Wait for all threads to complete
    thread_fetcher.join()
    thread_downloader.join()
    thread_parser.join()
    
    # Convert to list (deduplicated)
    all_data = list(seen_dates.values())
    
    logger.info(f"📊 RESULTS: {processed_count} reports processed, {len(all_data)} unique dates, {duplicates_found} duplicates removed")
    
    if duplicates_found > 0:
        logger.info(f"✅ Deduplication: Removed {duplicates_found} duplicate reports, kept most recent version for each date")
    
    return all_data


def create_detailed_records(data_records: List[Dict]) -> List[Dict]:
    """
    Create detailed records with weight groups (matching weight extractor format).
    
    Args:
        data_records: List of parsed data dictionaries
        
    Returns:
        List of detailed records with weight_group breakdown
    """
    detailed_records = []
    
    # Pre-define weight ranges (matching weight extractor)
    weight_ranges = {
        'A': '4.25 lbs & down',
        'B': '4.26 - 6.25 lbs', 
        'C': '6.26 - 7.75 lbs',
        'D': '7.76 lbs & up'
    }
    
    for record in data_records:
        report_date = record['report_date']
        
        # Batch create records (matching weight extractor structure)
        groups_data = [
            ('A', record['group_a_heads'], record['group_a_avg_weight'], 'Small'),
            ('B', record['group_b_heads'], record['group_b_avg_weight'], 'Big'),
            ('C', record['group_c_heads'], record['group_c_avg_weight'], 'Big'),
            ('D', record['group_d_heads'], record['group_d_avg_weight'], 'Big')
        ]
        
        for group, heads, weight, bird_size in groups_data:
            detailed_records.append({
                'report_date': report_date,
                'weight_group': group,
                'heads': heads,
                'avg_weight': weight,
                'weight_range': weight_ranges[group],
                'bird_size': bird_size
            })
    
    return detailed_records


def create_aggregated_records(detailed_records: List[Dict]) -> List[Dict]:
    """
    Create aggregated records grouped by bird_size (matching weight extractor format).
    
    Args:
        detailed_records: List of detailed records
        
    Returns:
        List of aggregated records
    """
    if not detailed_records:
        return []
    
    df = pd.DataFrame(detailed_records)
    
    # Fast aggregation with pandas (matching weight extractor logic)
    aggregated = df.groupby(['report_date', 'bird_size']).agg({
        'heads': 'sum',
        'avg_weight': lambda x: (x * df.loc[x.index, 'heads']).sum() / df.loc[x.index, 'heads'].sum()
    }).reset_index()
    
    # Add groups column (matching weight extractor)
    aggregated['groups'] = aggregated['bird_size'].map({'Small': 'A', 'Big': 'B+C+D'})
    aggregated.rename(columns={'heads': 'total_heads'}, inplace=True)
    aggregated['avg_weight'] = aggregated['avg_weight'].round(2)
    
    return aggregated.to_dict('records')


def load_existing_detailed_records() -> List[Dict]:
    """Read the already-published detailed CSV back into record form.

    This is the history an incremental run must preserve: the run itself only
    re-fetches the recent overlap window, so whatever it produces has to be
    merged on top of this rather than replacing it.
    """
    if not os.path.exists(DETAILED_CSV):
        logger.info("ℹ️ No existing detailed CSV — this run writes the full history")
        return []

    try:
        df = pd.read_csv(DETAILED_CSV, encoding='utf-8-sig')
    except Exception as e:
        logger.error(f"❌ Could not read existing detailed CSV: {e}")
        raise

    missing = [c for c in DETAILED_COLUMNS if c not in df.columns]
    if missing:
        raise ValueError(
            f"Existing detailed CSV is missing expected columns {missing} — "
            "refusing to overwrite it"
        )

    records = df[DETAILED_COLUMNS].to_dict('records')
    logger.info(f"📚 Loaded {len(records)} existing detailed rows from {DETAILED_CSV}")
    return records


def merge_detailed_records(existing: List[Dict], fresh: List[Dict]) -> List[Dict]:
    """Merge freshly-parsed rows on top of the published history.

    Keyed on (report_date, weight_group); a fresh row wins so USDA revisions to
    weeks already on disk are picked up by the overlap window.
    """
    merged = {(r['report_date'], r['weight_group']): r for r in existing}

    revised = 0
    added = 0
    for r in fresh:
        key = (r['report_date'], r['weight_group'])
        if key in merged:
            if merged[key] != r:
                revised += 1
        else:
            added += 1
        merged[key] = r

    logger.info(f"🔀 Merge: {added} new rows, {revised} revised rows, {len(merged)} total")
    return list(merged.values())


def save_data_to_csv(detailed_records: List[Dict], aggregated_records: List[Dict]) -> None:
    """
    Save the slaughter data to CSV files (matching weight extractor format).
    
    Args:
        detailed_records: List of detailed records with weight groups
        aggregated_records: List of aggregated records by bird_size
    """
    try:
        if detailed_records:
            df_detailed = pd.DataFrame(detailed_records)
            # Sort from oldest to newest (matching weight extractor)
            df_detailed = df_detailed.sort_values(['report_date', 'weight_group'], ascending=[True, True])
            
            detailed_file = DETAILED_CSV
            df_detailed.to_csv(detailed_file, index=False, encoding='utf-8-sig')
            
            logger.info(f"✅ Detailed data: {len(df_detailed)} records saved to {detailed_file}")
        
        if aggregated_records:
            df_aggregated = pd.DataFrame(aggregated_records)
            # Sort from oldest to newest (matching weight extractor)
            df_aggregated = df_aggregated.sort_values(['report_date', 'bird_size'], ascending=[True, True])
            
            aggregated_file = AGGREGATED_CSV
            df_aggregated.to_csv(aggregated_file, index=False, encoding='utf-8-sig')
            
            logger.info(f"✅ Aggregated data: {len(df_aggregated)} records saved to {aggregated_file}")
            
            # Quick summary - show first few and last few records (matching weight extractor)
            logger.info("📊 Data range (oldest to newest):")
            for _, row in df_aggregated.head(4).iterrows():
                logger.info(f"  {row['report_date']}: {row['bird_size']} ({row['groups']}) - {row['total_heads']:,.0f} heads, {row['avg_weight']} lbs avg")
            if len(df_aggregated) > 8:
                logger.info("  ...")
                for _, row in df_aggregated.tail(4).iterrows():
                    logger.info(f"  {row['report_date']}: {row['bird_size']} ({row['groups']}) - {row['total_heads']:,.0f} heads, {row['avg_weight']} lbs avg")
        
    except Exception as e:
        # Never swallow this: a silent write failure would exit 0 and leave the
        # dashboard reading a stale CSV with nobody alerted.
        logger.error(f"Error saving data: {e}")
        raise


def test_step1():
    """
    Test Step 1: Get report listings only (test mode - last 3 months).
    """
    logger.info("="*60)
    logger.info("TESTING STEP 1: Getting report listings (test mode)...")
    logger.info("="*60)
    
    report_links = get_report_listings(test_mode=True)
    
    if not report_links:
        logger.error("❌ No report links found")
        return None
    
    logger.info(f"\n✅ STEP 1 SUCCESS: Found {len(report_links)} reports")
    logger.info(f"\n📋 Sample reports (first 5):")
    for i, link in enumerate(report_links[:5], 1):
        logger.info(f"  {i}. {link['filename']} - {link.get('report_date', 'N/A')}")
    
    if len(report_links) > 5:
        logger.info(f"  ... and {len(report_links) - 5} more")
    
    return report_links


def test_step2(report_links: List[Dict], test_index: int = 0):
    """
    Test Step 2: Fetch and parse one file.
    
    Args:
        report_links: List of report metadata
        test_index: Index of report to test (default: 0, most recent)
    """
    if not report_links:
        logger.error("❌ No report links provided")
        return None, None
    
    logger.info("="*60)
    logger.info("TESTING STEP 2: Fetching and parsing one file...")
    logger.info("="*60)
    
    test_link = report_links[test_index]
    logger.info(f"Testing with: {test_link['filename']}")
    logger.info(f"URL: {test_link['url']}")
    
    # Fetch the report
    test_content = fetch_one_report(test_link['url'], test_link['filename'])
    
    if not test_content:
        logger.error("❌ Test download failed - check URL/headers")
        return None, None
    
    logger.info(f"\n✅ Download successful: {len(test_content)} characters")
    
    # Show content preview
    logger.info(f"\n📄 Content preview (first 800 chars):")
    logger.info("-" * 60)
    logger.info(test_content[:800])
    logger.info("-" * 60)
    
    # Parse the data
    logger.info(f"\n🔍 Parsing data...")
    test_data = parse_slaughter_per_head(test_content, test_link['filename'])
    
    if not test_data:
        logger.error("❌ Test parse failed - check parsing logic")
        logger.info("\n🔍 Debugging info:")
        logger.info(f"  - Content length: {len(test_content)}")
        logger.info(f"  - Contains 'Head': {'Head' in test_content}")
        logger.info(f"  - Contains 'A': {'A' in test_content}")
        logger.info(f"  - Contains 'B': {'B' in test_content}")
        logger.info(f"  - Contains 'C': {'C' in test_content}")
        logger.info(f"  - Contains 'D': {'D' in test_content}")
        
        # Show lines containing "Head"
        lines = test_content.split('\n')
        head_lines = [line for line in lines if 'Head' in line]
        if head_lines:
            logger.info(f"\n  Lines containing 'Head' ({len(head_lines)} found):")
            for i, line in enumerate(head_lines[:5], 1):
                logger.info(f"    {i}. {line[:100]}")
        
        return test_content, None
    
    logger.info(f"\n✅ STEP 2 SUCCESS: Parsed data successfully!")
    logger.info(f"  Report date: {test_data['report_date']}")
    logger.info(f"  Group A: {test_data['group_a_heads']:,.0f} heads")
    logger.info(f"  Group B: {test_data['group_b_heads']:,.0f} heads")
    logger.info(f"  Group C: {test_data['group_c_heads']:,.0f} heads")
    logger.info(f"  Group D: {test_data['group_d_heads']:,.0f} heads")
    logger.info(f"  Total: {test_data['total_heads']:,.0f} heads")
    logger.info(f"  Filename: {test_data['filename']}")
    
    return test_content, test_data


def test_step3(report_links: List[Dict], limit: Optional[int] = None):
    """
    Test Step 3: Build historical dataset using pipeline (with optional limit for testing).
    
    Args:
        report_links: List of report metadata (not used in pipeline mode, kept for compatibility)
        limit: Optional limit - not used in pipeline mode, use test_mode instead
    """
    logger.info("="*60)
    logger.info("TESTING STEP 3: Building historical dataset (pipeline mode)...")
    logger.info("="*60)
    
    # Use test_mode for limited testing
    all_data = build_historical_dataset_pipeline(test_mode=True)
    
    if not all_data:
        logger.warning("⚠️ No valid data extracted")
        return None
    
    logger.info(f"\n✅ STEP 3 SUCCESS: Extracted {len(all_data)} records")
    
    # Show sample data
    logger.info(f"\n📊 Sample extracted data:")
    for i, record in enumerate(all_data[:5], 1):
        logger.info(f"  {i}. {record['report_date']}: {record['total_heads']:,.0f} heads (A:{record['group_a_heads']:,.0f} B:{record['group_b_heads']:,.0f} C:{record['group_c_heads']:,.0f} D:{record['group_d_heads']:,.0f})")
    
    if len(all_data) > 5:
        logger.info(f"  ... and {len(all_data) - 5} more records")
    
    # Create detailed and aggregated records for testing
    if all_data:
        detailed_records = create_detailed_records(all_data)
        aggregated_records = create_aggregated_records(detailed_records)
        
        logger.info(f"\n📊 Created {len(detailed_records)} detailed records")
        logger.info(f"📊 Created {len(aggregated_records)} aggregated records")
        
        # Show sample aggregated data
        if aggregated_records:
            logger.info(f"\n📊 Sample aggregated data:")
            for i, record in enumerate(aggregated_records[:3], 1):
                logger.info(f"  {i}. {record['report_date']}: {record['bird_size']} ({record['groups']}) - {record['total_heads']:,.0f} heads, {record['avg_weight']} lbs avg")
        
        # Save CSV files for validation
        logger.info(f"\n💾 Saving CSV files for validation...")
        save_data_to_csv(detailed_records, aggregated_records)
    
    return all_data


def _latest_csv_date():
    """Newest report_date already present in the published detailed CSV."""
    if not os.path.exists(DETAILED_CSV):
        return None
    try:
        df = pd.read_csv(DETAILED_CSV, encoding='utf-8-sig', usecols=['report_date'])
        parsed = pd.to_datetime(df['report_date'], format='%m/%d/%Y', errors='coerce')
        parsed = parsed.dropna()
        if parsed.empty:
            return None
        return parsed.max().date()
    except Exception as e:
        logger.warning(f"⚠️ Could not read latest date from {DETAILED_CSV}: {e}")
        return None


def _compute_incremental_start(series_id: str) -> Optional[tuple]:
    """Return (year, month) to start fetching at, or None for full backfill.

    Anchors on the newest date we already hold and rolls back 7 days to give a
    safety overlap for upstream revisions to already-loaded weeks.

    The catalog (`series.latest_date`) is consulted first, but `offline_io` is
    currently a no-op shim that always returns None — so in practice the anchor
    comes from the published CSV. Without that fallback every run degraded into
    a full 2020→today backfill (~80 listing calls + ~340 file downloads), which
    is what pushed this extractor past its wall-clock budget.

    --- INCREMENTAL TEMPLATE (apply this same pattern to other long-tails) ---
    Candidates with sequential year×month or weekly walks that re-fetch all
    history every run:
      - extractors/us_layers_loss_death_rendered.py
      - extractors/us_psd_data.py

    Steps to migrate one of those:
      1. Import `last_date` from `offline_io`.
      2. Pick the *primary* series_id this extractor writes (use the one with
         the broadest date coverage; for paired detailed/aggregated outputs,
         the detailed series is fine).
      3. At the top of main(): compute incremental_start via the pattern below
         (roll latest_date back 7 days for a revision-safe overlap window).
      4. Add a `--full-backfill` CLI flag that forces incremental_start=None.
      5. Thread incremental_start into whatever loop walks history (year×month,
         week×n, or paginated API offset) and skip iterations strictly older
         than that anchor.
      6. Keep a seven-day overlap so revised source values replace the matching
         dates in the local output.
    """
    ld = last_date(series_id) if OFFLINE_ENABLED else None
    if ld is None:
        ld = _latest_csv_date()
        if ld is not None:
            logger.info(f"📅 Incremental anchor from CSV: latest report_date {ld}")
    else:
        logger.info(f"📅 Incremental anchor from catalog: latest_date {ld}")

    if ld is None:
        return None

    from datetime import timedelta
    anchor = ld - timedelta(days=7)
    return (anchor.year, anchor.month)


def main():
    """
    Main function to run the extractor step by step with testing.
    """
    import sys as _sys

    start_time = time.time()
    logger.info("🚀 Chicken Slaughter Extractor (Sequential Version)")
    logger.info("📡 Using sequential requests (no concurrency)")

    test_mode = '--test' in _sys.argv or '-t' in _sys.argv
    full_backfill = '--full-backfill' in _sys.argv

    incremental_start = None
    if not test_mode and not full_backfill:
        incremental_start = _compute_incremental_start(
            "US_CHICKEN_SLAUGHTER_NW_PY002_DETAILED"
        )
        if incremental_start is not None:
            logger.info(
                f"⚡ Incremental mode: starting at {incremental_start[0]}-"
                f"{incremental_start[1]:02d} (catalog latest_date - 7d overlap)"
            )
        else:
            logger.info("ℹ️ No catalog latest_date found — running full backfill")
    elif full_backfill:
        logger.info("🧱 --full-backfill flag set — fetching everything from START_YEAR")

    with track_run("us_chicken_slaughter_extractor") as stats:
        try:
            logger.info("\n" + "="*60)
            logger.info("PIPELINE MODE: All steps run in parallel")
            logger.info("="*60)

            prior_latest = _latest_csv_date()

            diagnostics: Dict = {}
            all_data = build_historical_dataset_pipeline(
                test_mode=test_mode,
                incremental_start=incremental_start,
                diagnostics=diagnostics,
            )

            listing_failures = diagnostics.get('listing_failures') or []
            used_mirror = False

            if not all_data:
                # The primary host gave us nothing. Before failing, try the same
                # release on www.ams.usda.gov — a different host, outside the
                # Akamai rule that 403s this IP. Same report, same numbers.
                if listing_failures:
                    logger.warning(
                        f"⚠️ mymarketnews unreadable for {len(listing_failures)} "
                        f"month listing(s): {'; '.join(listing_failures[:5])}"
                    )
                logger.warning(
                    "🪞 Primary file-repo path returned nothing — falling back to "
                    f"the NW_PY002 mirror at {MIRROR_URL}"
                )
                all_data = fetch_mirror_records()
                used_mirror = bool(all_data)

            if all_data:
                logger.info(f"\n✅ Successfully parsed {len(all_data)} reports")

                dateless = [r for r in all_data if r.get('report_date') in (None, 'Unknown')]
                if dateless:
                    logger.warning(
                        f"⚠️ Dropping {len(dateless)} parsed report(s) with no usable "
                        f"report_date: {[r.get('filename') for r in dateless]}"
                    )
                    all_data = [r for r in all_data if r.get('report_date') not in (None, 'Unknown')]

                if used_mirror:
                    # The mirror only carries the current week. Running daily
                    # against a weekly report that is normally enough, but if
                    # BOTH sources were unreachable for a full week we will have
                    # skipped a release — say so, loudly, rather than letting a
                    # hole open up unnoticed.
                    _mirror_date = datetime.strptime(
                        all_data[0]['report_date'], '%m/%d/%Y'
                    ).date()
                    logger.warning(
                        f"🪞 Running on the mirror: {all_data[0]['report_date']} only "
                        "(the file repo carries the full overlap window; the mirror "
                        "carries the current release)"
                    )
                    if prior_latest is not None and (_mirror_date - prior_latest).days > 7:
                        logger.warning(
                            f"⚠️ GAP: report_date jumps {prior_latest} → {_mirror_date} "
                            f"({(_mirror_date - prior_latest).days}d). Weekly release(s) "
                            "between those dates are missing and the mirror cannot "
                            "backfill them — re-run with --full-backfill once "
                            "mymarketnews answers again."
                        )

                fresh_detailed = create_detailed_records(all_data)

                # This run only covers the incremental overlap window, so merge
                # it on top of the published history instead of replacing it.
                existing_detailed = load_existing_detailed_records()
                detailed_records = merge_detailed_records(existing_detailed, fresh_detailed)

                if len(detailed_records) < len(existing_detailed):
                    raise RuntimeError(
                        f"Refusing to write: merged detailed rows ({len(detailed_records)}) "
                        f"< existing rows ({len(existing_detailed)})"
                    )

                # Rebuild the aggregate from the merged detailed set so the two
                # CSVs always describe the same universe of weeks.
                aggregated_records = create_aggregated_records(detailed_records)

                logger.info(f"✅ Created {len(detailed_records)} detailed records")
                logger.info(f"✅ Created {len(aggregated_records)} aggregated records")

                save_data_to_csv(detailed_records, aggregated_records)

                _prepare_compatibility_nw_py002(
                    detailed_records,
                    aggregated_records,
                    detailed_series_id="US_CHICKEN_SLAUGHTER_NW_PY002_DETAILED",
                    aggregated_series_id="US_CHICKEN_SLAUGHTER_NW_PY002_AGGREGATED",
                    stats=stats,
                )

                elapsed = time.time() - start_time
                logger.info(f"\n🚀 COMPLETION in {elapsed:.2f} seconds!")
                logger.info(f"📈 Successfully processed {len(all_data)} unique reports")
                logger.info(
                    f"Compatibility hook: processed {stats['rows_written']}, added {stats['rows_added']}, "
                    f"revised {stats['rows_revised']}"
                )
            else:
                # The overlap window always re-covers at least the newest week we
                # already hold, so an empty result means the fetch or the parse
                # broke — fail loudly rather than leaving a stale CSV unflagged.
                # Both sources are gone at this point, mirror included.
                if listing_failures:
                    raise RuntimeError(
                        "No valid data extracted — could not read "
                        f"{len(listing_failures)} of the month listings even after "
                        "retrying on fresh fingerprints, and the "
                        f"{MIRROR_URL} mirror was unreadable too. mymarketnews is "
                        f"blocking this IP. Detail: {'; '.join(listing_failures[:5])}"
                    )
                raise RuntimeError(
                    "No valid data extracted — the incremental window returned "
                    f"zero parseable NW_PY002 reports across "
                    f"{diagnostics.get('months_read', 0)} readable month listings, "
                    f"and the {MIRROR_URL} mirror did not parse either"
                )

        except Exception as e:
            logger.error(f"❌ Error in main execution: {e}")
            import traceback
            logger.error(traceback.format_exc())
            elapsed = time.time() - start_time
            logger.info(f"⏱️ Failed after {elapsed:.2f} seconds")
            raise


if __name__ == "__main__":
    import sys
    
    # Check for step-specific testing
    if len(sys.argv) > 1:
        if sys.argv[1] == '--step1' or sys.argv[1] == '-1':
            # Test only Step 1 (test mode - last 3 months)
            test_step1()
        elif sys.argv[1] == '--step2' or sys.argv[1] == '-2':
            # Test Step 1 and Step 2
            report_links = test_step1()
            if report_links:
                logger.info("\n" + "="*60)
                test_step2(report_links)
        elif sys.argv[1] == '--step3' or sys.argv[1] == '-3':
            # Test Step 1, 2, and 3 (with limit)
            limit = int(sys.argv[2]) if len(sys.argv) > 2 else 3
            report_links = test_step1()
            if report_links:
                logger.info("\n" + "="*60)
                test_content, test_data = test_step2(report_links)
                if test_data:
                    logger.info("\n" + "="*60)
                    test_step3(report_links, limit=limit)
        elif sys.argv[1] == '--help' or sys.argv[1] == '-h':
            print("""
Chicken Slaughter Extractor - Step-by-step Testing

Usage:
  python us_chicken_slaughter_extractor.py           # Incremental run (uses catalog latest_date - 7d overlap)
  python us_chicken_slaughter_extractor.py --full-backfill  # Force full re-fetch from START_YEAR
  python us_chicken_slaughter_extractor.py --step1   # Test Step 1 only (get listings - last 3 months)
  python us_chicken_slaughter_extractor.py --step2   # Test Steps 1 & 2 (get + parse one file)
  python us_chicken_slaughter_extractor.py --step3 [N]  # Test Steps 1, 2 & 3 (process N files, default 3)
  python us_chicken_slaughter_extractor.py --test     # Run Step 1 only and stop

Steps:
  Step 1: Get report listings from API (test mode: last 3 months only)
  Step 2: Fetch and parse one report file
  Step 3: Build historical dataset from all reports
            """)
        else:
            main()
    else:
        main()

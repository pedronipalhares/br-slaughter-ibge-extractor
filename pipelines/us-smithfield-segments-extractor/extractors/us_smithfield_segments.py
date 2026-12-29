"""Quarterly Smithfield Foods segment financials from its investor-relations releases.

The IR press-release index is deliberately used instead of a hard-coded list of
filings: it makes the extractor suitable for the next earnings release.  Smithfield
uses a 52/53-week fiscal calendar, so ``DATE`` is the actual period-end printed in
each release (not an inferred calendar-quarter end).  Only a release with a
three-month segment table is accepted; annual numbers are therefore never emitted
as a made-up Q4.
"""

from __future__ import annotations

import argparse
import io
import logging
import re
from datetime import date
from typing import Iterable
from urllib.parse import urljoin

import pandas as pd
import requests
from bs4 import BeautifulSoup

from import_utils import save_dataset


INDEX_URL = "https://investors.smithfieldfoods.com/news-events/press-releases"
OUTPUT_FILENAME = "US_SMITHFIELD_SEGMENTS.csv"
SEGMENTS = ("Packaged Meats", "Fresh Pork", "Hog Production", "Other", "Consolidated")
DATE_RE = re.compile(r"(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2},\s+20\d{2}")
LOG = logging.getLogger(__name__)


def _text(value: object) -> str:
    return "" if pd.isna(value) else re.sub(r"\s+", " ", str(value).replace("\xa0", " ")).strip()


def _amount(cells: Iterable[object]) -> float | None:
    """Read the first dollar amount, including HTML-split parenthesized losses."""
    text = " ".join(_text(cell) for cell in cells)
    match = re.search(r"\(\s*([\d,]+)\s*\)|(?<![\d.])(-?[\d][\d,]*(?:\.\d+)?)", text)
    if not match:
        return None
    return -float(match.group(1).replace(",", "")) if match.group(1) else float(match.group(2).replace(",", ""))


def _current_value(table: pd.DataFrame, label: str, last: bool = False) -> float | None:
    """Get a current-quarter value from the first (current) amount block."""
    labels = table.iloc[:, 0].map(_text).str.lower()
    # Prefer an exact total row ("Operating profit") over the table caption
    # ("Operating profit (loss):") when requesting consolidated results.
    rows = table.index[labels.eq(label.lower())]
    if len(rows) == 0:
        rows = table.index[labels.str.startswith(label.lower())]
    if len(rows) == 0:
        return None
    # Current amounts are in columns 1--3; columns after that are prior year.
    return _amount(table.loc[rows[-1] if last else rows[0]].iloc[1:4])


def _adjusted_value(table: pd.DataFrame, segment: str) -> float | None:
    """Read a segment from the wide adjusted-operating-profit reconciliation."""
    adjusted_rows = table.index[table.iloc[:, 0].map(_text).str.lower().str.startswith("adjusted operating profit")]
    if len(adjusted_rows) == 0:
        return None
    header_rows = min(3, len(table))
    for col in range(1, table.shape[1]):
        header = " ".join(_text(table.iat[row, col]) for row in range(header_rows)).lower()
        if header.strip().startswith(segment.lower()):
            # Each segment occupies four cells: currency, amount, parentheses, spacer.
            return _amount(table.loc[adjusted_rows[0]].iloc[col:col + 4])
    return None


def _operating_value(table: pd.DataFrame, label: str) -> float | None:
    """Select a GAAP operating-profit row, excluding the later margin block.

    The FY24 release puts sales and operating profit in one table; newer
    releases put operating profit and its margin in one table.  The last
    matching row before the margin heading handles both layouts.
    """
    labels = table.iloc[:, 0].map(_text).str.lower()
    rows = table.index[labels.eq(label.lower())]
    if len(rows) == 0:
        rows = table.index[labels.str.startswith(label.lower())]
    margins = table.index[labels.str.contains("margin")]
    if len(margins):
        rows = rows[rows < margins[0]]
    return _amount(table.loc[rows[-1]].iloc[1:4]) if len(rows) else None


def _period_end(html: str, tables: list[pd.DataFrame]) -> date | None:
    """Use the release's reported quarter end, with the first table as fallback."""
    soup = BeautifulSoup(html, "html.parser")
    body = soup.get_text(" ", strip=True)
    match = re.search(r"(?:quarter|year)\s+ended\s+(%s)" % DATE_RE.pattern, body, re.I)
    candidate = match.group(1) if match else None
    if not candidate and tables:
        joined = " ".join(_text(v) for v in tables[0].iloc[:3].values.ravel())
        match = DATE_RE.search(joined)
        candidate = match.group(0) if match else None
    return pd.Timestamp(candidate).date() if candidate else None


def _release_date(html: str) -> date | None:
    soup = BeautifulSoup(html, "html.parser")
    meta = soup.find("meta", {"class": "elastic", "name": "published_time"})
    if meta and meta.get("content"):
        return pd.Timestamp(meta["content"]).date()
    published = soup.find("meta", {"property": "article:published_time"})
    return pd.Timestamp(published["content"]).date() if published and published.get("content") else None


def _release_urls(session: requests.Session, timeout: int, max_pages: int) -> list[str]:
    """Discover results releases from Smithfield's public, paginated IR index."""
    urls: set[str] = set()
    pages = 1
    for page in range(1, max_pages + 1):
        response = session.get(INDEX_URL, params={"page": page}, timeout=timeout)
        response.raise_for_status()
        soup = BeautifulSoup(response.text, "html.parser")
        if page == 1:
            pages = min(max_pages, max([int(x.get("value", "").rsplit("=", 1)[-1]) for x in soup.select("#pagination--mobile-select option") if x.get("value", "").rsplit("=", 1)[-1].isdigit()] or [1]))
        for link in soup.select('a[href*="/detail/"]'):
            text = link.get_text(" ", strip=True).lower()
            # Headlines vary from "reports" to a marketing statement.  Keep
            # all quarter/half-year candidates and let the table requirement
            # below reject non-financial news; announcement pages are excluded.
            if ("quarter" in text or "first half" in text or ("fiscal" in text and "report" in text)) and "to announce" not in text:
                urls.add(urljoin(INDEX_URL, link["href"]))
        if page >= pages:
            break
    return sorted(urls)


def _parse_release(url: str, session: requests.Session, timeout: int) -> list[dict]:
    response = session.get(url, timeout=timeout)
    response.raise_for_status()
    html = response.text
    tables = pd.read_html(io.StringIO(html), flavor="lxml")
    sales = next((t for t in tables if t.shape[1] >= 4 and any(_text(v).lower().startswith("sales by segment") for v in t.iloc[:, 0])), None)
    operating = next((t for t in tables if t.shape[1] >= 4 and any(_text(v).lower().startswith("operating profit") for v in t.iloc[:, 0]) and t.shape[1] < 20), None)
    if operating is None:
        operating = next((t for t in tables if t.shape[1] >= 4 and {"packaged meats", "fresh pork", "hog production"}.issubset(set(t.iloc[:, 0].map(_text).str.lower()))), None)
    # Older releases use 14 columns (two columns per segment); newer releases
    # use four.  Select the widest reconciliation so a consolidated-only table
    # cannot hide the segment reconciliation.
    adjusted_candidates = [t for t in tables if t.shape[1] >= 2 and any(_text(v).lower().startswith("adjusted operating profit") for v in t.iloc[:, 0])]
    adjusted = max(adjusted_candidates, key=lambda t: t.shape[1], default=None)
    period_end, release_date = _period_end(html, tables), _release_date(html)
    if not (sales is not None and operating is not None and period_end and release_date):
        return []
    consolidated_adjusted = _adjusted_value(adjusted, "Consolidated") if adjusted is not None else None
    if consolidated_adjusted is None and adjusted is not None:
        consolidated_adjusted = _current_value(adjusted, "Adjusted operating profit", last=True)
    return [{
        "DATE": period_end.isoformat(),
        "RELEASE_DATE": release_date.isoformat(),
        "SEGMENT": segment,
        "SALES_USD_M": _current_value(sales, segment) if segment != "Consolidated" else (_current_value(sales, "Consolidated sales") or _current_value(sales, "Sales", last=True)),
        "OPERATING_PROFIT_USD_M": _operating_value(operating, segment if segment != "Consolidated" else "Operating profit"),
        "ADJ_OPERATING_PROFIT_USD_M": (_adjusted_value(adjusted, segment) if adjusted is not None else None) if segment != "Consolidated" else consolidated_adjusted,
        "_SOURCE": url,
    } for segment in SEGMENTS]


def fetch_segments(timeout: int = 30, max_pages: int = 20) -> pd.DataFrame:
    """Return the latest official quarterly values, keyed by real fiscal period end."""
    session = requests.Session()
    session.headers["User-Agent"] = "data-extratos Smithfield segment extractor"
    records: list[dict] = []
    for url in _release_urls(session, timeout, max_pages):
        try:
            records.extend(_parse_release(url, session, timeout))
        except (requests.RequestException, ValueError, OSError) as exc:
            LOG.warning("Skipping Smithfield release %s: %s", url, exc)
    if not records:
        raise RuntimeError("No Smithfield quarterly segment releases could be parsed")
    frame = pd.DataFrame(records)
    # A corrected/reissued release wins; the numeric IR id is monotonic in the URL.
    frame["_ID"] = frame["_SOURCE"].str.extract(r"/detail/(\d+)")[0].astype(int)
    frame = frame.sort_values(["DATE", "SEGMENT", "RELEASE_DATE", "_ID"]).drop_duplicates(["DATE", "SEGMENT"], keep="last")
    return frame[["DATE", "RELEASE_DATE", "SEGMENT", "SALES_USD_M", "OPERATING_PROFIT_USD_M", "ADJ_OPERATING_PROFIT_USD_M"]].sort_values(["DATE", "SEGMENT"]).reset_index(drop=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default=OUTPUT_FILENAME, help="CSV filename under DATASETS_DIR")
    parser.add_argument("--max-pages", type=int, default=20, help="maximum IR index pages to inspect")
    parser.add_argument("--timeout", type=int, default=30)
    args = parser.parse_args()
    path = save_dataset(fetch_segments(timeout=args.timeout, max_pages=args.max_pages), args.output, index=False)
    LOG.info("Saved %s", path)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    main()

"""National registered CPR aggregates from official MAPA bulletins and releases.

No import-time I/O. Dates refer to the observation month, not the fetch day.
Registered obligations overlap bank loans/securitization and must not be summed.
"""
from import_utils import get_datasets_dir, save_dataset

import hashlib
import io
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin

import pandas as pd
import pdfplumber
import requests
from bs4 import BeautifulSoup

ARCHIVE = "https://www.gov.br/agricultura/pt-br/assuntos/politica-agricola/boletim-de-financas-privadas-do-agro"
NEWS = "https://www.gov.br/agricultura/pt-br/assuntos/noticias"
CACHE = Path(__file__).resolve().parents[1] / "cache" / "cpr"
MONTHS = dict(zip("jan fev mar abr mai jun jul ago set out nov dez".split(), range(1, 13)))
MONTH_RE = r"(?:jan|fev|mar|abr|mai|jun|jul|ago|set|out|nov|dez)[a-zç]*"
DATE_RE = rf"({MONTH_RE})[./\s-]+(20\d{{2}}|\d{{2}})\b"
NUMBER_RE = r"(?<!\w)(?:\d[\d.]*,\d+|\d+(?:\.\d+)?|[-–—])(?!\w)"
COLS = ["DATE", "Metric", "Value", "Unit", "Period_Start", "Bulletin_Date",
        "Published_Date", "Source_URL", "Source_Page", "Quality_Note"]
METRICS = {
    "STOCK": ("BR_CPR_STOCK", "BRLbn"),
    "COUNT": ("BR_CPR_COUNT", "titles"),
    "AVERAGE_TICKET": ("BR_CPR_AVERAGE_TICKET", "BRLmn"),
    "REGISTRATIONS_CROP_YTD": ("BR_CPR_REGISTRATIONS_CROP_YTD", "BRLbn"),
}


def number(value):
    """MAPA tables use Brazilian decimal commas; dashes are missing, not zero."""
    value = value.strip()
    if value in {"-", "–", "—"}:
        return None
    if "," in value:
        value = value.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"\d{1,3}(?:\.\d{3})+", value):
        value = value.replace(".", "")
    return float(value)


def period(month, year):
    year = int(year)
    year = year + 2000 if year < 100 else year
    return f"{year:04d}-{MONTHS[month[:3].lower()]:02d}-01"


def get(url, binary=False):
    """Conditional daily refresh of PDFs, including historical revisions."""
    if not binary:
        response = requests.get(url, timeout=45, headers={"User-Agent": "data-extratos/CPR"})
        response.raise_for_status()
        return response.content
    CACHE.mkdir(parents=True, exist_ok=True)
    path = CACHE / (hashlib.sha256(url.encode()).hexdigest() + ".pdf")
    meta = path.with_suffix(".json")
    headers = {"User-Agent": "data-extratos/CPR"}
    if path.exists():
        age = datetime.now(timezone.utc).timestamp() - path.stat().st_mtime
        if age < 86400:
            return path.read_bytes()
        if meta.exists():
            previous = json.loads(meta.read_text())
            for key in ("ETag", "Last-Modified"):
                if previous.get(key):
                    headers[{"ETag": "If-None-Match", "Last-Modified": "If-Modified-Since"}[key]] = previous[key]
    response = requests.get(url, timeout=60, headers=headers)
    if response.status_code == 304 and path.exists():
        path.touch()
        return path.read_bytes()
    response.raise_for_status()
    if not response.content.startswith(b"%PDF"):
        raise ValueError("Download is not a PDF")
    staging = path.with_suffix(".tmp")
    staging.write_bytes(response.content)
    staging.replace(path)
    meta.write_text(json.dumps({k: response.headers.get(k, "") for k in ("ETag", "Last-Modified")}))
    return response.content


def discover_bulletins():
    """Follow all archive pages; never interpret an HTTP failure as the end."""
    urls = []
    for start in range(0, 901, 30):
        page = ARCHIVE + (f"?b_start:int={start}" if start else "")
        soup = BeautifulSoup(get(page), "html.parser")
        links = [a["href"].split("?")[0] for a in soup.select('a[href$="/view"]')
                 if a["href"].startswith(ARCHIVE + "/")]
        new = [u for u in links if u not in urls]
        if not new:
            if not urls:
                raise ValueError("No MAPA bulletin links discovered")
            return urls
        urls.extend(new)
    raise ValueError("MAPA archive pagination exceeded safeguard")


def discover_news():
    """Recent releases bridge the lag between the bulletin archive and news."""
    urls = []
    for start in range(0, 301, 30):
        soup = BeautifulSoup(get(NEWS + (f"?b_start:int={start}" if start else "")), "html.parser")
        for a in soup.select("a[href]"):
            url = urljoin(NEWS, a["href"]).split("?")[0]
            label = (a.get_text(" ", strip=True) + " " + url).lower()
            if url.startswith(NEWS + "/") and (re.search(r"\bcprs?\b", label) or "financas-privadas" in label):
                if url not in urls:
                    urls.append(url)
    return urls


def published_date(soup):
    text = soup.get_text(" ", strip=True)
    match = re.search(r"Publicado em (\d{2}/\d{2}/20\d{2})", text)
    return pd.to_datetime(match[1], dayfirst=True).date().isoformat() if match else ""


def parse_pdf(pages, url, bulletin_date="", published=""):
    """Read labeled tables only; chart axes and chart shapes are never data."""
    rows = []

    def emit(date, metric, value, page, start=""):
        if value is None:
            return
        rows.append(dict(zip(COLS, [date, metric, value, METRICS[metric][1], start,
                                   bulletin_date, published, url, page, "MAPA explicit table"])))

    for page_no, text in enumerate(pages, 1):
        dates = []
        crops = []
        cpr_detail = bool(re.search(r"Quantidade\s*\(milhares\)", text, re.I))
        for raw_line in text.splitlines():
            line = re.sub(r"\s+", " ", raw_line).strip()
            found = [period(m, y) for m, y in re.findall(DATE_RE, line, re.I)]
            if len(found) >= 2:
                dates = found
                continue
            if line.startswith("Safra"):
                crops = re.findall(r"(20\d{2})/\d{2}", line)
                continue
            rules = [(r"^CPR\b", "STOCK", 1),
                     (r"^Quantidade\s*\(milhares\)", "COUNT", 1000),
                     (r"^T[ií](?:quete|cket)\s+M[eé]dio\s*\(R\$ milh[oõ]es\)", "AVERAGE_TICKET", 1)]
            if cpr_detail:
                rules.append((r"^Estoque\s*\(R\$ bilh[oõ]es\)", "STOCK", 1))
            for pattern, metric, scale in rules:
                match = re.match(pattern, line, re.I)
                if not match or not dates:
                    continue
                cells = re.findall(NUMBER_RE, line[match.end():])
                if len(cells) < len(dates):
                    continue
                for date, cell in zip(dates, cells):
                    value = number(cell)
                    emit(date, metric, None if value is None else value * scale, page_no)
            match = re.match(r"^Registros\s*\(R\$ bilh[oõ]es\)", line, re.I)
            if match and cpr_detail and dates and crops:
                cells = re.findall(NUMBER_RE, line[match.end():])
                if len(cells) < len(crops):
                    continue
                month = pd.Timestamp(dates[-1]).month
                for year, cell in zip(crops, cells):
                    end_year = int(year) + (month < 7)
                    emit(f"{end_year}-{month:02d}-01", "REGISTRATIONS_CROP_YTD", number(cell), page_no,
                         f"{year}-07-01")
    return pd.DataFrame(rows, columns=COLS).drop_duplicates(["DATE", "Metric", "Period_Start"], keep="first")


def parse_news(text, url, published=""):
    """Accept explicit CPR prose with an explicit year and reference month."""
    text = re.sub(r"\s+", " ", text)
    rows = []
    context = re.search(rf"(?:referentes a|Em) ({MONTH_RE}) de (20\d{{2}})", text, re.I)
    if not context or not re.search(r"\bCPR\b", text):
        return pd.DataFrame(columns=COLS)
    date = period(context[1], context[2])

    def emit(metric, value, start=""):
        rows.append(dict(zip(COLS, [date, metric, value, METRICS[metric][1], start, "", published,
                                   url, "", "MAPA explicit release; rounded source figures"])))

    # Bound the CPR paragraph: later LCA/CRA/Fiagro values cannot fill its fields.
    body = text[context.end():]
    body = re.split(r"Em relação à|No caso d|Letra de Crédito|Certificado de Recebíveis", body, flags=re.I)[0]
    stock = re.search(r"(?:totalizaram|somaram|totalizando) R\$\s*([\d.,]+) bilhões", body, re.I)
    count = re.search(r"([\d.,]+) mil cédulas", body, re.I)
    ticket = re.search(r"(?:ticket|tíquete) médio (?:foi de |de )?R\$\s*([\d.,]+) milh(?:ão|ões)", body, re.I)
    if stock:
        emit("STOCK", number(stock[1]))
    if count:
        emit("COUNT", number(count[1]) * 1000)
    if ticket:
        emit("AVERAGE_TICKET", number(ticket[1]))
    crop = re.search(rf"entre ({MONTH_RE}) e ({MONTH_RE}).*?safra (20\d{{2}})/\d{{2}}.*?registrad[ao]s? R\$\s*([\d.,]+) bilhões", body, re.I)
    if crop and MONTHS[crop[2][:3].lower()] == pd.Timestamp(date).month:
        start_year = int(crop[3]) + (MONTHS[crop[1][:3].lower()] < 7)
        end_year = int(crop[3]) + (MONTHS[crop[2][:3].lower()] < 7)
        if end_year == pd.Timestamp(date).year:
            emit("REGISTRATIONS_CROP_YTD", number(crop[4]), period(crop[1], start_year))
    first = re.search(rf"emitidos em ({MONTH_RE}), primeiro mês da safra (20\d{{2}})/\d{{2}}.*?registrad[ao]s? R\$\s*([\d.,]+) bilhões", body, re.I)
    if first and period(first[1], first[2]) == date:
        emit("REGISTRATIONS_CROP_YTD", number(first[3]), date)
    return pd.DataFrame(rows, columns=COLS)


def read_source(url):
    """One source with health; unsuccessful refreshes do not erase old history."""
    health = {"Source_URL": url, "Status": "failed", "Rows": 0, "Latest_Observation": "", "Detail": ""}
    try:
        soup = BeautifulSoup(get(url), "html.parser")
        published = published_date(soup)
        if url.startswith(ARCHIVE):
            download = soup.select_one('a[href*="@@download/file"]')
            if not download:
                raise ValueError("Bulletin download link missing")
            file_url = urljoin(url, download["href"])
            match = re.search(rf"({MONTH_RE})[._-]?(20\d{{2}})", url, re.I)
            edition = period(match[1], match[2]) if match else ""
            with pdfplumber.open(io.BytesIO(get(file_url, binary=True))) as pdf:
                pages = [p.extract_text() or "" for p in pdf.pages]
            frame = parse_pdf(pages, url, edition, published)
        else:
            frame = parse_news((soup.select_one("#content") or soup).get_text(" ", strip=True), url, published)
        health.update(Status="ok" if len(frame) else "unsupported", Rows=len(frame),
                      Latest_Observation=frame.DATE.max() if len(frame) else "")
        return frame, health
    except Exception as exc:
        health["Detail"] = str(exc)[:240]
        return pd.DataFrame(columns=COLS), health


def merge_vintages(old, fresh, processed):
    """Replace sources with affirmative rows; empty parses do not prove deletion."""
    old = old[~old.Source_URL.isin(processed)] if not old.empty else old
    parts = [f for f in (old, fresh) if not f.empty]
    result = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=COLS)
    return result.drop_duplicates(["DATE", "Metric", "Period_Start", "Source_URL"], keep="last")


def select_latest(vintages):
    """Latest edition wins; missing publication dates never beat known dates."""
    frame = vintages.copy()
    edition = pd.to_datetime(frame.Bulletin_Date, errors="coerce")
    published = pd.to_datetime(frame.Published_Date, errors="coerce")
    frame["__revision"] = published.fillna(edition)
    frame["__table"] = frame.Quality_Note.eq("MAPA explicit table")
    # Later publications supersede rounded news. Prefer tables on ties.
    frame = frame.sort_values(["__revision", "__table", "Source_URL"], na_position="first", kind="stable")
    frame = frame.drop_duplicates(["DATE", "Metric", "Period_Start"], keep="last")
    frame = frame.drop(columns=["__revision", "__table"]).sort_values(["DATE", "Metric"]).reset_index(drop=True)
    values = frame.pivot_table(index="DATE", columns="Metric", values="Value", aggfunc="first")
    if {"STOCK", "COUNT", "AVERAGE_TICKET"}.issubset(values.columns):
        implied = values.STOCK * 1000 / values.COUNT.where(values.COUNT.gt(0))
        # Counts/tickets are rounded and can come from different revised editions.
        bad = values.index[(implied - values.AVERAGE_TICKET).abs() > (implied.abs() * 0.03 + 0.02)]
        mask = frame.DATE.isin(bad) & frame.Metric.isin(["STOCK", "COUNT", "AVERAGE_TICKET"])
        frame.loc[mask, "Quality_Note"] += "; stock/count/ticket do not reconcile within rounding allowance; reported values retained"
    return frame


def validate(frame):
    if frame.empty:
        raise ValueError("No CPR observations parsed; existing outputs retained")
    dates = pd.to_datetime(frame.DATE, errors="coerce")
    if dates.isna().any() or (dates.dt.day != 1).any() or not frame.Metric.isin(METRICS).all():
        raise ValueError("Invalid observation keys")
    values = pd.to_numeric(frame.Value, errors="coerce")
    if values.isna().any() or (values < 0).any():
        raise ValueError("Invalid CPR values")
    stocks = frame.loc[frame.Metric.eq("STOCK"), "DATE"]
    if stocks.nunique() < 2:
        raise ValueError("Insufficient CPR stock history")
    flows = frame[frame.Metric.eq("REGISTRATIONS_CROP_YTD")]
    starts = pd.to_datetime(flows.Period_Start, errors="coerce")
    ends = pd.to_datetime(flows.DATE)
    if starts.isna().any() or (starts.dt.month != 7).any() or (starts > ends).any() or ((ends - starts).dt.days > 366).any():
        raise ValueError("Invalid CPR crop-season periods")
    if (pd.Timestamp.now(tz="America/Sao_Paulo").tz_localize(None) - pd.Timestamp(stocks.max())).days > 110:
        raise ValueError("CPR stock history is older than 110 days")


def run():
    health, urls = [], []
    for label, discover in (("BULLETIN_DISCOVERY", discover_bulletins), ("NEWS_DISCOVERY", discover_news)):
        try:
            found = discover()
            urls.extend(found)
            health.append(dict(Source_URL=label, Status="ok", Rows=len(found), Latest_Observation="", Detail=""))
        except Exception as exc:
            health.append(dict(Source_URL=label, Status="failed", Rows=0, Latest_Observation="", Detail=str(exc)[:240]))
    frames = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        for frame, status in pool.map(read_source, dict.fromkeys(urls)):
            if not frame.empty:
                frames.append(frame)
            health.append(status)
    fresh = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=COLS)
    health_frame = pd.DataFrame(health).assign(Fetched_At=datetime.now(timezone.utc).isoformat())
    save_dataset(health_frame, "BR_CPR_HEALTH.csv")
    # A source outage must not be reported as a successful refresh using old rows.
    if not fresh.Metric.eq("STOCK").any():
        raise ValueError("No stock values fetched; existing CPR outputs retained")
    path = get_datasets_dir() / "BR_CPR_VINTAGES.csv"
    old = pd.read_csv(path, keep_default_na=False) if path.exists() else pd.DataFrame(columns=COLS)
    processed = fresh.Source_URL.unique().tolist()
    vintages = merge_vintages(old, fresh, processed)
    market = select_latest(vintages)
    validate(market)
    outputs = {"BR_CPR_VINTAGES.csv": vintages, "BR_CPR_MARKET.csv": market}
    for metric, (stem, _) in METRICS.items():
        frame = market[market.Metric.eq(metric)].copy()
        frame = frame.rename(columns={"Value": stem})
        columns = ["DATE", stem] + (["Period_Start"] if metric == "REGISTRATIONS_CROP_YTD" else [])
        outputs[stem + ".csv"] = frame[columns]
    for name, frame in outputs.items():
        save_dataset(frame, name)
    return {name: len(frame) for name, frame in outputs.items()}


if __name__ == "__main__":
    print(run())

import pandas as pd
import warnings
import logging
import sys
from pathlib import Path
import ssl
import tempfile
import py7zr
import os
import functools
import requests
from ftplib import FTP
from datetime import datetime, timedelta
import time
import concurrent.futures
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
import gc
import urllib3
import hashlib
import json
import shutil
import uuid
import threading

# Try to import from extractors.utils first, then fall back to utils
try:
    from extractors.utils import save_dataset, ensure_datasets_dir
except ImportError:
    from import_utils import save_dataset, ensure_datasets_dir

# Offline compatibility. `offline_io` is a top-level package at the repo root;
# add the parent dir to sys.path so this works when run from extractors/.
# Tolerant to import failure so the extractor still runs without Offline.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from utils.atomic_io import atomic_write
try:
    from offline_io import track_run, insert_caged_events, record_caged_sectors
    OFFLINE_ENABLED = True
except Exception as _e:  # noqa: BLE001
    logging.getLogger(__name__).warning("offline_io not available: %s", _e)
    OFFLINE_ENABLED = False
    def track_run(_name):  # type: ignore[no-redef]
        from contextlib import nullcontext
        return nullcontext({"run_id": None, "rows_written": 0, "rows_added": 0, "rows_revised": 0})
    def insert_caged_events(*_a, **_kw):  # type: ignore[no-redef]
        class _R:
            sector = ""
            rows_written = rows_deleted = dates_touched = 0
        return _R()
    def record_caged_sectors(_rows):  # type: ignore[no-redef]
        return 0

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# This discontinued, unused sector series stopped in 2023. Excluding it from
# the mapping prevents the extractor from recreating its deleted dataset.
EXCLUDED_SECTORS = {'Production - Isotonics'}

# Suppress warnings
warnings.filterwarnings("ignore")
warnings.simplefilter(action='ignore', category=FutureWarning)
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# Configure SSL


def ensure_dir(path: Path) -> Path:
    """Ensure a directory exists and return its path"""
    path.mkdir(parents=True, exist_ok=True)
    return path

def ensure_temp_dir() -> Path:
    """Ensure the temp directory exists and return its path"""
    # Get the parent directory of extractors (main project directory)
    project_root = Path(__file__).parent.parent
    return ensure_dir(project_root / 'temp')

from utils.caged_raw_store import raw_directory, initialize_raw_store, raw_store_lock

class CAGEDExtractor:
    def __init__(self):
        self.ftp_host = 'ftp.mtps.gov.br'
        self.ftp_user = 'Anonymous'
        self.ftp_pass = ''
        self.remote_directory = "NOVO CAGED"
        self.temp_dir = raw_directory()
        initialize_raw_store(self.temp_dir)
        # Raw downloads are deliberately kept separate from derived cache entries.
        # A cache can be discarded; the downloaded historical evidence cannot.
        self.cache_dir = ensure_dir(Path(__file__).parent.parent / 'cache' / 'caged_processed')
        self._remote_manifest_lock = threading.Lock()
        
        # Use the imported ensure_datasets_dir function
        try:
            from extractors.utils import ensure_datasets_dir as imported_ensure_datasets_dir
            self.datasets_dir = imported_ensure_datasets_dir()
        except ImportError:
            from import_utils import ensure_datasets_dir as imported_ensure_datasets_dir
            self.datasets_dir = imported_ensure_datasets_dir()
        
        self.current_year = datetime.now().year
        self.current_month = datetime.now().month
        self.start_year = int(os.getenv("BACKFILL_START_YEAR", "2020"))  # CAGED data starts from 2020
        
        # Load grouping files
        self.groupings = self._load_groupings()
        self.grouping_fingerprint = self._grouping_fingerprint()
        self.transform_fingerprint = self._transform_fingerprint()
        
        logger.info(f"Initialized CAGED Employment Extractor")
        logger.info(f"Current year: {self.current_year}, month: {self.current_month}")
        logger.info(f"Datasets directory: {self.datasets_dir}")
        logger.info(f"Temp directory: {self.temp_dir}")

    @staticmethod
    def _sha256(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open('rb') as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b''):
                digest.update(block)
        return digest.hexdigest()

    def _grouping_fingerprint(self) -> str:
        grouping_file = Path('groupings/CAGED.xlsx')
        return self._sha256(grouping_file) if grouping_file.exists() else 'missing'

    def _transform_fingerprint(self) -> str:
        """Invalidate checkpoints whenever this transformation implementation changes."""
        return hashlib.sha256(
            (self._sha256(Path(__file__)) + ':' + self.grouping_fingerprint).encode()
        ).hexdigest()[:20]

    def _cache_path(self, raw_sha: str) -> Path:
        return self.cache_dir / self.transform_fingerprint / f'{raw_sha}.parquet'

    def _atomic_json(self, path: Path, value: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f'.{path.name}.{uuid.uuid4().hex}.tmp')
        temporary.write_text(json.dumps(value, sort_keys=True), encoding='utf-8')
        os.replace(temporary, path)

    def _read_json(self, path: Path) -> dict:
        try:
            return json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError, json.JSONDecodeError):
            return {}

    def _load_groupings(self) -> dict:
        """Load all grouping files from CAGED.xlsx"""
        try:
            groupings = {}
            grouping_file = Path('groupings/CAGED.xlsx')
            
            if not grouping_file.exists():
                logger.warning(f"Grouping file not found: {grouping_file}")
                return groupings
            
            # Load different sheets
            sheets = ['UF', 'CITY', 'SECTOR', 'SIZE', 'TYPE']
            for sheet in sheets:
                try:
                    if sheet == 'UF':
                        df = pd.read_excel(grouping_file, sheet_name=sheet, header=None)
                        df.columns = ['uf', 'State']
                    elif sheet == 'CITY':
                        df = pd.read_excel(grouping_file, sheet_name=sheet)
                        df['Descrição'] = df['Descrição'].str.split('-', n=1, expand=True)[1]
                        df.columns = ['município', 'City_Name']
                    elif sheet == 'SECTOR':
                        df = pd.read_excel(grouping_file, sheet_name=sheet)
                        df.columns = ['subclasse', 'Sector_PT', 'Sector_EN', 'Group']
                        df = df[['subclasse', 'Sector_EN', 'Group']]
                        df = df[~df['Sector_EN'].isin(EXCLUDED_SECTORS)]
                    else:
                        df = pd.read_excel(grouping_file, sheet_name=sheet)
                    
                    groupings[sheet.lower()] = df
                    logger.info(f"Loaded {sheet} grouping with {len(df)} records")
                except Exception as e:
                    logger.warning(f"Could not load {sheet} sheet: {str(e)}")
            
            return groupings
        except Exception as e:
            logger.error(f"Error loading groupings: {str(e)}")
            return {}

    def _get_available_months(self) -> list:
        """Get list of available year-month combinations from FTP server"""
        available_months = []
        self._remote_metadata = {}
        try:
            with FTP(self.ftp_host) as ftp:
                ftp.encoding = 'iso-8859-1'
                ftp.login(self.ftp_user, self.ftp_pass)
                ftp.cwd(f"pdet/microdados/{self.remote_directory}")
                
                # List years
                years = []
                ftp.retrlines('LIST', lambda x: years.append(x.split()[-1]))
                years = [y for y in years if y.isdigit() and int(y) >= self.start_year]
                
                for year in years:
                    try:
                        ftp.cwd(year)  # Navigate to year directory (relative)
                        months = []
                        ftp.retrlines('LIST', lambda x: months.append(x.split()[-1]))
                        
                        for month in months:
                            if len(month) == 6 and month.startswith(year):
                                month_num = int(month[4:])
                                if 1 <= month_num <= 12:
                                    available_months.append((int(year), month_num))
                                    # Keep a single FTP control session for the
                                    # daily inventory/version sweep.
                                    ftp.cwd(month)
                                    self._remote_metadata[(int(year), month_num)] = self._remote_month_files(ftp)
                                    ftp.cwd('..')
                        
                        ftp.cwd('..')  # Go back to parent directory
                    except Exception as e:
                        logger.warning(f"Could not access year {year}: {str(e)}")
                        continue
                        
        except Exception as e:
            logger.error(f"Error getting available months: {str(e)}")
            
        available_months.sort()
        logger.info(f"Found {len(available_months)} available months")
        return available_months

    def _should_download_month(self, year: int, month: int, remote_files: dict | None = None) -> bool:
        """Decide from remote version metadata, not merely the presence of raw files."""
        month_files = list(self.temp_dir.glob(f'CAGED_{year}_{month:02d}_*.txt'))
        if not month_files:
            return True
        manifest = self._read_json(self.cache_dir / 'remote_manifest.json')
        prior = manifest.get(f'{year:04d}{month:02d}')
        # Migration bootstrap: existing raw files are historical evidence, not a
        # reason to fetch every old month in a newly deployed cache.
        if prior is None:
            return False
        # FTP servers vary wildly: MLSD facts, SIZE/MDTM facts, and names are all
        # accepted, but only a difference is treated as a restatement signal.
        if remote_files and prior != remote_files:
            logger.info("Remote archive metadata changed for %s-%02d", year, month)
            return True
        return False

    def _record_remote_metadata(self, year: int, month: int, remote_files: dict) -> None:
        """Serialised metadata receipt; observations are not download claims."""
        if not remote_files:
            return
        with self._remote_manifest_lock:
            path = self.cache_dir / 'remote_manifest.json'
            manifest = self._read_json(path)
            manifest.setdefault(f'{year:04d}{month:02d}', remote_files)
            self._atomic_json(path, manifest)

    def _remote_month_files(self, ftp: FTP) -> dict:
        """Return version facts for MOV archives in the current remote directory."""
        facts = {}
        try:
            for name, info in ftp.mlsd():
                if name.endswith('.7z') and 'MOV' in name:
                    facts[name] = {k: info[k] for k in ('size', 'modify', 'unique') if k in info}
        except Exception:
            names = []
            ftp.retrlines('LIST', lambda line: names.append(line.split()[-1]))
            for name in names:
                if name.endswith('.7z') and 'MOV' in name:
                    item = {}
                    for key, getter in (('size', ftp.size), ('modify', ftp.sendcmd)):
                        try:
                            item[key] = getter(name) if key == 'size' else getter(f'MDTM {name}')
                        except Exception:
                            pass
                    facts[name] = item
        return dict(sorted(facts.items()))

    def _download_file_from_ftp(self, year: int, month: int) -> bool:
        """Download and extract CAGED files for a specific month"""
        download_parts = []
        extract_dirs = []
        try:
            logger.info(f"Downloading CAGED data for {year}-{month:02d}")
            
            with FTP(self.ftp_host) as ftp:
                ftp.encoding = 'iso-8859-1'
                ftp.login(self.ftp_user, self.ftp_pass)
                ftp.cwd(f"pdet/microdados/{self.remote_directory}")
                ftp.cwd(str(year))
                ftp.cwd(f"{year}{month:02d}")
                
                remote_files = self._remote_month_files(ftp)
                mov_files = list(remote_files)
                
                if not mov_files:
                    logger.warning(f"No MOV files found for {year}-{month:02d}")
                    return False
                
                # Download and extract files
                extracted_files = []
                staged_files = []
                extracted_archives = 0
                for filename in mov_files:
                    local_7z_path = self.temp_dir / f'.{filename}.{uuid.uuid4().hex}.part'
                    download_parts.append(local_7z_path)
                    
                    # Download 7z file
                    logger.info(f"Downloading {filename}...")
                    with open(local_7z_path, 'wb') as local_file:
                        ftp.retrbinary(f'RETR {filename}', local_file.write)
                    
                    # Extract 7z file
                    try:
                        logger.info(f"Extracting {filename}...")
                        
                        # Create a temporary extraction directory
                        extract_dir = Path(tempfile.mkdtemp(prefix=f'caged-{year}{month:02d}-', dir=self.temp_dir))
                        extract_dirs.append(extract_dir)
                        
                        with py7zr.SevenZipFile(local_7z_path, mode='r') as archive:
                            archive.extractall(path=extract_dir)
                        
                        # Find extracted txt files in the extraction directory
                        txt_files = list(extract_dir.glob('*.txt'))
                        logger.info(f"Found {len(txt_files)} txt files after extraction")
                        archive_staged = []
                        for txt_file in txt_files:
                            # Move to final location with proper naming
                            new_name = f'CAGED_{year}_{month:02d}_{txt_file.stem}.txt'
                            final_path = self.temp_dir / new_name
                            staged_path = extract_dir / new_name
                            txt_file.rename(staged_path)
                            if staged_path.stat().st_size == 0:
                                raise RuntimeError(f"CAGED archive {filename} yielded an empty TXT")
                            archive_staged.append((staged_path, final_path))
                        if not archive_staged:
                            raise RuntimeError(f"CAGED archive {filename} yielded no TXT files")
                        staged_files.extend(archive_staged)
                        extracted_archives += 1
                        
                        # Clean up 7z file
                        local_7z_path.unlink(missing_ok=True)
                        
                    except Exception as e:
                        logger.error(f"Error extracting {filename}: {str(e)}")
                        local_7z_path.unlink(missing_ok=True)
                        continue
                
                existing = {path.name: path for path in self.temp_dir.glob(f'CAGED_{year}_{month:02d}_*.txt')}
                staged_names = {final.name for _, final in staged_files}
                if existing and staged_names != set(existing):
                    raise RuntimeError(
                        f"Remote CAGED month {year}-{month:02d} changed its raw file inventory; retaining prior evidence"
                    )
                if any(not staged.exists() or staged.stat().st_size == 0 for staged, _ in staged_files):
                    raise RuntimeError(f"CAGED month {year}-{month:02d} contains an empty extracted TXT")
                # Do not touch existing historical raw files until every archive
                # in this remote month was downloaded and extracted successfully.
                if staged_files and extracted_archives == len(mov_files):
                    backups = []
                    revision_changes = []
                    try:
                        for staged_path, final_path in staged_files:
                            # A content-identical remote archive must not churn a
                            # raw mtime or cause downstream aggregate rebuilding.
                            if final_path.exists() and self._sha256(staged_path) == self._sha256(final_path):
                                continue
                            # Persist a verified independent prior revision BEFORE
                            # replacing active raw bytes. No missing-file window and
                            # no truncated archive may justify dropping old evidence.
                            revision = None
                            if final_path.exists():
                                prior_sha = self._sha256(final_path)
                                revision = self.temp_dir / 'revisions' / prior_sha
                                if revision.exists():
                                    if self._sha256(revision) != prior_sha:
                                        raise RuntimeError(f"Corrupt retained CAGED revision: {revision}")
                                else:
                                    def preserve(path):
                                        shutil.copyfile(final_path, path)
                                        if self._sha256(path) != prior_sha:
                                            raise RuntimeError("Raw revision changed while archiving")
                                    atomic_write(revision, preserve)
                                revision_changes.append((final_path.name, prior_sha, self._sha256(staged_path)))
                            backups.append((final_path, revision))
                            atomic_write(final_path, lambda path, src=staged_path: shutil.copyfile(src, path))
                            extracted_files.append(final_path)
                    except Exception:
                        for final_path, revision in reversed(backups):
                            if revision:
                                atomic_write(final_path, lambda path, src=revision: shutil.copyfile(src, path))
                            else:
                                final_path.unlink(missing_ok=True)
                        raise
                    finally:
                        for extract_dir in extract_dirs:
                            shutil.rmtree(extract_dir, ignore_errors=True)
                    # Lock protects concurrent month completions from losing
                    # receipt entries in a read/modify/write race.
                    with self._remote_manifest_lock:
                        manifest = self._read_json(self.cache_dir / 'remote_manifest.json')
                        manifest[f'{year:04d}{month:02d}'] = remote_files
                        self._atomic_json(self.cache_dir / 'remote_manifest.json', manifest)
                        revisions = self._read_json(self.temp_dir / 'revisions' / 'manifest.json')
                        revisions.setdefault(f'{year:04d}{month:02d}', []).extend(
                            {'file': name, 'prior_sha256': prior, 'new_sha256': new}
                            for name, prior, new in revision_changes
                        )
                        self._atomic_json(self.temp_dir / 'revisions' / 'manifest.json', revisions)
                    logger.info(f"Successfully extracted {len(extracted_files)} files for {year}-{month:02d}")
                    return True
                else:
                    for staged_path, _ in staged_files:
                        shutil.rmtree(staged_path.parent, ignore_errors=True)
                    for extract_dir in extract_dirs:
                        shutil.rmtree(extract_dir, ignore_errors=True)
                    logger.warning(f"No files extracted for {year}-{month:02d}")
                    return False
                    
        except Exception as e:
            logger.error(f"Error downloading data for {year}-{month:02d}: {str(e)}")
            return False
        finally:
            for path in download_parts:
                path.unlink(missing_ok=True)
            for path in extract_dirs:
                shutil.rmtree(path, ignore_errors=True)

    def _get_remote_month_metadata(self, year: int, month: int) -> dict:
        """Cheap version check used for every listed month before deciding to fetch."""
        if getattr(self, '_remote_metadata', {}).get((year, month)) is not None:
            return self._remote_metadata[(year, month)]
        try:
            with FTP(self.ftp_host) as ftp:
                ftp.encoding = 'iso-8859-1'
                ftp.login(self.ftp_user, self.ftp_pass)
                ftp.cwd(f"pdet/microdados/{self.remote_directory}/{year}/{year}{month:02d}")
                return self._remote_month_files(ftp)
        except Exception as exc:
            logger.warning("Could not check remote version for %s-%02d: %s", year, month, exc)
            return {}

    def _rotate_content_revalidation(self, available_months: list[tuple[int, int]]) -> tuple[int, int] | None:
        """Select one historical month when the FTP exposes no trustworthy version facts."""
        historical = [item for item in available_months if item != (self.current_year, self.current_month)]
        if not historical:
            return None
        state_path = self.cache_dir / 'revalidation.json'
        state = self._read_json(state_path)
        index = int(state.get('next_index', 0)) % len(historical)
        chosen = historical[index]
        self._atomic_json(state_path, {'next_index': index + 1})
        return chosen

    def _download_and_save_temp(self) -> None:
        """Download CAGED data and save to temp folder - always check for new files available on FTP"""
        logger.info("Checking FTP server for new CAGED data...")
        
        available_months = self._get_available_months()
        recent = int(os.getenv("CAGED_RECENT_MONTHS", "0"))
        if recent < 0:
            raise ValueError("CAGED_RECENT_MONTHS must be nonnegative")
        if recent and available_months:
            available_months = sorted(available_months)[-recent:]
        
        if not available_months:
            logger.warning("No available months found on FTP server")
            return
        
        logger.info(f"Found {len(available_months)} months available on FTP server")
        
        # Always check which months need to be downloaded (no early exits)
        months_to_download = []
        rotating_month = self._rotate_content_revalidation(available_months)
        for year, month in available_months:
            remote_files = self._get_remote_month_metadata(year, month)
            should_download = self._should_download_month(year, month, remote_files)
            if (year, month) == rotating_month:
                # A bounded rotating content check catches upstream replacements
                # that keep size/MDTM values unchanged.
                should_download = True
            if should_download:
                months_to_download.append((year, month))
            else:
                self._record_remote_metadata(year, month, remote_files)
        
        if not months_to_download:
            logger.info("All available data already downloaded - no new files to download")
            return
        
        logger.info(f"Found {len(months_to_download)} new months to download: {months_to_download}")
        
        # Download data with parallel processing for efficiency
        def download_month(year_month):
            year, month = year_month
            return self._download_file_from_ftp(year, month)
        
        # Use ThreadPoolExecutor for parallel downloads
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as executor:
            results = list(executor.map(download_month, months_to_download))
        
        if not all(results):
            raise RuntimeError("One or more required CAGED month downloads failed; existing outputs were retained")
        successful_downloads = sum(results)
        logger.info(f"Successfully downloaded {successful_downloads}/{len(months_to_download)} new months")

    def _list_downloaded_files(self) -> list:
        """List all downloaded raw files"""
        txt_files = list(self.temp_dir.glob('CAGED_*.txt'))
        
        if not txt_files:
            logger.warning("No raw CAGED files found")
            return []
        
        logger.info(f"Found {len(txt_files)} raw CAGED files")
        for file in sorted(txt_files):
            logger.info(f"Raw file: {file.name}")
        
        return sorted(txt_files)

    def _read_csv_with_encoding(self, file_path: Path) -> pd.DataFrame:
        """Try to read CSV with different encodings"""
        encodings = ['utf-8', 'latin1', 'iso-8859-1', 'cp1252']
        
        for encoding in encodings:
            try:
                df = pd.read_csv(file_path, sep=';', decimal=',', encoding=encoding)
                logger.info(f"Successfully read {file_path.name} with {encoding} encoding")
                return df
            except Exception as e:
                logger.debug(f"Failed to read with {encoding}: {str(e)}")
                continue
        
        logger.error(f"Could not read {file_path} with any encoding")
        return None

    def _process_raw_files(self) -> dict:
        """Process raw files using content-addressed per-file Parquet checkpoints."""
        txt_files = self._list_downloaded_files()
        
        if not txt_files:
            logger.warning("No raw files to process")
            return {}
        
        # Load all groupings for processing
        groupings = self._load_all_groupings_for_processing()
        
        sector_data = {}
        total_processed = 0
        def process_single_file(file_path):
            try:
                raw_sha = self._sha256(file_path)
                cache_path = self._cache_path(raw_sha)
                try:
                    df = pd.read_parquet(cache_path) if cache_path.exists() else None
                except Exception as exc:
                    # A half-written/corrupt derived file is never authoritative.
                    logger.warning("Rebuilding corrupt CAGED checkpoint %s: %s", cache_path, exc)
                    cache_path.unlink(missing_ok=True)
                    df = None
                if df is None:
                    df = self._read_csv_fast(file_path)
                    if df is None:
                        raise RuntimeError(f"Could not parse required raw CAGED file {file_path}")
                    df['date'] = pd.to_datetime(df['competênciamov'], format='%Y%m', errors='coerce')
                    df['year'], df['month'] = df['date'].dt.year, df['date'].dt.month
                    df['salário'] = df['salário'].astype(str).str.replace(',', '.', regex=False)
                    salary = pd.to_numeric(df['salário'], errors='coerce')
                    df['salário'] = salary.apply(lambda value: f"{value:.2f}" if pd.notna(value) else '')
                    df['Sector_EN'] = df['subclasse'].map(groupings['sector'])
                    df['State'] = df['uf'].map(groupings['uf'])
                    df['City_Name'] = df['município'].map(groupings['city'])
                    output_cols = ['date', 'year', 'month', 'uf', 'State', 'município', 'City_Name',
                                   'subclasse', 'Sector_EN', 'saldomovimentação', 'salário']
                    df = self._clean_text_data_preserve_encoding(df.dropna(subset=['Sector_EN'])[output_cols])
                    cache_path.parent.mkdir(parents=True, exist_ok=True)
                    pending = cache_path.with_name(f'.{cache_path.name}.{uuid.uuid4().hex}.tmp')
                    df.to_parquet(pending, index=False)
                    os.replace(pending, cache_path)
                grouped = {sector: part.copy() for sector, part in df.groupby('Sector_EN', sort=False)}
                return grouped, len(df)
            except Exception as e:
                logger.error(f"Error processing {file_path}: {str(e)}")
                raise
        
        # Use ThreadPoolExecutor for parallel file processing
        max_workers = min(8, len(txt_files))  # Use up to 8 threads
        logger.info(f"Processing {len(txt_files)} files using {max_workers} threads")
        
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
            # map preserves sorted input order even when worker completion varies.
            for file_path, result in zip(txt_files, executor.map(process_single_file, txt_files)):
                file_sector_data, file_record_count = result
                total_processed += file_record_count
                for sector, sector_df in file_sector_data.items():
                    sector_data.setdefault(sector, []).append(sector_df)
        
        logger.info(f"Total processed records: {total_processed}")
        logger.info(f"Found {len(sector_data)} sectors")
        return sector_data

    def _load_sector_groupings_only(self) -> dict:
        """Load only sector groupings for speed"""
        try:
            grouping_file = Path('groupings/CAGED.xlsx')
            if not grouping_file.exists():
                logger.warning(f"Grouping file not found: {grouping_file}")
                return {}
            
            df = pd.read_excel(grouping_file, sheet_name='SECTOR')
            df.columns = ['subclasse', 'Sector_PT', 'Sector_EN', 'Group']
            df = df[['subclasse', 'Sector_EN']]
            df = df[~df['Sector_EN'].isin(EXCLUDED_SECTORS)]
            logger.info(f"Loaded sector groupings: {len(df)} records")
            return df.set_index('subclasse')['Sector_EN'].to_dict()
            
        except Exception as e:
            logger.error(f"Error loading sector groupings: {str(e)}")
            return {}

    def _load_all_groupings_for_processing(self) -> dict:
        """Load all groupings needed for processing including city, state, and sector"""
        try:
            grouping_file = Path('groupings/CAGED.xlsx')
            if not grouping_file.exists():
                logger.warning(f"Grouping file not found: {grouping_file}")
                return {}
            
            groupings = {}
            
            # Load UF (State) groupings
            try:
                df_uf = pd.read_excel(grouping_file, sheet_name='UF', header=None)
                df_uf.columns = ['uf', 'State']
                groupings['uf'] = df_uf.set_index('uf')['State'].to_dict()
                logger.info(f"Loaded UF groupings: {len(df_uf)} records")
            except Exception as e:
                logger.warning(f"Could not load UF sheet: {str(e)}")
                groupings['uf'] = {}
            
            # Load CITY groupings
            try:
                df_city = pd.read_excel(grouping_file, sheet_name='CITY')
                df_city['Descrição'] = df_city['Descrição'].str.split('-', n=1, expand=True)[1]
                df_city.columns = ['município', 'City_Name']
                groupings['city'] = df_city.set_index('município')['City_Name'].to_dict()
                logger.info(f"Loaded CITY groupings: {len(df_city)} records")
            except Exception as e:
                logger.warning(f"Could not load CITY sheet: {str(e)}")
                groupings['city'] = {}
            
            # Load SECTOR groupings
            try:
                df_sector = pd.read_excel(grouping_file, sheet_name='SECTOR')
                df_sector.columns = ['subclasse', 'Sector_PT', 'Sector_EN', 'Group']
                df_sector = df_sector[['subclasse', 'Sector_EN']]
                df_sector = df_sector[~df_sector['Sector_EN'].isin(EXCLUDED_SECTORS)]
                groupings['sector'] = df_sector.set_index('subclasse')['Sector_EN'].to_dict()
                logger.info(f"Loaded SECTOR groupings: {len(df_sector)} records")
            except Exception as e:
                logger.warning(f"Could not load SECTOR sheet: {str(e)}")
                groupings['sector'] = {}
            
            return groupings
            
        except Exception as e:
            logger.error(f"Error loading groupings: {str(e)}")
            return {}

    def _read_csv_fast(self, file_path: Path) -> pd.DataFrame:
        """Fast CSV reading with essential columns including salary - using UTF-8 to preserve Brazilian characters"""
        try:
            # Read essential columns including salary - using proper UTF-8 column names
            essential_cols = ['subclasse', 'saldomovimentação', 'competênciamov', 'uf', 'município', 'salário']
            
            # Try different encodings to handle Brazilian Portuguese characters
            # Start with UTF-8 to properly preserve accents and special characters
            encodings = ['utf-8', 'latin1', 'iso-8859-1', 'cp1252']
            
            for encoding in encodings:
                try:
                    df = pd.read_csv(file_path, sep=';', encoding=encoding, usecols=essential_cols)
                    logger.debug(f"Successfully read {file_path.name} with {encoding} encoding")
                    return df
                except Exception as e:
                    logger.debug(f"Failed to read {file_path.name} with {encoding}: {str(e)}")
                    continue
            
            # If all encodings fail, try without column selection
            for encoding in encodings:
                try:
                    df = pd.read_csv(file_path, sep=';', encoding=encoding)
                    if all(col in df.columns for col in essential_cols):
                        return df[essential_cols]
                    else:
                        return df
                except Exception as e:
                    continue
                    
            logger.error(f"Failed to read {file_path} with any encoding")
            return None
            
        except Exception as e:
            logger.error(f"Failed to read {file_path}: {str(e)}")
            return None

    def _clean_text_data_preserve_encoding(self, df: pd.DataFrame) -> pd.DataFrame:
        """Clean text data while preserving Brazilian Portuguese characters (accents and special chars)"""
        try:
            # Clean city names and state names but preserve accents
            if 'City_Name' in df.columns:
                df['City_Name'] = df['City_Name'].astype(str)
                # Only replace empty strings and nan, preserve accents and special characters
                df['City_Name'] = df['City_Name'].replace('', None)
                df['City_Name'] = df['City_Name'].replace('nan', None)
            
            if 'State' in df.columns:
                df['State'] = df['State'].astype(str)
                # Only replace empty strings and nan, preserve accents and special characters
                df['State'] = df['State'].replace('', None)
                df['State'] = df['State'].replace('nan', None)
            
            if 'Sector_EN' in df.columns:
                df['Sector_EN'] = df['Sector_EN'].astype(str)
                # Only replace empty strings and nan, preserve accents and special characters
                df['Sector_EN'] = df['Sector_EN'].replace('', None)
                df['Sector_EN'] = df['Sector_EN'].replace('nan', None)
            
            return df
        except Exception as e:
            logger.warning(f"Error cleaning text data: {str(e)}")
            return df

    def _write_csv_if_changed(self, df: pd.DataFrame, filename: str) -> bool:
        """Atomically replace a CSV only when its exact deterministic bytes changed."""
        target = self.datasets_dir / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=f'.{target.name}.', suffix='.tmp', dir=target.parent)
        os.close(fd)
        pending = Path(name)
        try:
            df.to_csv(pending, index=False, encoding='utf-8')
            pending_hash = self._sha256(pending)
            if target.exists() and self._sha256(target) == pending_hash:
                logger.info("Unchanged CAGED output: %s", filename)
                return False
            atomic_write(target, lambda atomic_path: shutil.copyfile(pending, atomic_path))
            return True
        except Exception:
            logger.exception("Could not atomically write %s", target)
            raise
        finally:
            pending.unlink(missing_ok=True)

    def _cleanup_old_cache_versions(self) -> None:
        """Keep two derived-cache versions; raw inputs are never cleaned here."""
        versions = sorted((path for path in self.cache_dir.iterdir() if path.is_dir()),
                          key=lambda path: path.stat().st_mtime, reverse=True)
        for old_version in versions[2:]:
            shutil.rmtree(old_version, ignore_errors=True)

    def _raw_receipt(self, files: list[Path]) -> dict:
        return {path.name: {'size': path.stat().st_size, 'mtime_ns': path.stat().st_mtime_ns,
                            'ctime_ns': path.stat().st_ctime_ns, 'inode': path.stat().st_ino,
                            'sha256': self._sha256(path)} for path in files}

    def _receipt_matches(self, files: list[Path]) -> bool:
        receipt = self._read_json(self.cache_dir / 'output_receipt.json')
        if receipt.get('transform') != self.transform_fingerprint or receipt.get('grouping') != self.grouping_fingerprint:
            return False
        recorded = receipt.get('raw', {})
        current = {path.name: {'size': path.stat().st_size, 'mtime_ns': path.stat().st_mtime_ns,
                               'ctime_ns': path.stat().st_ctime_ns, 'inode': path.stat().st_ino} for path in files}
        if set(recorded) != set(current):
            return False
        for name, value in current.items():
            metadata_changed = any(recorded[name].get(key) != value[key]
                                   for key in ('size', 'mtime_ns', 'ctime_ns', 'inode'))
            if metadata_changed and self._sha256(next(path for path in files if path.name == name)) != recorded[name].get('sha256'):
                return False
        outputs = receipt.get('outputs', {})
        actual = {path.name for path in self.datasets_dir.glob('BR_CAGED_*.csv')}
        if actual != set(outputs):
            return False
        return all((self.datasets_dir / name).exists() and self._sha256(self.datasets_dir / name) == digest
                   for name, digest in outputs.items())

    def _write_receipt(self, files: list[Path], expected_outputs: set[str]) -> None:
        outputs = {name: self._sha256(self.datasets_dir / name) for name in expected_outputs}
        self._atomic_json(self.cache_dir / 'output_receipt.json', {
            'transform': self.transform_fingerprint, 'grouping': self.grouping_fingerprint,
            'raw': self._raw_receipt(files), 'outputs': outputs,
        })

    def _expected_output_names(self, sector_data: dict) -> set[str]:
        return {f"BR_CAGED_{str(sector).upper().replace(' ', '_').replace('/', '_').replace('-', '_')}.csv"
                for sector in sector_data}

    def _validate_output_inventory(self, expected_outputs: set[str]) -> None:
        existing = {path.name for path in self.datasets_dir.glob('BR_CAGED_*.csv')}
        excluded = {f"BR_CAGED_{name.upper().replace(' ', '_').replace('/', '_').replace('-', '_')}.csv"
                    for name in EXCLUDED_SECTORS}
        missing = existing - excluded - expected_outputs
        if missing:
            raise RuntimeError(f"CAGED sector mapping no longer yields managed outputs {sorted(missing)}; refusing partial publish")

    def _save_final_by_sector(self, sector_data: dict) -> None:
        """Save final aggregated data by sector - FAST THREADED VERSION"""
        try:
            if not sector_data:
                logger.warning("No sector data to save")
                return
            
            logger.info(f"Saving data for {len(sector_data)} sectors")
            
            def save_single_sector(sector_info):
                """Save a single sector's data"""
                sector, df_list = sector_info
                try:
                    if not df_list:
                        return

                    # Combine all dataframes for this sector
                    sector_df = pd.concat(df_list, ignore_index=True)

                    # Final cleaning of the combined data
                    sector_df = self._clean_text_data_preserve_encoding(sector_df)

                    # Clean sector name for filename / sector key (matches historical CSV naming).
                    clean_sector_name = str(sector).upper().replace(" ", "_").replace("/", "_").replace("-", "_")
                    filename = f'BR_CAGED_{clean_sector_name}.csv'

                    changed = self._write_csv_if_changed(sector_df, filename)
                    if changed:
                        logger.info(f"Saved {len(sector_df)} records to {filename}")
                    else:
                        return 0

                    # Offline compatibility: push row-level events to caged_events.
                    # Idempotent per (sector, date).
                    try:
                        db_df = sector_df.rename(columns={
                            'uf':                'uf_code',
                            'State':             'state',
                            'município':         'municipio_code',
                            'City_Name':         'city',
                            'saldomovimentação': 'net_hiring',
                            'salário':           'salary',
                            'Sector_EN':         'sector_en',
                        }).copy()
                        # Coerce salary to numeric; it was stored as a formatted string.
                        if 'salary' in db_df.columns:
                            db_df['salary'] = pd.to_numeric(db_df['salary'], errors='coerce')
                        # caged_events.date is date-only; CSV kept the datetime.
                        if 'date' in db_df.columns:
                            db_df['date'] = pd.to_datetime(db_df['date']).dt.date
                        res = insert_caged_events(db_df, sector=clean_sector_name)
                        logger.info(
                            f"[offline] {clean_sector_name}: wrote {res.rows_written} events "
                            f"across {res.dates_touched} months (deleted {res.rows_deleted} prior rows)"
                        )
                    except Exception as sb_exc:  # noqa: BLE001
                        logger.error(f"[offline] {clean_sector_name}: compatibility conversion failed: {sb_exc}")

                    return len(sector_df)

                except Exception as e:
                    logger.error(f"Error saving sector {sector}: {str(e)}")
                    raise
            
            # Use ThreadPoolExecutor for parallel saving
            max_workers = min(4, len(sector_data))  # Use up to 4 threads for saving
            total_saved = 0
            
            with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
                # Submit all sectors for saving
                futures = [executor.submit(save_single_sector, item) for item in sector_data.items()]
                
                # Collect results
                for future in concurrent.futures.as_completed(futures):
                    saved_count = future.result()
                    if saved_count:
                        total_saved += saved_count
            
            logger.info(f"All sector files saved successfully - {total_saved} total records")
            # Derived cache cleanup happens only after all requested outputs were
            # successfully written, never on a failed/partial extraction.
            self._cleanup_old_cache_versions()
                
        except Exception as e:
            logger.error(f"Error saving by sector: {str(e)}")
            raise

    def extract(self) -> None:
        with raw_store_lock(self.temp_dir):
            return self._extract_locked()

    def _extract_locked(self) -> None:
        """Main extraction method - FAST THREADED VERSION"""
        try:
            logger.info("Starting FAST THREADED CAGED employment data extraction")
            
            # Step 1: Skip download if files exist
            self._download_and_save_temp()
            
            # Step 2: List downloaded files
            downloaded_files = self._list_downloaded_files()
            
            if not downloaded_files:
                logger.warning("No files found")
                return

            if self._receipt_matches(downloaded_files):
                logger.info("CAGED raw/grouping/output receipt unchanged; skipping aggregate rebuild")
                return
            
            # Step 3: Fast parallel processing and aggregation by sector
            logger.info("Fast parallel processing and aggregating by sector...")
            sector_data = self._process_raw_files()
            
            if not sector_data:
                raise RuntimeError("No CAGED sectors were produced from retained historical raw files")

            expected_outputs = self._expected_output_names(sector_data)
            self._validate_output_inventory(expected_outputs)
            
            # Step 4: Fast parallel saving by sector
            logger.info("Fast parallel saving by sector...")
            self._save_final_by_sector(sector_data)
            self._write_receipt(downloaded_files, expected_outputs)
            
            logger.info(f"FAST THREADED CAGED extraction completed successfully")
            logger.info(f"Processed {len(downloaded_files)} files in parallel")
            logger.info(f"Data saved for {len(sector_data)} sectors")
            
        except Exception as e:
            logger.error(f"Error in extraction: {str(e)}")
            raise

def run():
    """Run the CAGED extractor"""
    with track_run("br_caged_employment") as _stats:
        extractor = CAGEDExtractor()
        extractor.extract()

        # Populate caged_sectors catalog from the sector groupings so the
        # dashboard can enumerate available sectors without scanning caged_events.
        try:
            sector_map = extractor._load_sector_groupings_only()
            uniq_sectors = sorted({str(v) for v in sector_map.values() if pd.notna(v)})
            rows = [
                {
                    "sector": s.upper().replace(" ", "_").replace("/", "_").replace("-", "_"),
                    "sector_en": s,
                }
                for s in uniq_sectors
            ]
            n = record_caged_sectors(rows)
            logger.info(f"[offline] recorded {n} rows into caged_sectors")
        except Exception as exc:  # noqa: BLE001
            logger.error(f"[offline] caged_sectors record failed: {exc}")

        logger.info("CAGED extraction completed successfully")

if __name__ == "__main__":
    run()

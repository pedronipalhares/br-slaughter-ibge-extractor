"""One historical CAGED raw store, one writer, and cooperating readers."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import tempfile

MARKER = '.caged-raw-store.json'
LOCK = '.caged-raw.lock'
STORE_FORMAT = {'schema_version': 1, 'writer': 'data-extratos'}


def raw_directory():
    # __file__.resolve() also works when the legacy project imports this module
    # through its compatibility symlink. Both defaults therefore have one owner.
    default = Path(__file__).resolve().parents[1] / 'temp' / 'caged'
    return Path(os.environ.get('CAGED_RAW_DIR') or default).expanduser().resolve()


def validate_raw_store(root):
    marker = Path(root) / MARKER
    try:
        actual = json.loads(marker.read_text())
    except (OSError, ValueError) as exc:
        raise RuntimeError(f'CAGED shared store is missing or invalid: {marker}') from exc
    if actual != STORE_FORMAT:
        raise RuntimeError(f'Unsupported CAGED raw store owner or format: {marker}')


def _initialize_marker(root):
    marker = root / MARKER
    if marker.exists():
        validate_raw_store(root)
        return
    descriptor, name = tempfile.mkstemp(prefix='.caged-marker-', dir=root)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, 'w') as stream:
            json.dump(STORE_FORMAT, stream, sort_keys=True)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, marker)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def raw_store_lock(root, *, reader=False, initialize=False):
    root = Path(root).resolve()
    if reader and initialize:
        raise ValueError('A CAGED reader cannot initialize the raw store')
    if initialize:
        root.mkdir(parents=True, exist_ok=True)
    # Readers open an existing lock without creating or changing any raw files.
    with (root / LOCK).open('r' if reader else 'a+') as handle:
        operation = fcntl.LOCK_SH if reader else fcntl.LOCK_EX
        try:
            fcntl.flock(handle, operation | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError('CAGED raw store is busy; retry after the current run') from exc
        try:
            if initialize:
                _initialize_marker(root)
            else:
                validate_raw_store(root)
            yield root
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def initialize_raw_store(root):
    with raw_store_lock(root, initialize=True):
        pass

# US · Produce movement

Track produce crossings and shipments by origin. Compare the same commodity and reporting window to avoid counting the same fruit twice.

**Fresh produce** · Python 3.11 · [Portfolio index](https://github.com/pedronipalhares/br-slaughter-ibge-extractor/tree/portfolio)

> **Download verified** · The live run produced 6 local file(s) and passed the runner’s output checks. This confirms retrieval at test time. It does not establish that every historical period is complete.

## Data and method

**Source** — `marsapi.ams.usda.gov`

1. [us_produce_movement](extractors/us_produce_movement.py) → `US_AVOCADO_CROSSINGS_DAILY.csv`, `US_AVOCADO_CROSSINGS_DAILY_STATUS.csv`, `US_AVOCADO_MOVEMENT_ADJUSTMENTS.csv` and additional files.

**Implementation guide** — [`parse_weekly()`](extractors/us_produce_movement.py#L43) · [`parse_daily()`](extractors/us_produce_movement.py#L71) · [`run()`](extractors/us_produce_movement.py#L94)

## Installation

Use an isolated environment. The commands below use macOS or Linux.

```sh
git clone --branch portfolio --depth 1 --filter=blob:none --sparse https://github.com/pedronipalhares/br-slaughter-ibge-extractor.git us-produce-movement-extractor
cd us-produce-movement-extractor
git sparse-checkout set pipelines/us-produce-movement-extractor
cd pipelines/us-produce-movement-extractor
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

## Access and configuration

Use your own authorized account or API key. You can export environment variables directly or create a local file with blank fields.

```sh
cp -n .env.example .env
chmod 600 .env
```

Open `.env` in a text editor. Existing environment variables take precedence. Never share the file, request headers or unredacted tracebacks.

- `AMS_API_KEY` — USDA Agricultural Marketing Service report access.

## Run and verify

```sh
python -m unittest -v
python run.py --check
python run.py
```

The tests load the source modules with outbound connections disabled and check local file writes, empty results, path containment and log redaction. The second command prints the [execution plan](source.json) without downloading data. The final command runs the pipeline.

## Outputs

Look under `datasets/`. The runner checks for populated files and reports how many were written during this run. A prior file can remain available when the source has no update. Check observation dates before using it.

| File or pattern | Fields and units |
| --- | --- |
| `US_AVOCADO_CROSSINGS_DAILY.csv` | `DATE`, `COMMODITY`, `REPORT_ID`, `DISTRICT`, `ORIGIN`, `PACKAGE`, `IMPORT_EXPORT_FLAG`, `TRANSPORT_MODE`, `VARIETY`, `ORGANIC`, `ENVIRONMENT`, `PROPERTIES`, `REPORT_DATE`, `ADJUSTMENT_FLAG` and 7 more |
| `US_AVOCADO_CROSSINGS_DAILY_STATUS.csv` | `DATASET`, `STATUS`, `ROWS`, `FIRST_DATE`, `LAST_DATE`, `CHECKED_AT`, `SOURCE`, `NOTE` |
| `US_AVOCADO_MOVEMENT_ADJUSTMENTS.csv` | `DATE`, `COMMODITY`, `REPORT_ID`, `DISTRICT`, `ORIGIN`, `PACKAGE`, `IMPORT_EXPORT_FLAG`, `TRANSPORT_MODE`, `VARIETY`, `ORGANIC`, `ENVIRONMENT`, `PROPERTIES`, `REPORT_DATE`, `ADJUSTMENT_FLAG` and 7 more |
| `US_AVOCADO_MOVEMENT_ADJUSTMENTS_STATUS.csv` | `DATASET`, `STATUS`, `ROWS`, `FIRST_DATE`, `LAST_DATE`, `CHECKED_AT`, `SOURCE`, `NOTE` |
| `US_PRODUCE_MOVEMENT_WEEKLY.csv` | `DATE`, `COMMODITY`, `DISTRICT`, `SHIPMENT_TYPE`, `SHIPMENTS_SOURCE_UNITS`, `POUNDS_PER_SOURCE_UNIT`, `VOLUME_LB`, `REPORT_DATE`, `PUBLISHED_DATE`, `MOVEMENT_TONE`, `SOURCE`, `SOURCE_UNIT_EXCEPTION_NOTES`, `REFERENCE_DATE_METHOD`, `RETRIEVED_AT` |
| `US_PRODUCE_MOVEMENT_WEEKLY_STATUS.csv` | `DATASET`, `STATUS`, `ROWS`, `FIRST_DATE`, `LAST_DATE`, `CHECKED_AT`, `SOURCE`, `NOTE` |

## Inspect a result

Run this from the repository root after a successful refresh.

```python
from pathlib import Path

import pandas as pd

files = sorted(Path("datasets").glob("US_AVOCADO_CROSSINGS_DAILY.csv"))
if not files:
    raise FileNotFoundError("Check the download summary and available products.")
frame = pd.read_csv(files[0], low_memory=False)
print(files[0].name, frame.shape)
print(frame.columns.tolist())
print(frame.tail(5).to_string(index=False))
```

## Troubleshooting and reproducibility

- **Access error** — Check the provider’s availability and your access rights. For HTTP 429, wait before retrying. Keep certificate verification enabled.
- **Empty or changed output** — Compare the source release with the expected fields above. Review the parser before filling gaps or treating missing values as zero.
- **Revision history** — Archive dated copies outside Git and record the retrieval date and source release. Re-running the same query can revise prior periods.

The repository tracks code and declared reference files. Credentials, local inputs, downloaded data, logs and virtual environments stay out of Git. Review the original provider’s terms before sharing derived data.

# US · Produce trade

Reconcile monthly produce imports with the customs release calendar. A missing month may still be awaiting publication.

**Fresh produce** · Python 3.11 · [Portfolio index](https://github.com/pedronipalhares/br-slaughter-ibge-extractor/tree/portfolio)

> **Download verified** · The live run produced 4 local file(s) and passed the runner’s output checks. This confirms retrieval at test time. It does not establish that every historical period is complete.

## Data and method

**Source** — `api.census.gov`, `www.census.gov`

The runner executes the following stages in order. Each stage reads the files created by its prerequisites.

1. [us_trade_release_calendar](extractors/us_trade_release_calendar.py) → `US_TRADE_RELEASE_CALENDAR.csv`, `US_TRADE_RELEASE_CALENDAR_STATUS.csv`.
2. [us_produce_trade](extractors/us_produce_trade.py) → `US_PRODUCE_TRADE_MONTHLY.csv`, `US_PRODUCE_TRADE_MONTHLY_STATUS.csv`.

**Implementation guide** — [`parse_imports()`](extractors/us_produce_trade.py#L23) · [`fetch_imports()`](extractors/us_produce_trade.py#L65) · [`run()`](extractors/us_produce_trade.py#L86)

## Installation

Use an isolated environment. The commands below use macOS or Linux.

```sh
git clone --branch portfolio --depth 1 --filter=blob:none --sparse https://github.com/pedronipalhares/br-slaughter-ibge-extractor.git us-produce-trade-extractor
cd us-produce-trade-extractor
git sparse-checkout set pipelines/us-produce-trade-extractor
cd pipelines/us-produce-trade-extractor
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

- `US_CENSUS_API_KEY` — US Census data API access.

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
| `US_PRODUCE_TRADE_MONTHLY.csv` | `DATE`, `PRODUCT_GROUP`, `HS10`, `DESCRIPTION`, `COUNTRY_CODE`, `COUNTRY`, `COMM_LVL`, `QUANTITY_UNIT`, `VALUE_USD`, `CONSUMPTION_VALUE_USD`, `CIF_VALUE_USD`, `QUANTITY_KG`, `UNIT_VALUE_USD_KG`, `RETRIEVED_AT` and 1 more |
| `US_PRODUCE_TRADE_MONTHLY_STATUS.csv` | `DATASET`, `STATUS`, `ROWS`, `FIRST_DATE`, `LAST_DATE`, `CHECKED_AT`, `SOURCE`, `NOTE` |

## Inspect a result

Run this from the repository root after a successful refresh.

```python
from pathlib import Path

import pandas as pd

files = sorted(Path("datasets").glob("US_PRODUCE_TRADE_MONTHLY.csv"))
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

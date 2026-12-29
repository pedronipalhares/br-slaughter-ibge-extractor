# US · Census beef imports

Compare imported beef volumes and customs values by origin. Different cuts and product forms can shift average unit values.

**Livestock and meat** · Python 3.11 · [Portfolio index](https://github.com/pedronipalhares/br-slaughter-ibge-extractor/tree/portfolio)

> **Download verified** · The live run produced 2 local file(s) and passed the runner’s output checks. This confirms retrieval at test time. It does not establish that every historical period is complete.

## Data and method

**Source** — `api.census.gov`

1. [us_census_beef_imports](extractors/us_census_beef_imports.py) → `US_CENSUS_BEEF_IMPORTS.csv`, `US_CENSUS_CHICKEN_IMPORTS.csv`.

**Implementation guide** — [`fetch_imports_hs10()`](extractors/us_census_beef_imports.py#L222) · [`process_and_save_data()`](extractors/us_census_beef_imports.py#L257) · [`build_windows()`](extractors/us_census_beef_imports.py#L325) · [`extract_data()`](extractors/us_census_beef_imports.py#L348) · [`run()`](extractors/us_census_beef_imports.py#L431)

## Installation

Use an isolated environment. The commands below use macOS or Linux.

```sh
git clone --branch portfolio --depth 1 --filter=blob:none --sparse https://github.com/pedronipalhares/br-slaughter-ibge-extractor.git us-census-beef-imports-extractor
cd us-census-beef-imports-extractor
git sparse-checkout set pipelines/us-census-beef-imports-extractor
cd pipelines/us-census-beef-imports-extractor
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
| `US_CENSUS_BEEF_IMPORTS.csv` | `hs_code`, `product_description`, `value_usd`, `value_ytd_usd`, `quantity_kg`, `country_code`, `country_name`, `time`, `year`, `month`, `date` |
| `US_CENSUS_CHICKEN_IMPORTS.csv` | `hs_code`, `product_description`, `value_usd`, `value_ytd_usd`, `quantity_kg`, `country_code`, `country_name`, `time`, `year`, `month`, `date` |

## Inspect a result

Run this from the repository root after a successful refresh.

```python
from pathlib import Path

import pandas as pd

files = sorted(Path("datasets").glob("US_CENSUS_BEEF_IMPORTS.csv"))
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

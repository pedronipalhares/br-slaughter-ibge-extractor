# US · Chicken slaughter

Build slaughter history from USDA poultry reports. Check the report date and aggregation window before combining observations.

**Poultry and eggs** · Python 3.11 · [Portfolio index](https://github.com/pedronipalhares/br-slaughter-ibge-extractor/tree/portfolio)

> **Download verified** · The live run produced 2 local file(s) and passed the runner’s output checks. This confirms retrieval at test time. It does not establish that every historical period is complete.

## Data and method

**Source** — `mymarketnews.ams.usda.gov`, `www.ams.usda.gov`

1. [us_chicken_slaughter_extractor](extractors/us_chicken_slaughter_extractor.py) → `US_CHICKEN_SLAUGHTER_NW_PY002_AGGREGATED.csv`, `US_CHICKEN_SLAUGHTER_NW_PY002_DETAILED.csv`.

**Implementation guide** — [`_fetch_month_listing()`](extractors/us_chicken_slaughter_extractor.py#L331) · [`_fetch_mirror_report()`](extractors/us_chicken_slaughter_extractor.py#L359) · [`fetch_mirror_records()`](extractors/us_chicken_slaughter_extractor.py#L394) · [`fetch_one_report()`](extractors/us_chicken_slaughter_extractor.py#L540) · [`parse_slaughter_per_head()`](extractors/us_chicken_slaughter_extractor.py#L584) · [`load_existing_detailed_records()`](extractors/us_chicken_slaughter_extractor.py#L1136) · [`save_data_to_csv()`](extractors/us_chicken_slaughter_extractor.py#L1188)

## Installation

Use an isolated environment. The commands below use macOS or Linux.

```sh
git clone --branch portfolio --depth 1 --filter=blob:none --sparse https://github.com/pedronipalhares/br-slaughter-ibge-extractor.git us-chicken-slaughter-extractor
cd us-chicken-slaughter-extractor
git sparse-checkout set pipelines/us-chicken-slaughter-extractor
cd pipelines/us-chicken-slaughter-extractor
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

## Access and configuration

The code does not require an API key. Access remains subject to the source provider’s terms and availability.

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
| `US_CHICKEN_SLAUGHTER_NW_PY002_AGGREGATED.csv` | `report_date`, `bird_size`, `total_heads`, `avg_weight`, `groups` |
| `US_CHICKEN_SLAUGHTER_NW_PY002_DETAILED.csv` | `report_date`, `weight_group`, `heads`, `avg_weight`, `weight_range`, `bird_size` |

## Inspect a result

Run this from the repository root after a successful refresh.

```python
from pathlib import Path

import pandas as pd

files = sorted(Path("datasets").glob("US_CHICKEN_SLAUGHTER_NW_PY002_AGGREGATED.csv"))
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

# US · Mississippi river levels

Compare US river gauges with prior low-water periods to assess potential barge constraints. Thresholds are site-specific.

**Climate and water** · Python 3.11 · [Portfolio index](https://github.com/pedronipalhares/br-slaughter-ibge-extractor/tree/portfolio)

> **Download verified** · The live run produced 3 local file(s) and passed the runner’s output checks. This confirms retrieval at test time. It does not establish that every historical period is complete.

## Data and method

**Source** — `api.waterdata.usgs.gov`

1. [us_mississippi_river_levels](extractors/us_mississippi_river_levels.py) → `US_RIVER_MISSISSIPPI_LEVELS_DAILY.csv`, `US_RIVER_MISSISSIPPI_LEVELS_LATEST.csv`, `US_RIVER_MISSISSIPPI_LEVELS_RAW.csv`.

**Implementation guide** — [`load_site_config()`](extractors/us_mississippi_river_levels.py#L42) · [`_parse_optional_float()`](extractors/us_mississippi_river_levels.py#L64) · [`fetch_usgs_iv()`](extractors/us_mississippi_river_levels.py#L76) · [`parse_iv_series()`](extractors/us_mississippi_river_levels.py#L126) · [`build_rollups()`](extractors/us_mississippi_river_levels.py#L192) · [`extract()`](extractors/us_mississippi_river_levels.py#L226) · [`run()`](extractors/us_mississippi_river_levels.py#L239)

Included reference files are [mississippi_sites.csv](config/mississippi_sites.csv). Review these mappings and assumptions when updating the methodology.

## Installation

Use an isolated environment. The commands below use macOS or Linux.

```sh
git clone --branch portfolio --depth 1 --filter=blob:none --sparse https://github.com/pedronipalhares/br-slaughter-ibge-extractor.git us-mississippi-river-levels-extractor
cd us-mississippi-river-levels-extractor
git sparse-checkout set pipelines/us-mississippi-river-levels-extractor
cd pipelines/us-mississippi-river-levels-extractor
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

## Access and configuration

The code does not require an API key. Access remains subject to the source provider’s terms and availability.

The [USGS continuous measurements API](https://api.waterdata.usgs.gov/ogcapi/v1/collections/continuous) reports gauge height in feet (00065) and discharge in cubic feet per second (00060). Some stations only report discharge. Dates are grouped in UTC. The default range is 365 days. Use `USGS_PERIOD=P30D` for a shorter run. Thresholds are optional and site-specific. Blank limits do not establish safe navigation.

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
| `US_RIVER_MISSISSIPPI_LEVELS_DAILY.csv` | `site_id`, `location`, `state`, `date`, `gage_height_ft_max`, `gage_height_ft_min`, `gage_height_ft_mean`, `discharge_cfs_mean`, `below_low_nav_any`, `below_critical_nav_any` |
| `US_RIVER_MISSISSIPPI_LEVELS_LATEST.csv` | `site_id`, `timestamp`, `gage_height_ft`, `discharge_cfs`, `location`, `state`, `threshold_low_nav_ft`, `threshold_critical_nav_ft`, `below_low_nav`, `below_critical_nav`, `date` |
| `US_RIVER_MISSISSIPPI_LEVELS_RAW.csv` | `site_id`, `timestamp`, `gage_height_ft`, `discharge_cfs`, `location`, `state`, `threshold_low_nav_ft`, `threshold_critical_nav_ft`, `below_low_nav`, `below_critical_nav` |

## Inspect a result

Run this from the repository root after a successful refresh.

```python
from pathlib import Path

import pandas as pd

files = sorted(Path("datasets").glob("US_RIVER_MISSISSIPPI_LEVELS_DAILY.csv"))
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

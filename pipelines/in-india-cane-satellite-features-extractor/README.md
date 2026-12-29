# India · Cane satellite features

Compare satellite-derived features across cane regions. Review quality flags and observation coverage before interpreting a seasonal anomaly.

**Climate and water** · Python 3.11 · [Portfolio index](https://github.com/pedronipalhares/br-slaughter-ibge-extractor/tree/portfolio)

> **Download verified** · The live run produced 5 local file(s) and passed the runner’s output checks. This confirms retrieval at test time. It does not establish that every historical period is complete.

## Data and method

**Source** — `bhuvan-app1.nrsc.gov.in`, `bhuvan-ras2.nrsc.gov.in`, `bhuvan.nrsc.gov.in`, `esa-worldcover.s3.eu-central-1.amazonaws.com`, `github.com`, `hls.gsfc.nasa.gov`, `indiawris.gov.in`, `nsidc.org`, `onlinemaps.surveyofindia.gov.in`

1. [in_india_cane_satellite_features](extractors/in_india_cane_satellite_features.py) → `IN_INDIA_CANE_SATELLITE_ADMISSION_QA.csv`, `IN_INDIA_CANE_SATELLITE_ANNUAL_FEATURES.csv`, `IN_INDIA_CANE_SATELLITE_PIXEL_FEATURES.csv` and additional files.

**Implementation guide** — [`download_cached()`](extractors/in_india_cane_satellite_features.py#L131) · [`load_district_boundary()`](extractors/in_india_cane_satellite_features.py#L163) · [`build_district_search_query()`](extractors/in_india_cane_satellite_features.py#L345) · [`_read_warped()`](extractors/in_india_cane_satellite_features.py#L513) · [`_read_same_crs_grid()`](extractors/in_india_cane_satellite_features.py#L543) · [`run_research_pilot()`](extractors/in_india_cane_satellite_features.py#L1049) · [`_parse_years()`](extractors/in_india_cane_satellite_features.py#L1164)

## Installation

Use an isolated environment. The commands below use macOS or Linux.

```sh
git clone --branch portfolio --depth 1 --filter=blob:none --sparse https://github.com/pedronipalhares/br-slaughter-ibge-extractor.git in-india-cane-satellite-features-extractor
cd in-india-cane-satellite-features-extractor
git sparse-checkout set pipelines/in-india-cane-satellite-features-extractor
cd pipelines/in-india-cane-satellite-features-extractor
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
| `IN_INDIA_CANE_SATELLITE_ADMISSION_QA.csv` | `district`, `pilot_year_count`, `processed_scene_count`, `research_feature_admitted_count`, `anomaly_admitted_count`, `median_tile_district_cropland_coverage_fraction`, `median_pixel_clear_fraction`, `latest_observation_date`, `latest_anomaly_admission_status`, `feature_scope`, `forecast_admission_status`, `blocker`, `boundary_version`, `mask_version` and 3 more |
| `IN_INDIA_CANE_SATELLITE_ANNUAL_FEATURES.csv` | `district`, `monsoon_year`, `target_crop_start_year`, `target_crop_year`, `forecast_origin_date`, `feature_available_date`, `satellite_cropland_ndvi_anomaly`, `satellite_cropland_ndvi_anomaly_unadmitted`, `satellite_cropland_ndvi_median`, `history_season_count`, `tile_district_cropland_coverage_fraction`, `pixel_clear_fraction`, `anomaly_admission_status`, `forecast_admission_status` and 3 more |
| `IN_INDIA_CANE_SATELLITE_PIXEL_FEATURES.csv` | `analysis_resolution_m`, `boundary_cache_hit`, `boundary_license`, `boundary_sha256`, `boundary_source_url`, `boundary_version`, `catalog_item_id`, `catalog_provider`, `catalog_search_url`, `clear_cropland_pixel_count`, `clear_valid_crop_coverage_fraction`, `crop_identity`, `district`, `district_cropland_pixel_count` and 43 more |
| `IN_INDIA_CANE_SATELLITE_SEASONAL_ANOMALIES.csv` | `analysis_resolution_m`, `boundary_cache_hit`, `boundary_license`, `boundary_sha256`, `boundary_source_url`, `boundary_version`, `catalog_item_id`, `catalog_provider`, `catalog_search_url`, `clear_cropland_pixel_count`, `clear_valid_crop_coverage_fraction`, `crop_identity`, `district`, `district_cropland_pixel_count` and 61 more |
| `IN_INDIA_CANE_SATELLITE_SOURCE_MANIFEST.csv` | `source_role`, `source_name`, `version`, `source_url`, `license`, `producer`, `content_sha256`, `semantic_scope`, `admission_status`, `decision_rationale`, `bhuvan_layer`, `bhuvan_capabilities_url`, `bhuvan_capabilities_sha256`, `bhuvan_capabilities_cache_hit` and 11 more |

## Inspect a result

Run this from the repository root after a successful refresh.

```python
from pathlib import Path

import pandas as pd

files = sorted(Path("datasets").glob("IN_INDIA_CANE_SATELLITE_ANNUAL_FEATURES.csv"))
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

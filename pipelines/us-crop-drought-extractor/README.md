# US · Crop drought

Compare the share of agricultural production exposed to drought across weeks. Check the severity class and geographic weighting.

**Climate and water** · Python 3.11 · [Portfolio index](https://github.com/pedronipalhares/br-slaughter-ibge-extractor/tree/portfolio)

> **Download verified** · The live run produced 2 local file(s) and passed the runner’s output checks. This confirms retrieval at test time. It does not establish that every historical period is complete.

## Data and method

**Source** — `agindrought.unl.edu`

1. [us_crop_drought](extractors/us_crop_drought.py) → `US_CATTLE_DROUGHT.csv`, `US_CROP_DROUGHT.csv`.

**Implementation guide** — [`_fetch_with_retry()`](extractors/us_crop_drought.py#L76) · [`_fetch_all_commodities()`](extractors/us_crop_drought.py#L136) · [`_process_data()`](extractors/us_crop_drought.py#L158) · [`_save_data()`](extractors/us_crop_drought.py#L189) · [`extract()`](extractors/us_crop_drought.py#L205) · [`run()`](extractors/us_crop_drought.py#L228)

## Installation

Use an isolated environment. The commands below use macOS or Linux.

```sh
git clone --branch portfolio --depth 1 --filter=blob:none --sparse https://github.com/pedronipalhares/br-slaughter-ibge-extractor.git us-crop-drought-extractor
cd us-crop-drought-extractor
git sparse-checkout set pipelines/us-crop-drought-extractor
cd pipelines/us-crop-drought-extractor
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
| `US_CATTLE_DROUGHT.csv` | `Date`, `D0`, `D1`, `D2`, `D3`, `D4`, `Crop`, `Novalue`, `Index`, `Month`, `Year` |
| `US_CROP_DROUGHT.csv` | `Date`, `D0`, `D1`, `D2`, `D3`, `D4`, `Crop`, `Novalue`, `Index`, `Month`, `Year` |

## Inspect a result

Run this from the repository root after a successful refresh.

```python
from pathlib import Path

import pandas as pd

files = sorted(Path("datasets").glob("US_CATTLE_DROUGHT.csv"))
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

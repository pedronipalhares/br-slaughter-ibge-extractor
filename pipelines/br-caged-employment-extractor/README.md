# Brazil · CAGED employment

Measure hiring and departures in selected industries. Net job creation and the stock of employees answer different questions.

**Macro and credit** · Python 3.11 · [Portfolio index](https://github.com/pedronipalhares/br-slaughter-ibge-extractor/tree/portfolio)

> **Download verified** · The live run produced 25 local file(s) and passed the runner’s output checks. This confirms retrieval at test time. It does not establish that every historical period is complete.

## Data and method

**Source** — `ftp.mtps.gov.br`

1. [br_caged_employment](extractors/br_caged_employment.py) → `BR_CAGED_*.csv`, `BR_CAGED_FAEMING___SEEDS.csv`, `BR_CAGED_FAMRING___CANE.csv` and additional files.

**Implementation guide** — [`_transform_fingerprint()`](extractors/br_caged_employment.py#L133) · [`_read_json()`](extractors/br_caged_employment.py#L148) · [`_load_groupings()`](extractors/br_caged_employment.py#L154) · [`_download_file_from_ftp()`](extractors/br_caged_employment.py#L286) · [`_download_and_save_temp()`](extractors/br_caged_employment.py#L463) · [`_extract_locked()`](extractors/br_caged_employment.py#L906) · [`run()`](extractors/br_caged_employment.py#L948)

Included reference files are [CAGED.xlsx](groupings/CAGED.xlsx). Review these mappings and assumptions when updating the methodology.

## Installation

Use an isolated environment. The commands below use macOS or Linux.

```sh
git clone --branch portfolio --depth 1 --filter=blob:none --sparse https://github.com/pedronipalhares/br-slaughter-ibge-extractor.git br-caged-employment-extractor
cd br-caged-employment-extractor
git sparse-checkout set pipelines/br-caged-employment-extractor
cd pipelines/br-caged-employment-extractor
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

## Access and configuration

The code does not require an API key. Access remains subject to the source provider’s terms and availability.

Set `BACKFILL_START_YEAR=2026` to try only recent releases in a clean workspace. The default backfill begins in 2020. Use `CAGED_RECENT_MONTHS=1` to download just the most recent available file. Existing local archives can still contribute to the aggregate.

Large historical archives require substantial disk space. Run on a Unix system with filesystem locking. Only run one writer against the raw data directory at a time.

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
| `BR_CAGED_*.csv` | Source-dependent fields. Inspect the output header. |
| `BR_CAGED_FAEMING___SEEDS.csv` | `date`, `year`, `month`, `uf`, `State`, `município`, `City_Name`, `subclasse`, `Sector_EN`, `saldomovimentação`, `salário` |
| `BR_CAGED_FAMRING___CANE.csv` | `date`, `year`, `month`, `uf`, `State`, `município`, `City_Name`, `subclasse`, `Sector_EN`, `saldomovimentação`, `salário` |
| `BR_CAGED_FARMING___CORN.csv` | `date`, `year`, `month`, `uf`, `State`, `município`, `City_Name`, `subclasse`, `Sector_EN`, `saldomovimentação`, `salário` |
| `BR_CAGED_FARMING___SOY.csv` | `date`, `year`, `month`, `uf`, `State`, `município`, `City_Name`, `subclasse`, `Sector_EN`, `saldomovimentação`, `salário` |
| `BR_CAGED_PRODUCITON___WHEAT_FLOUR.csv` | `date`, `year`, `month`, `uf`, `State`, `município`, `City_Name`, `subclasse`, `Sector_EN`, `saldomovimentação`, `salário` |
| `BR_CAGED_PRODUCTION___BEER.csv` | `date`, `year`, `month`, `uf`, `State`, `município`, `City_Name`, `subclasse`, `Sector_EN`, `saldomovimentação`, `salário` |
| `BR_CAGED_PRODUCTION___COOKIES.csv` | `date`, `year`, `month`, `uf`, `State`, `município`, `City_Name`, `subclasse`, `Sector_EN`, `saldomovimentação`, `salário` |
| `BR_CAGED_PRODUCTION___CROP_CHEMICALS.csv` | `date`, `year`, `month`, `uf`, `State`, `município`, `City_Name`, `subclasse`, `Sector_EN`, `saldomovimentação`, `salário` |
| `BR_CAGED_PRODUCTION___MALT.csv` | `date`, `year`, `month`, `uf`, `State`, `município`, `City_Name`, `subclasse`, `Sector_EN`, `saldomovimentação`, `salário` |
| `BR_CAGED_PRODUCTION___PASTA.csv` | `date`, `year`, `month`, `uf`, `State`, `município`, `City_Name`, `subclasse`, `Sector_EN`, `saldomovimentação`, `salário` |
| `BR_CAGED_PRODUCTION___SODA.csv` | `date`, `year`, `month`, `uf`, `State`, `município`, `City_Name`, `subclasse`, `Sector_EN`, `saldomovimentação`, `salário` |
| `BR_CAGED_PRODUCTION___TRACTORS.csv` | `date`, `year`, `month`, `uf`, `State`, `município`, `City_Name`, `subclasse`, `Sector_EN`, `saldomovimentação`, `salário` |
| `BR_CAGED_PRODUCTION___WINE.csv` | `date`, `year`, `month`, `uf`, `State`, `município`, `City_Name`, `subclasse`, `Sector_EN`, `saldomovimentação`, `salário` |
| `BR_CAGED_RANCHER___CATTLE.csv` | `date`, `year`, `month`, `uf`, `State`, `município`, `City_Name`, `subclasse`, `Sector_EN`, `saldomovimentação`, `salário` |
| `BR_CAGED_RANCHER___CHICKEN.csv` | `date`, `year`, `month`, `uf`, `State`, `município`, `City_Name`, `subclasse`, `Sector_EN`, `saldomovimentação`, `salário` |
| `BR_CAGED_RANCHER___HATCHING.csv` | `date`, `year`, `month`, `uf`, `State`, `município`, `City_Name`, `subclasse`, `Sector_EN`, `saldomovimentação`, `salário` |
| `BR_CAGED_RANCHER___PORK.csv` | `date`, `year`, `month`, `uf`, `State`, `município`, `City_Name`, `subclasse`, `Sector_EN`, `saldomovimentação`, `salário` |
| `BR_CAGED_RETAIL___AGRICULTURE_INPUTS.csv` | `date`, `year`, `month`, `uf`, `State`, `município`, `City_Name`, `subclasse`, `Sector_EN`, `saldomovimentação`, `salário` |
| `BR_CAGED_RETAIL___AGRICULTURE_INPUTS_AND_GENERAL.csv` | `date`, `year`, `month`, `uf`, `State`, `município`, `City_Name`, `subclasse`, `Sector_EN`, `saldomovimentação`, `salário` |
| `BR_CAGED_RETAIL___CHICKEN.csv` | `date`, `year`, `month`, `uf`, `State`, `município`, `City_Name`, `subclasse`, `Sector_EN`, `saldomovimentação`, `salário` |
| `BR_CAGED_RETAIL___MEATS.csv` | `date`, `year`, `month`, `uf`, `State`, `município`, `City_Name`, `subclasse`, `Sector_EN`, `saldomovimentação`, `salário` |
| `BR_CAGED_RETAIL___SOY.csv` | `date`, `year`, `month`, `uf`, `State`, `município`, `City_Name`, `subclasse`, `Sector_EN`, `saldomovimentação`, `salário` |
| `BR_CAGED_SLAUGHER___BEEF.csv` | `date`, `year`, `month`, `uf`, `State`, `município`, `City_Name`, `subclasse`, `Sector_EN`, `saldomovimentação`, `salário` |
| `BR_CAGED_SLAUGHER___CHICKEN.csv` | `date`, `year`, `month`, `uf`, `State`, `município`, `City_Name`, `subclasse`, `Sector_EN`, `saldomovimentação`, `salário` |
| `BR_CAGED_SLAUGHER___PORK.csv` | `date`, `year`, `month`, `uf`, `State`, `município`, `City_Name`, `subclasse`, `Sector_EN`, `saldomovimentação`, `salário` |

## Inspect a result

Run this from the repository root after a successful refresh.

```python
from pathlib import Path

import pandas as pd

files = sorted(Path("datasets").glob("BR_CAGED_*.csv"))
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

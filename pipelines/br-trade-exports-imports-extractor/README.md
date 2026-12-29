# Brazil · Imports and exports by product

Reconcile Brazilian customs values and net weights by NCM grouping. Unit values can change because of product mix as well as price.

**Trade and logistics** · Python 3.11 · [Portfolio index](https://github.com/pedronipalhares/br-slaughter-ibge-extractor/tree/portfolio)

> **Download verified** · The live run produced 30 local file(s) and passed the runner’s output checks. This confirms retrieval at test time. It does not establish that every historical period is complete.

## Data and method

**Source** — `balanca.mdic.gov.br`

1. [br_trade_exports_imports](extractors/br_trade_exports_imports.py) → `BR_exports_BEEF.csv`, `BR_exports_BEVERAGES.csv`, `BR_exports_CHICKEN.csv` and additional files.

**Implementation guide** — [`load_ncm_grouping()`](extractors/br_trade_exports_imports.py#L112) · [`_download_with_progress_tracking()`](extractors/br_trade_exports_imports.py#L296) · [`_download_country_data()`](extractors/br_trade_exports_imports.py#L408) · [`_parse_malformed_csv()`](extractors/br_trade_exports_imports.py#L541) · [`_parse_import_with_extra_columns()`](extractors/br_trade_exports_imports.py#L597) · [`extract()`](extractors/br_trade_exports_imports.py#L1398) · [`run()`](extractors/br_trade_exports_imports.py#L1557)

Included reference files are [CO_NCM.xlsx](groupings/CO_NCM.xlsx), [PAIS.csv](groupings/PAIS.csv). Review these mappings and assumptions when updating the methodology.

## Installation

Use an isolated environment. The commands below use macOS or Linux.

```sh
git clone --branch portfolio --depth 1 --filter=blob:none --sparse https://github.com/pedronipalhares/br-slaughter-ibge-extractor.git br-trade-exports-imports-extractor
cd br-trade-exports-imports-extractor
git sparse-checkout set pipelines/br-trade-exports-imports-extractor
cd pipelines/br-trade-exports-imports-extractor
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

## Access and configuration

The code does not require an API key. Access remains subject to the source provider’s terms and availability.

The default backfill starts in 1997. Set `TRADE_START_YEAR` to a later year to limit the download. Leave enough space for compressed archives and their expanded data.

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
| `BR_exports_BEEF.csv` | Source-dependent fields. Inspect the output header. |
| `BR_exports_BEVERAGES.csv` | Source-dependent fields. Inspect the output header. |
| `BR_exports_CHICKEN.csv` | Source-dependent fields. Inspect the output header. |
| `BR_exports_CROP PROTECTION.csv` | Source-dependent fields. Inspect the output header. |
| `BR_exports_EGGS.csv` | Source-dependent fields. Inspect the output header. |
| `BR_exports_FERTILIZER.csv` | Source-dependent fields. Inspect the output header. |
| `BR_exports_FOOD BY PRODUCTS.csv` | Source-dependent fields. Inspect the output header. |
| `BR_exports_FUELS.csv` | Source-dependent fields. Inspect the output header. |
| `BR_exports_GRAINS.csv` | Source-dependent fields. Inspect the output header. |
| `BR_exports_PORK.csv` | Source-dependent fields. Inspect the output header. |
| `BR_exports_S&E.csv` | Source-dependent fields. Inspect the output header. |
| `BR_imports_BEEF.csv` | Source-dependent fields. Inspect the output header. |
| `BR_imports_BEVERAGES.csv` | Source-dependent fields. Inspect the output header. |
| `BR_imports_CHICKEN.csv` | Source-dependent fields. Inspect the output header. |
| `BR_imports_CROP PROTECTION.csv` | Source-dependent fields. Inspect the output header. |
| `BR_imports_EGGS.csv` | Source-dependent fields. Inspect the output header. |
| `BR_imports_FERTILIZER.csv` | Source-dependent fields. Inspect the output header. |
| `BR_imports_FOOD BY PRODUCTS.csv` | Source-dependent fields. Inspect the output header. |
| `BR_imports_FUELS.csv` | Source-dependent fields. Inspect the output header. |
| `BR_imports_GRAINS.csv` | Source-dependent fields. Inspect the output header. |
| `BR_imports_PORK.csv` | Source-dependent fields. Inspect the output header. |
| `BR_imports_S&E.csv` | Source-dependent fields. Inspect the output header. |
| `BR_exports_BEVERAGES INGREDIENTS.csv` | `Year`, `Month`, `Date`, `SG_UF_NCM`, `NO_PAIS`, `PRODUCT`, `SHEET`, `QT_ESTAT`, `KG_LIQUIDO`, `VL_FOB` |
| `BR_exports_E2G.csv` | `Year`, `Month`, `Date`, `SG_UF_NCM`, `NO_PAIS`, `PRODUCT`, `SHEET`, `QT_ESTAT`, `KG_LIQUIDO`, `VL_FOB` |
| `BR_exports_LUBES.csv` | `Year`, `Month`, `Date`, `SG_UF_NCM`, `NO_PAIS`, `PRODUCT`, `SHEET`, `QT_ESTAT`, `KG_LIQUIDO`, `VL_FOB` |
| `BR_exports_POULTRY.csv` | `Year`, `Month`, `Date`, `SG_UF_NCM`, `NO_PAIS`, `PRODUCT`, `SHEET`, `QT_ESTAT`, `KG_LIQUIDO`, `VL_FOB` |
| `BR_imports_BEVERAGES INGREDIENTS.csv` | `Year`, `Month`, `Date`, `SG_UF_NCM`, `NO_PAIS`, `PRODUCT`, `SHEET`, `QT_ESTAT`, `KG_LIQUIDO`, `VL_FOB` |
| `BR_imports_E2G.csv` | `Year`, `Month`, `Date`, `SG_UF_NCM`, `NO_PAIS`, `PRODUCT`, `SHEET`, `QT_ESTAT`, `KG_LIQUIDO`, `VL_FOB` |
| `BR_imports_LUBES.csv` | `Year`, `Month`, `Date`, `SG_UF_NCM`, `NO_PAIS`, `PRODUCT`, `SHEET`, `QT_ESTAT`, `KG_LIQUIDO`, `VL_FOB` |
| `BR_imports_POULTRY.csv` | `Year`, `Month`, `Date`, `SG_UF_NCM`, `NO_PAIS`, `PRODUCT`, `SHEET`, `QT_ESTAT`, `KG_LIQUIDO`, `VL_FOB` |

## Inspect a result

Run this from the repository root after a successful refresh.

```python
from pathlib import Path

import pandas as pd

files = sorted(Path("datasets").glob("BR_exports_BEEF.csv"))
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

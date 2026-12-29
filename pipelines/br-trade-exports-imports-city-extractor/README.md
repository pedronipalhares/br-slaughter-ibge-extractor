# Brazil · Municipal trade flows

Study where trade is registered by municipality and HS heading. The registration location can differ from the production site.

**Trade and logistics** · Python 3.11 · [Portfolio index](https://github.com/pedronipalhares/br-slaughter-ibge-extractor/tree/portfolio)

> **Download verified** · The live run produced 9 local file(s) and passed the runner’s output checks. This confirms retrieval at test time. It does not establish that every historical period is complete.

## Data and method

**Source** — `balanca.mdic.gov.br`

1. [br_trade_exports_imports_city](extractors/br_trade_exports_imports_city.py) → `BR_EXPORTS_CITY_ENZYMES.csv`, `BR_EXPORTS_CITY_FOOD.csv`, `BR_EXPORTS_CITY_GRAINS.csv` and additional files.

**Implementation guide** — [`_download_with_progress_tracking()`](extractors/br_trade_exports_imports_city.py#L285) · [`_download_country_data()`](extractors/br_trade_exports_imports_city.py#L415) · [`_parse_malformed_csv()`](extractors/br_trade_exports_imports_city.py#L523) · [`_parse_standard_csv_robust()`](extractors/br_trade_exports_imports_city.py#L559) · [`_parse_fallback_csv()`](extractors/br_trade_exports_imports_city.py#L597) · [`process_from_temp()`](extractors/br_trade_exports_imports_city.py#L1319) · [`run()`](extractors/br_trade_exports_imports_city.py#L1381)

Included reference files are [UF_MUN.csv](groupings/UF_MUN.csv), [CO_SH4.xlsx](groupings/CO_SH4.xlsx), [PAIS.csv](groupings/PAIS.csv). Review these mappings and assumptions when updating the methodology.

## Installation

Use an isolated environment. The commands below use macOS or Linux.

```sh
git clone --branch portfolio --depth 1 --filter=blob:none --sparse https://github.com/pedronipalhares/br-slaughter-ibge-extractor.git br-trade-exports-imports-city-extractor
cd br-trade-exports-imports-city-extractor
git sparse-checkout set pipelines/br-trade-exports-imports-city-extractor
cd pipelines/br-trade-exports-imports-city-extractor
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
| `BR_EXPORTS_CITY_ENZYMES.csv` | `Year`, `Month`, `Date`, `SG_UF_MUN`, `NO_MUN`, `NO_PAIS`, `NO_PAIS_PT_BR`, `PRODUCT`, `SHEET`, `KG_LIQUIDO`, `VL_FOB` |
| `BR_EXPORTS_CITY_FOOD.csv` | `Year`, `Month`, `Date`, `SG_UF_MUN`, `NO_MUN`, `NO_PAIS`, `NO_PAIS_PT_BR`, `PRODUCT`, `SHEET`, `KG_LIQUIDO`, `VL_FOB` |
| `BR_EXPORTS_CITY_GRAINS.csv` | `Year`, `Month`, `Date`, `SG_UF_MUN`, `NO_MUN`, `NO_PAIS`, `NO_PAIS_PT_BR`, `PRODUCT`, `SHEET`, `KG_LIQUIDO`, `VL_FOB` |
| `BR_EXPORTS_CITY_SOY BYPRODUCTS.csv` | `Year`, `Month`, `Date`, `SG_UF_MUN`, `NO_MUN`, `NO_PAIS`, `NO_PAIS_PT_BR`, `PRODUCT`, `SHEET`, `KG_LIQUIDO`, `VL_FOB` |
| `BR_EXPORTS_CITY_SOY BYPRODUCTS_3TENTOS.csv` | `Year`, `Month`, `Date`, `SG_UF_MUN`, `NO_MUN`, `NO_PAIS`, `NO_PAIS_PT_BR`, `PRODUCT`, `SHEET`, `KG_LIQUIDO`, `VL_FOB` |
| `BR_IMPORTS_CITY_ENZYMES.csv` | `Year`, `Month`, `Date`, `SG_UF_MUN`, `NO_MUN`, `NO_PAIS`, `NO_PAIS_PT_BR`, `PRODUCT`, `SHEET`, `KG_LIQUIDO`, `VL_FOB` |
| `BR_IMPORTS_CITY_FOOD.csv` | `Year`, `Month`, `Date`, `SG_UF_MUN`, `NO_MUN`, `NO_PAIS`, `NO_PAIS_PT_BR`, `PRODUCT`, `SHEET`, `KG_LIQUIDO`, `VL_FOB` |
| `BR_IMPORTS_CITY_GRAINS.csv` | `Year`, `Month`, `Date`, `SG_UF_MUN`, `NO_MUN`, `NO_PAIS`, `NO_PAIS_PT_BR`, `PRODUCT`, `SHEET`, `KG_LIQUIDO`, `VL_FOB` |
| `BR_IMPORTS_CITY_SOY BYPRODUCTS.csv` | `Year`, `Month`, `Date`, `SG_UF_MUN`, `NO_MUN`, `NO_PAIS`, `NO_PAIS_PT_BR`, `PRODUCT`, `SHEET`, `KG_LIQUIDO`, `VL_FOB` |

## Inspect a result

Run this from the repository root after a successful refresh.

```python
from pathlib import Path

import pandas as pd

files = sorted(Path("datasets").glob("BR_EXPORTS_CITY_ENZYMES.csv"))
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

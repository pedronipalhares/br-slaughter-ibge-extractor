# Canada · Protein StatCan

Compare Canadian meat supply and consumption by species. Keep annual availability and higher-frequency production on distinct time axes.

**Livestock and meat** · Python 3.11 · [Portfolio index](https://github.com/pedronipalhares/br-slaughter-ibge-extractor/tree/portfolio)

> **Download verified** · The live run produced 6 local file(s) and passed the runner’s output checks. This confirms retrieval at test time. It does not establish that every historical period is complete.

## Data and method

**Source** — `www150.statcan.gc.ca`

1. [ca_protein_statcan](extractors/ca_protein_statcan.py) runs with `--csv-only` → `CA_PROTEIN_CONSUMPTION_ANNUAL.csv`, `CA_PROTEIN_PRODUCTION_ANNUAL.csv`, `CA_LIVESTOCK_INVENTORY.csv` and additional files.

**Implementation guide** — [`fetch_table()`](extractors/ca_protein_statcan.py#L66) · [`build_consumption()`](extractors/ca_protein_statcan.py#L94) · [`build_production()`](extractors/ca_protein_statcan.py#L103) · [`build_inventory()`](extractors/ca_protein_statcan.py#L128) · [`build_supply()`](extractors/ca_protein_statcan.py#L142) · [`extract()`](extractors/ca_protein_statcan.py#L205) · [`run()`](extractors/ca_protein_statcan.py#L222)

## Installation

Use an isolated environment. The commands below use macOS or Linux.

```sh
git clone --branch portfolio --depth 1 --filter=blob:none --sparse https://github.com/pedronipalhares/br-slaughter-ibge-extractor.git ca-protein-statcan-extractor
cd ca-protein-statcan-extractor
git sparse-checkout set pipelines/ca-protein-statcan-extractor
cd pipelines/ca-protein-statcan-extractor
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
| `CA_PROTEIN_CONSUMPTION_ANNUAL.csv` |  · kg per person per year |
| `CA_PROTEIN_PRODUCTION_ANNUAL.csv` |  · head; tonnes; birds; CAD; kg per head (see unit column) |
| `CA_LIVESTOCK_INVENTORY.csv` |  · head |
| `CA_LIVESTOCK_SUPPLY_DISPOSITION.csv` |  · head |
| `CA_POULTRY_EGGS_MONTHLY.csv` |  · chicks; poults; layers; dozens; tonnes; CAD (see unit column) |
| `CA_LIVESTOCK_FARM_PRICES_MONTHLY.csv` |  · CAD per hundredweight, kilogram or dozen (see unit column) |

## Inspect a result

Run this from the repository root after a successful refresh.

```python
from pathlib import Path

import pandas as pd

files = sorted(Path("datasets").glob("CA_PROTEIN_CONSUMPTION_ANNUAL.csv"))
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

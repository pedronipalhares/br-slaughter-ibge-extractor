# Brazil · Procon SP retail prices

Compare retail basket quotations in São Paulo. Normalize package sizes before comparing price changes across items.

**Consumer demand** · Python 3.11 · [Portfolio index](https://github.com/pedronipalhares/br-slaughter-ibge-extractor/tree/portfolio)

> **Download verified** · The live run produced 1 local file(s) and passed the runner’s output checks. This confirms retrieval at test time. It does not establish that every historical period is complete.

## Data and method

**Source** — `www.procon.sp.gov.br`

1. [br_procon_sp_retail_prices](extractors/br_procon_sp_retail_prices.py) → `BR_PROCON_SP_Retail_Prices.csv`.

**Implementation guide** — [`_fetch_urls()`](extractors/br_procon_sp_retail_prices.py#L92) · [`_download()`](extractors/br_procon_sp_retail_prices.py#L138) · [`_parse_pdf()`](extractors/br_procon_sp_retail_prices.py#L151) · [`_fetch_one()`](extractors/br_procon_sp_retail_prices.py#L194) · [`extract()`](extractors/br_procon_sp_retail_prices.py#L205) · [`run()`](extractors/br_procon_sp_retail_prices.py#L232)

## Installation

Use an isolated environment. The commands below use macOS or Linux.

```sh
git clone --branch portfolio --depth 1 --filter=blob:none --sparse https://github.com/pedronipalhares/br-slaughter-ibge-extractor.git br-procon-sp-retail-prices-extractor
cd br-procon-sp-retail-prices-extractor
git sparse-checkout set pipelines/br-procon-sp-retail-prices-extractor
cd pipelines/br-procon-sp-retail-prices-extractor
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
| `BR_PROCON_SP_Retail_Prices.csv` | `survey_date`, `item`, `item_category`, `price_brl_min`, `price_brl_max`, `price_brl_avg`, `price_brl_prev_month`, `mom_pct`, `unit`, `n_chains_surveyed`, `city`, `source_bulletin_url`, `last_updated` |

## Inspect a result

Run this from the repository root after a successful refresh.

```python
from pathlib import Path

import pandas as pd

files = sorted(Path("datasets").glob("BR_PROCON_SP_Retail_Prices.csv"))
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

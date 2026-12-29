# Brazil · CPR

Compare the number and value of rural product notes with average ticket size. Separate new issuance from outstanding financing.

**Macro and credit** · Python 3.11 · [Portfolio index](https://github.com/pedronipalhares/br-slaughter-ibge-extractor/tree/portfolio)

> **Download verified** · The live run produced 7 local file(s) and passed the runner’s output checks. This confirms retrieval at test time. It does not establish that every historical period is complete.

## Data and method

**Source** — `www.gov.br`

1. [br_cpr](extractors/br_cpr.py) → `BR_CPR_AVERAGE_TICKET.csv`, `BR_CPR_COUNT.csv`, `BR_CPR_HEALTH.csv` and additional files.

**Implementation guide** — [`published_date()`](extractors/br_cpr.py#L121) · [`parse_pdf()`](extractors/br_cpr.py#L127) · [`parse_news()`](extractors/br_cpr.py#L178) · [`read_source()`](extractors/br_cpr.py#L215) · [`validate()`](extractors/br_cpr.py#L270) · [`run()`](extractors/br_cpr.py#L291)

## Installation

Use an isolated environment. The commands below use macOS or Linux.

```sh
git clone --branch portfolio --depth 1 --filter=blob:none --sparse https://github.com/pedronipalhares/br-slaughter-ibge-extractor.git br-cpr-extractor
cd br-cpr-extractor
git sparse-checkout set pipelines/br-cpr-extractor
cd pipelines/br-cpr-extractor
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
| `BR_CPR_AVERAGE_TICKET.csv` | `DATE`, `BR_CPR_AVERAGE_TICKET` |
| `BR_CPR_COUNT.csv` | `DATE`, `BR_CPR_COUNT` |
| `BR_CPR_HEALTH.csv` | `Source_URL`, `Status`, `Rows`, `Latest_Observation`, `Detail`, `Fetched_At` |
| `BR_CPR_MARKET.csv` | `DATE`, `Metric`, `Value`, `Unit`, `Period_Start`, `Bulletin_Date`, `Published_Date`, `Source_URL`, `Source_Page`, `Quality_Note` |
| `BR_CPR_REGISTRATIONS_CROP_YTD.csv` | `DATE`, `BR_CPR_REGISTRATIONS_CROP_YTD`, `Period_Start` |
| `BR_CPR_STOCK.csv` | `DATE`, `BR_CPR_STOCK` |
| `BR_CPR_VINTAGES.csv` | `DATE`, `Metric`, `Value`, `Unit`, `Period_Start`, `Bulletin_Date`, `Published_Date`, `Source_URL`, `Source_Page`, `Quality_Note` |

## Inspect a result

Run this from the repository root after a successful refresh.

```python
from pathlib import Path

import pandas as pd

files = sorted(Path("datasets").glob("BR_CPR_AVERAGE_TICKET.csv"))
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

# US · Beef grading volume

Follow the number of cattle graded by quality category and compare the grade mix with total inspected slaughter.

**Livestock and meat** · Python 3.11 · [Portfolio index](https://github.com/pedronipalhares/br-slaughter-ibge-extractor/tree/portfolio)

> **Download verified** · The live run produced 1 local file(s) and passed the runner’s output checks. This confirms retrieval at test time. It does not establish that every historical period is complete.

## Data and method

**Source** — `mymarketnews.ams.usda.gov`

1. [us_beef_grading_volume](extractors/us_beef_grading_volume.py) → `US_CATTLE_GRADING.csv`.

**Implementation guide** — [`run()`](extractors/us_beef_grading_volume.py#L131)

## Installation

Use an isolated environment. The commands below use macOS or Linux.

```sh
git clone --branch portfolio --depth 1 --filter=blob:none --sparse https://github.com/pedronipalhares/br-slaughter-ibge-extractor.git us-beef-grading-volume-extractor
cd us-beef-grading-volume-extractor
git sparse-checkout set pipelines/us-beef-grading-volume-extractor
cd pipelines/us-beef-grading-volume-extractor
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
| `US_CATTLE_GRADING.csv` | `WeekEnd Date  `, `National Prime`, `National Choice`, `National Select`, `National Other`, `Reg 1-5 Prime`, `Reg 1-5 Choice`, `Reg 1-5 Select`, `Reg 1-5 Other`, `Reg 6 Prime`, `Reg 6 Choice`, `Reg 6 Select`, `Reg 6 Other`, `Reg 7-8 Prime` and 65 more |

## Inspect a result

Run this from the repository root after a successful refresh.

```python
from pathlib import Path

import pandas as pd

files = sorted(Path("datasets").glob("US_CATTLE_GRADING.csv"))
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

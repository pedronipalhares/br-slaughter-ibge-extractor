# Brazil · River levels grain corridors

Monitor navigation conditions on grain shipping routes. Assess each gauge against its own historical range.

**Climate and water** · Python 3.11 · [Portfolio index](https://github.com/pedronipalhares/br-slaughter-ibge-extractor/tree/portfolio)

> **Download verified** · The live run produced 1 local file(s) and passed the runner’s output checks. This confirms retrieval at test time. It does not establish that every historical period is complete.

## Data and method

**Source** — `telemetriaws1.ana.gov.br`, `www.sgb.gov.br`

1. [br_river_levels_grain_corridors](extractors/br_river_levels_grain_corridors.py) → `BR_RIVER_LEVELS_GRAIN_CORRIDORS.csv`.

**Implementation guide** — [`_build_session()`](extractors/br_river_levels_grain_corridors.py#L104) · [`_parse_ana_xml()`](extractors/br_river_levels_grain_corridors.py#L119) · [`_fetch_ana_chunk()`](extractors/br_river_levels_grain_corridors.py#L144) · [`_fetch_sace()`](extractors/br_river_levels_grain_corridors.py#L158) · [`_fetch_station()`](extractors/br_river_levels_grain_corridors.py#L208) · [`run()`](extractors/br_river_levels_grain_corridors.py#L241)

## Installation

Use an isolated environment. The commands below use macOS or Linux.

```sh
git clone --branch portfolio --depth 1 --filter=blob:none --sparse https://github.com/pedronipalhares/br-slaughter-ibge-extractor.git br-river-levels-grain-corridors-extractor
cd br-river-levels-grain-corridors-extractor
git sparse-checkout set pipelines/br-river-levels-grain-corridors-extractor
cd pipelines/br-river-levels-grain-corridors-extractor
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
| `BR_RIVER_LEVELS_GRAIN_CORRIDORS.csv` | `Date`, `Station`, `Station_Code`, `River`, `Corridor`, `Level_cm`, `Level_Min_cm`, `Level_Max_cm`, `Level_Close_cm`, `Flow_m3s`, `N_Readings`, `Source` |

## Inspect a result

Run this from the repository root after a successful refresh.

```python
from pathlib import Path

import pandas as pd

files = sorted(Path("datasets").glob("BR_RIVER_LEVELS_GRAIN_CORRIDORS.csv"))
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

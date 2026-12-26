# pybis-client
*This project is independent and not affiliated with or endorsed by the Bank for International Settlements (BIS).*
*It was built to make research data extraction from the Bank for International Settlements (BIS) less burdensome and more reproducible: every request is rate-limited and logged.*

[![CI](https://github.com/hmorao95/pybis-client/actions/workflows/ci.yml/badge.svg)](https://github.com/hmorao95/pybis-client/actions/workflows/ci.yml)
[![Docs](https://github.com/hmorao95/pybis-client/actions/workflows/docs.yml/badge.svg)](https://github.com/hmorao95/pybis-client/actions/workflows/docs.yml)
[![PyPI](https://img.shields.io/pypi/v/pybis-client.svg)](https://pypi.org/project/pybis-client/)
[![GitHub release](https://img.shields.io/github/v/release/hmorao95/pybis-client)](https://github.com/hmorao95/pybis-client/releases)
[![Downloads](https://static.pepy.tech/badge/pybis-client/month)](https://pepy.tech/projects/pybis-client)
[![Python](https://img.shields.io/badge/python-3.12%2B-blue.svg)](https://www.python.org/downloads/)
[![uv](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/uv/main/assets/badge/v0.json)](https://github.com/astral-sh/uv)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![Checked with mypy](https://img.shields.io/badge/mypy-checked-2a6db2.svg)](https://mypy-lang.org/)
[![zizmor](https://img.shields.io/badge/%F0%9F%8C%88-zizmor-white?labelColor=white)](https://zizmor.sh/)
[![Keep a Changelog](https://img.shields.io/badge/changelog-Keep%20a%20Changelog-orange.svg)](https://keepachangelog.com)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](https://opensource.org/license/mit)

A small, typed Python wrapper for the statistics API of the
[Bank for International Settlements (BIS)](https://data.bis.org/).

The BIS Data Portal publishes its statistics through a keyless SDMX 2.1 REST
API (`https://stats.bis.org/api/v1`): central bank policy rates, effective
and bilateral exchange rates, credit to the non-financial sector, credit-to-GDP
gaps, debt service ratios, property and consumer prices, banking, debt
securities and derivatives statistics. Each dataset is a dataflow of the
agency `BIS` (`WS_CBPOL` holds the policy rates). Each series has a key, one
code per dimension joined by dots: in `WS_CBPOL`, `M.US` is the monthly (`M`)
policy rate of the United States (`US`). The Data Portal also offers every
dataflow as a bulk zip file. This wrapper handles both for you:

- Lists and searches the dataflows, a dataflow's dimensions in key order and
  the codes of any dimension or coded attribute. By default it lists only the
  codes that have data in that dataflow (BIS code lists are shared across
  dataflows and hold many codes a dataflow does not use).
- **Builds keys** from a mapping of dimension values
  (`{"freq": "M", "ref_area": ["US", "GB"]}`) and checks every code. A raw
  key string works too.
- Returns data as a **typed long frame**, one row per series and observation,
  with each code's label and every attribute. Period labels (`2024`,
  `2024-Q3`, `2024-07`, `2024-07-01`) become dates at the period start.
- Also offers a **wide frame** (one column per series) and the **tidy long
  shape** shared by these wrappers (`date`, the key's dimensions, `value`,
  `unit`), plus polars output.
- Downloads the Data Portal's **bulk files** into memory or to a path you
  choose, and tells **when a dataflow last changed** (`last_updated`).
- Tells what a dataflow or a key holds (`availability`): the series count and
  the codes with data.
- Exports to CSV/Excel/Parquet/JSON and keeps a CSV current by re-fetching a
  two-year look-back window.
- Keeps to **one request a second per host**. Nothing is cached: every call
  goes to the service, and nothing is written to disk unless you export it.

No API key is needed.

## Quickstart

Install it from PyPI (Python 3.12 or newer).

```bash
pip install pybis-client      # or: uv add pybis-client
pip install "pybis-client[polars]"      # polars output; or: uv add "pybis-client[polars]"
```

The import name is `pybis` and the command is `pybis-client`.

To work on the code instead, you need [git](https://git-scm.com/downloads) and
[uv](https://docs.astral.sh/uv/):

```bash
git clone https://github.com/hmorao95/pybis-client.git
cd pybis-client
uv sync
```

In a uv project, run it with `uv run` (with pip, drop that prefix):

```bash
# Find a dataflow
uv run pybis-client dataflows --search "exchange"

# Monthly policy rates of the US and the UK since 2020, tidy, saved to outputs/
uv run pybis-client data WS_CBPOL M.US+GB --start 2020-01 --tidy --out policy.csv
```

A bare output filename is written into an `outputs/` folder in the current
directory. Pass a path with a directory to write elsewhere.

## Usage from Python

```python
from pybis import BIS

bis = BIS()

# What is there
bis.dataflows(search="property")  # agency, flow, version, name
bis.dimensions("WS_CBPOL")  # FREQ, REF_AREA
bis.codes("WS_CBPOL", "ref_area")  # codes with data in this dataflow
bis.codes("WS_CBPOL", "freq", with_data=False)  # the whole code list

# Keys: a string, or dimension values (missing dimensions are wildcards)
bis.build_key("WS_CBPOL", {"freq": "M", "ref_area": ["US", "GB"]})
# 'M.US+GB'

# Data: the long frame, one row per series and observation
rates = bis.data("WS_CBPOL", "M.US+GB", start="2020-01")

# Several series side by side, or the tidy shape
wide = bis.data("WS_CBPOL", "M.US+GB+XM", start="2020", wide=True)
tidy = bis.data("WS_EER", "M.N.B.US", last_n=12, tidy=True)

# What a dataflow or a key holds
bis.availability("WS_CBPOL")  # series count, codes with data
bis.availability("WS_CBPOL", "M.US+GB")

# Bulk files: bytes in memory, or streamed to a path
zipped = bis.bulk("WS_CBPOL", "csv_col")
bis.bulk("WS_CBPOL", "csv_flat", path="cbpol_flat.zip")

# Skip the download when nothing changed
stamp = bis.last_updated("WS_CBPOL")  # Timestamp('2026-12-02 09:48:42+0000', tz='UTC')

# Export and incremental update
bis.to_parquet("policy.parquet", "WS_CBPOL", "M.US+GB")
bis.update_csv("policy.csv", "WS_CBPOL", "M.US+GB", tidy=True)
```

A dataflow can be named `WS_CBPOL` (the agency is always `BIS`),
`BIS,WS_CBPOL` or `BIS,WS_CBPOL,1.0` (a pinned version). A key string goes
out as a single request. A key given as a mapping also needs the dataflow's
structure: one extra request the first time a client sees the dataflow.
`dimensions` and `codes` (with data) add one availability request, also
remembered by the client.

In a key string an empty part is a wildcard and `+` joins alternatives:
`M.US+GB`; `all` (or no key, or a key of wildcards only) asks for every
series, which on a large dataflow is a big answer (the client logs a
warning); use `bulk()` for whole dataflows. Codes are matched exactly; a
mapping key is checked against the code lists, with a hint when only the case
differs.

## Data

### Period labels and dates

`date` is the first day of the period. `time_period` keeps the BIS's label.

| Frequency | Label | `date` |
|---|---|---|
| annual | `2025` | 2025-01-01 |
| half-yearly | `2026-S1` | 2026-01-01 |
| quarterly | `2025-Q3` | 2025-07-01 |
| monthly | `2025-12` | 2025-12-01 |
| weekly | `2026-W43` | 2026-10-19 (the ISO week's Monday) |
| daily | `2026-11-03` | 2026-11-03 |

The type of `date` is `datetime64[ns]`. Nanoseconds begin in September 1677,
and the annual consumer prices of the United Kingdom (`A.GB.628` in
`WS_LONG_CPI`) in 1661: an answer with such an early period has
`datetime64[us]`.

`start` and `end` take the same labels (or a `datetime.date`); both are
inclusive, and a coarser label covers its whole period: `end="2025"` includes
2025-Q4 and 2025-12. `parse_period(label)` does the conversion on its own.

### Units

BIS dataflows carry `UNIT_MEASURE` (an attribute, or a dimension in some
dataflows such as `WS_LONG_CPI`, with numeric or currency codes: `368` is
"Per cent per year", `USD` "US dollar") and often `UNIT_MULT` (a power of
ten: `9` is billions). The values are as published, not scaled. The tidy
`unit` is the unit's label (its code with `labels=False`) with the multiplier
folded in: `US dollar billions`, `Per cent per year`. The long frame keeps
both codes and their labels.

### Attributes attached to part of the key

Some attributes are attached to only some of the dimensions (the effective
exchange rates' `UNIT_MEASURE` is not attached to `FREQ`). The API sends those
as rows without a period or value; the client spreads them over the
observations with the same codes and drops the rows, so every observation
carries its unit.

## Output shapes

### Long output (the default)

One row per series and observation, sorted by key, then date. The columns
use the BIS's ids in lower case:

| Column | Holds |
|---|---|
| `key` | the dimension codes joined by dots, `M.US` |
| `freq`, `freq_label`, `ref_area`, ... | each dimension's code and label, as text |
| `time_period` | the period label as published |
| `date` | the period start (`datetime64[ns]`; `datetime64[us]` with periods before 1677) |
| `obs_value` | float |
| `unit_measure`, `unit_measure_label`, `obs_status`, `title`, ... | each attribute's code and (for coded attributes) label, as text |

`labels=False` asks for the codes only, a smaller answer.

### Wide output

`wide=True` gives `date` plus one float column per series key.

### Tidy output

`tidy=True` returns the long shape shared by these wrappers:

| Column | Holds |
|---|---|
| `date` | the period start (`datetime64[ns]`; `datetime64[us]` with periods before 1677) |
| the key's dimensions | `freq`, `ref_area`, ... (string codes) |
| `value` | float |
| `unit` | the unit of measure with `UNIT_MULT` folded in, or `<NA>` |

Rows are sorted by the dimensions, then date.

The property prices `WS_SPP` have a dimension called `VALUE` (`N` nominal, `R`
real). In the tidy shape it is the column `dim_value`, next to the `value` of
the observation. The other shapes keep the BIS's name.

### Polars

With the extra installed (`pybis-client[polars]`), `as_polars=True` on `data`
returns a `polars.DataFrame` in any shape.

### Bulk files

`bulk(flow, fmt="csv_flat", path=None)` downloads one of the Data Portal's
[bulk files](https://data.bis.org/bulkdownload), always the latest data:

| `fmt` | Holds |
|---|---|
| `csv_flat` | one row per observation (SDMX-CSV, `CODE: Label` cells) |
| `csv_col` | one row per series, one column per period |
| `csv_row` | one row per period, one column per series (not for every dataflow) |
| `sdmx-compact-2.1`, `sdmx-generic-2.1` | SDMX-ML 2.1 |
| `sdmx_edi` | SDMX-EDI (GESMES; not for every dataflow) |

Without `path` the zip comes back as `bytes`, in memory; with `path` it is
streamed to that file (or, for an existing folder, to the file's own name
inside it). The client never keeps a copy. Some files are large: the policy
rates' `csv_flat` is a 4 MB zip of a 480 MB CSV. Read the zip with
`zipfile` (or `pandas.read_csv` on the zip path).

### Incremental updates

`update_csv(path, flow, key, ...)` keeps a CSV of the long or tidy shape.

- The first run writes the full extract (from `start`, if given).
- Later runs re-fetch a look-back window. It starts `lookback_days` (730 by
  default) before the earliest of the series' last stored dates, so a series
  that lags the others is re-read too. Every 365 days are one calendar year, so
  the default is two full years. Pass `start` to choose the window yourself, or
  a larger `lookback_days` for older revisions.
- A series that the file does not hold yet, such as a country the BIS added
  under a wildcard, is fetched from the file's first stored date, with one more
  request. So is a series that the BIS moved to another unit or base year under
  the same key (`Index, 2010 = 100` to `Index, 2020 = 100`): the file then
  holds the whole series in the new unit, and a warning in the log names it. If
  you chose `start` yourself, it is kept, and a warning names the series it
  cuts.
- A new series is noticed by its values in the look-back window. One that ended
  before the window is not, and nothing says so: after widening the key, run
  once with the file's first date as `start`. For rows older than the file's
  first date, run once with an earlier `start`.
- Rows are upserted on the series key and date (in the tidy shape, the
  dimensions and date). A file with nothing to change is left untouched.
- The update is wrapkit's `update_frame`: the file is sorted by the key and
  has the same bytes on every run. Use the same shape and `labels` setting on
  every run: a stored file with other columns raises
  `wrapkit.incremental.SchemaChangeError` instead of mixing rows. So does a
  tidy file, whose columns are the same with both settings, when its `unit`
  holds names (`Per cent per year`) and the run gives codes (`368`), or the
  other way round.

Each run is one data request, or two when series are read from the file's first
date. To save it, check `last_updated()` first and run the update only when the
dataflow changed since your last run:

```python
last_run = pd.Timestamp("2026-11-01", tz="UTC")  # kept by your script
if bis.last_updated("WS_CBPOL") > last_run:
    bis.update_csv("policy.csv", "WS_CBPOL", "M.US+GB", tidy=True)
```

`last_updated` reads the `Last-Modified` header of the dataflow's bulk file
(one HEAD request, nothing downloaded): the Data Portal rebuilds the bulk
files at each release, and the API itself gives no update time.

`update_csv` returns only the new or revised rows. Use the same key and filters
on every run. `new_observations(existing, flow, key, ...)` returns that delta
for a DataFrame or CSV path without writing anything. If you read the file
with `pandas.read_csv` yourself, pass `keep_default_na=False`: otherwise
pandas takes `NA`, the code of Namibia, for a missing value.

## Request limits

The BIS publishes no request rate in the pages read (5 December 2026). Its
[terms](https://data.bis.org/help/legal) say the BIS "reserves the right to
limit or suspend any User's IP address access to the APIs at any time and
without notice". Following wrapkit's rule for providers without a published
number, the client picks a conservative rate:

- **One request a second, per host**, defined as `pybis.BIS_LIMIT`
  (`RateLimit(requests_per_second=1)`, source "no published limit;
  data.bis.org/help/legal reserves the right to limit IP access (read
  2026-12-05); conservative choice"). The API (`stats.bis.org`) and the bulk
  files (`data.bis.org`) are different hosts, so each has its own budget
  (throttle keys `stats.bis.org` and `data.bis.org`). Every request counts,
  structure queries, HEAD requests and retries included. All clients in one
  Python process share these budgets; separate processes do not coordinate.
- To slow down, pass a lower rate: `BIS(requests_per_second=0.2)` sends one
  request every five seconds to each host. `None` (the default) or `0` means
  the limit's rate; the throttle cannot be turned off. Asking for more raises
  `pybis.RateLimitError` when the client is built.
- There is no daily quota, so wrapkit's `QuotaExhausted` never applies here.
- A 500, 502, 503 or 504 answer (or a dropped connection) is retried up to
  twice (`max_retries=2`), after a back-off and its turn under the limit.
- **A 429 is never retried**: it raises `pybis.BISError` at once.
- An HTML 403 (a content-delivery network's block or challenge) raises
  `pybis.BlockedError` at once; wait before trying again.
- Prefer `bulk()` to `data(flow)` without a key for whole dataflows: one file
  instead of a large query.

**No cache, by design.** The client keeps no copy of answers on disk (the
owner's rule for these wrappers); the dataflow list, structures and codes
with data are remembered in memory for the life of a client only. Use
`last_updated()` to skip unchanged dataflows and `update_csv()` to keep your
own copy current.

## Errors

- A key that matches nothing (HTTP 404 "No data for data query") returns an
  empty frame.
- An unknown dataflow is a 404 ("No Dataflow exists for query"); it raises
  `pybis.BISError` with the service's one-line reason.
- A bulk format the Data Portal does not offer for a dataflow raises
  `pybis.BISError` (HTTP 404); `csv_flat` and `csv_col` exist for every
  dataflow.

## Command line

Every method of the CLI is a subcommand; run `uv run pybis-client --help`.

```bash
uv run pybis-client dataflows --search "credit"
uv run pybis-client dimensions WS_CBPOL
uv run pybis-client codes WS_CBPOL ref_area --search united
uv run pybis-client codes WS_CBPOL freq --all-codes
uv run pybis-client build-key WS_CBPOL --dims "freq=M;ref_area=US+GB"
uv run pybis-client availability WS_CBPOL
uv run pybis-client availability WS_CBPOL M.US+GB
uv run pybis-client last-updated WS_CBPOL

uv run pybis-client data WS_CBPOL M.US --start 2024-01 --end 2024-12
uv run pybis-client data WS_CBPOL M.US+GB --wide --out policy.xlsx
uv run pybis-client data WS_CBPOL M.US --last-n 1 --no-labels

uv run pybis-client bulk WS_CBPOL --fmt csv_col          # outputs/WS_CBPOL_csv_col.zip
uv run pybis-client bulk WS_EER --out eer_flat.zip

uv run pybis-client update-csv policy.csv WS_CBPOL M.US+GB --start 2000-01 --tidy
```

`--dims` takes `DIMENSION=CODE` pairs separated by `;`, in place of a key (not
together with one). Name each dimension once and join several codes with `+`:
`ref_area=US+GB`. Printed long frames show the key, period, value, status, unit
and multiplier; `--out` writes every column and picks the format from the
suffix (`.csv`, `.xlsx`, `.parquet`, `.json`). A failed command prints a
one-line `Error: ...` and exits with code 1.

## Logging

The library logs to the `pybis` logger and stays silent until you attach a
handler. Requests and throttle sleeps go out at `DEBUG`; retries after a 5xx
answer, requests for `all`, and series that an update finds in another unit or
stores without their earlier rows at `WARNING`; one summary line per fetch,
download, export or incremental update at `INFO`.

```python
import logging

logging.basicConfig(format="%(asctime)s %(name)s %(levelname)s %(message)s")
logging.getLogger("pybis").setLevel(logging.INFO)
```

On the command line, two flags work with any command (before or after it):

```bash
# Colored log lines on stderr; stdout keeps only the command's output
uv run pybis-client data WS_CBPOL M.US --start 2024-01 --log-level info

# Also append a full DEBUG log with timestamps (bare names go to outputs/)
uv run pybis-client update-csv policy.csv WS_CBPOL M.US --log-file bis.log
```

`--log-level` takes `debug`, `info`, `warning` (the default, which keeps the
CLI quiet) or `error`. When a command fails, the full traceback goes to the log
(visible with `--log-level debug`, always kept in `--log-file`).

## Layout

<!-- docs-layout-start -->

The package follows the [layout shared by every wrapkit-based
wrapper](https://github.com/hmorao95/wrapkit#wrapper-layout): `client.py` is
the only module that makes HTTP requests and `cli.py` holds the command line
and its entry point `pybis.cli:cli`.

```text
src/pybis/
  __init__.py          Public package interface for `pybis`.
  __main__.py          Run the command-line interface as `python -m pybis`.
  cli.py               Command-line interface: the `pybis-client` console
                       script and `python -m pybis`.
  client.py            Client for the Bank for International Settlements (BIS)
                       statistics API.
  exceptions.py        Exceptions raised by `pybis`.
  frames.py            Turning SDMX-CSV answers into DataFrames: the long, wide
                       and tidy shapes (no HTTP).
  incremental.py       Incremental CSV updates: the look-back window, shape
                       checks and the upsert (no HTTP).
  keys.py              Dataflow references and series keys (no HTTP).
  periods.py           SDMX period labels: parsing them into dates and checking
                       period bounds (no HTTP).
  structure.py         Reading SDMX-JSON structure messages: dimensions, codes
                       and availability (no HTTP).
tests/
  __init__.py          Tests for pybis (never the network, but for the
                       live-marked test).
  conftest.py          Shared pytest fixtures.
  fakes.py             Fakes shared by the tests: an in-memory BIS service and
                       a fake HTTP session.
  test_cli.py          Tests for `pybis.cli`: the Fire commands and the entry
                       point.
  test_client.py       Tests for `pybis.client`, never on the network.
  test_exceptions.py   Tests for `pybis.exceptions`.
  test_frames.py       Tests for `pybis.frames`.
  test_incremental.py  Tests for `pybis.incremental`.
  test_init.py         Tests for `pybis` itself: the version and the public
                       names.
  test_keys.py         Tests for `pybis.keys`.
  test_live.py         One live smoke test (opt in with `-m live`).
  test_main.py         Tests for `pybis.__main__` (`python -m pybis`).
  test_periods.py      Tests for `pybis.periods`.
  test_structure.py    Tests for `pybis.structure`.
  fixtures/            Recorded or synthetic answers; NOTICE.md gives their
                       source.
docs/                  Sphinx site.
```

<!-- docs-layout-end -->

## Development

```bash
uv sync
uv run pytest               # network-mocked tests + coverage
uv run pytest -m live       # one smoke test against the real API (1 request)
```

Full quality gate (mirrors CI):

```bash
uv run ruff check . && uv run ruff format --check .
uv run codespell src tests docs README.md CHANGELOG.md
uv run deptry src
uv run interrogate -c pyproject.toml src tests   # docstring coverage >= 95%
uv run mypy
uv run ty check
uv run pytest
uv run --group docs sphinx-build -W --keep-going -b html docs docs/_build/html
```

In a clone, `uv sync` uses Python 3.12, set in `.python-version` (uv downloads
it if needed). Python 3.12 is the minimum supported version.

## Documentation

A Sphinx documentation site lives under `docs/`: installation, a usage guide,
the package layout, the API reference generated from the docstrings and the
changelog. CI builds it on every push and pull request
([Docs workflow](https://github.com/hmorao95/pybis-client/actions/workflows/docs.yml),
warnings are errors) and publishes it to
<https://hmorao95.github.io/pybis-client/> from `main`. To build it locally:

```bash
uv sync --group docs
uv run sphinx-build -W --keep-going -b html docs docs/_build/html
```

## Citation

If you use this wrapper, please cite it (see `CITATION.cff` in the source distribution):

> Morão, H. (2026). *pybis-client* (v0.1.0) [Software].
> https://github.com/hmorao95/pybis-client

Please also cite the BIS as the source of the data (below).

## Data and terms

The MIT License (`LICENSE` in the source distribution) covers this code only, not the data.

Data: [Bank for International Settlements](https://www.bis.org/), BIS Data
Portal statistics. Under the BIS's
[Terms of permitted use of BIS statistics](https://data.bis.org/help/legal)
(read 5 December 2026):

- Use of the statistics is unrestricted, provided that, if they are
  reproduced, the BIS is cited as the source.
- In a commercial publication or product, their inclusion must not result in
  any additional charge to subscribers or users.
- A translation needs a statement that it is not an official BIS
  translation.
- No endorsement by, or affiliation with, the BIS may be implied, and the
  statistics come without warranty.
- Most data sets rely on national statistics communicated to the BIS by
  central banks and other authorities.
- The APIs are provided "as is". The BIS may suspend them or limit any IP
  address's access at any time and without notice (see
  Request limits). Users may not modify, distribute,
  decompile or reverse engineer the APIs. This client only calls the public
  APIs and downloads the published files as any user would; it does none of
  those things.

The general terms of the bis.org website
([bis.org/terms_conditions.htm](https://www.bis.org/terms_conditions.htm))
restrict other BIS material to non-commercial redistribution, but expressly
exclude the Data Portal statistics, which follow the terms above.

Suggested credit:

> Source: Bank for International Settlements, <dataset> (<dataflow id>),
> accessed <date>.

For example: Source: Bank for International Settlements, Central bank policy
rates (WS_CBPOL), accessed 5 December 2026.

The test fixtures are small BIS answers, trimmed, plus two adapted files;
see `tests/fixtures/NOTICE.md` in the source repository. This project is
not affiliated with or endorsed by the BIS.

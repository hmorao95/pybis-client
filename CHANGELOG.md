# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com),
and this project adheres to [Semantic Versioning](https://semver.org).

## [Unreleased]

### Fixed

All of these faults are in version 0.1.0.

- `update_csv` stores the whole history of a series that is new to the file.
  When the BIS added a series under a wildcard key (or without a key), or when
  a code was added to the key, the new series got the two-year look-back window
  only, without a warning, and later runs did not complete it. It is now
  fetched from the file's first stored date, with one more request. With a
  `start` of your own, a warning names the series instead, in
  `new_observations` too.
  **Files to repair:** those kept with a wildcard key, without a key or with a
  key that has grown, in which a series begins about two years before the run
  that added it. Run `update_csv` once with `start` set to the file's first
  date. The new version does not find these gaps by itself.
- Property prices (`WS_SPP`) are available in the tidy shape. Every call with
  `tidy=True` or `--tidy` stopped with "The column label 'value' is not
  unique", because the dataflow has a dimension called `VALUE` (nominal or
  real). In the tidy shape that dimension is now the column `dim_value`. No
  file could be written, so none has to be fetched again.
- Series that begin before September 1677 can be fetched, in every shape and
  with `update_csv`. The annual consumer prices of the United Kingdom
  (`A.GB.628` in `WS_LONG_CPI`, from 1661), and every query that included them,
  stopped with "Out of bounds nanosecond timestamp". The `date` of such an
  answer is `datetime64[us]`; all others stay `datetime64[ns]`. A file that was
  fetched from 1678 to avoid the error can be completed with one run and
  `start="1661"`.
- `update_csv` no longer leaves one series on two base years. When the BIS moves
  an index to another base year under the same key, as it did with the
  effective exchange rates in January 2023 (from 2010 = 100 to 2020 = 100), the
  rows before the look-back window kept the old base. A series whose unit has
  changed is now fetched again from the file's first date, with one more
  request, and a warning names it. No file of this package is known to be
  affected: that change is older than its first version.
- The look-back of `update_csv` goes back by calendar years: every 365 days are
  one. It started one day late when it crossed a 29 February: on 2 January 2023
  for annual data that end in 2025. If the BIS leaves out a period that began
  before the day asked for, as the ECB does (this was not checked at the BIS),
  the year 2023 was not read again; in quarterly and monthly data it was the
  oldest quarter or month of the two years.
  **Files to repair:** the next `update_csv` reads the year 2023 again in an
  annual file that still ends in 2025. In other files updated across a 29
  February one period can lack a revision: run `update_csv` once with an
  earlier `start`, such as `start="2022"`.
- A tidy file is not updated with the other `labels` setting: it then held unit
  codes (`368`) in some rows and names (`Per cent per year`) in others, with the
  values right. `update_csv` raises `SchemaChangeError`, as the README says.
  **Files to fetch again:** tidy files that were updated with both settings.
  They are refused with either one: delete them and run `update_csv` again.
- A key of wildcards only, such as `..` or an empty mapping, asks for every
  series, with the usual warning. For a dataflow of three dimensions the address
  was sent without the dataflow, so the query could not work, and for one of two
  dimensions without the key.
- `new_observations` takes a stored extract read with `pandas.read_csv`. It
  returned every row as revised, because pandas reads codes such as `368` as
  numbers (or, with `dtype=str`, the values as text).
- On the command line, a key together with `--dims` is an error, and so is a
  dimension named twice in `--dims`. The key, or the first of the two values,
  was dropped without a message.
  **Files to fetch again:** those written by such a command (`--out`,
  `update-csv`). They hold only the series that `--dims` asked for, with the
  last of the two values.

### Changed

- The lock file moves to wrapkit 0.11.8. Versions 0.11.0 to 0.11.6 could take
  two text codes such as 12 and 12.0 for one when a stored file is updated. The
  requirement `wrapkit>=0.11,<0.12` is unchanged.
- `update_csv` now runs on wrapkit's shared update,
  `wrapkit.incremental.update_frame`, instead of chaining its steps here. What
  it adds, keeps and returns is unchanged, and so are the look-back window and
  the CLI's status line, but:
  - the first run's file is now sorted by the key (series key and date; in the
    tidy shape the dimensions and date), as later runs already were;
  - a stored file with other columns raises
    `wrapkit.incremental.SchemaChangeError`: labels switched on or off used
    to be merged into a mixed file. The look-back still checks the shape
    first, so the long shape against the tidy one keeps its error naming the
    missing `obs_value` or `value` column (with an explicit `start` it is now
    the `SchemaChangeError`, also a `ValueError`).

## [0.1.0] - 2026-12-19

The first release on PyPI (`pip install pybis-client`).

### Added

- `BIS` client for the BIS statistics API (`stats.bis.org/api/v1`, SDMX 2.1
  REST, no key): `dataflows` (with search), `dimensions` and `codes` (by
  default only the codes with data in the dataflow), `build_key` (codes
  checked against the code lists), `data`, `availability` (series count and
  codes with data, of a dataflow or a key) and `last_updated` (the
  `Last-Modified` time of the dataflow's bulk file), the
  `to_csv`/`to_excel`/`to_parquet`/`to_json` writers, `new_observations` and
  `update_csv`.
- `bulk`: the Data Portal's bulk zip files (`csv_flat`, `csv_col`, `csv_row`,
  `sdmx-compact-2.1`, `sdmx-generic-2.1`, `sdmx_edi`), returned as bytes or
  streamed to a path; never cached.
- Dataflows named as `ID`, `BIS,ID` or `BIS,ID,VERSION`; keys as strings or
  mappings of dimension values (`build_key`, `KeySpec`). Structure queries
  use SDMX-JSON; data use SDMX-CSV 2.0 (with or without labels), with
  attribute-only rows spread over the observations they describe.
- The typed long frame (key, each dimension's code and label, `time_period`,
  `date` at the period start, `obs_value`, each attribute's code and, when
  coded, label), `labels=False` for codes only, a wide frame and the tidy
  shape (`date`, the key's dimensions, `value`, and `unit` with `UNIT_MULT`
  folded in); polars output (`as_polars=True`, `polars` extra).
- `BIS_LIMIT`: one request a second per host (`stats.bis.org` and
  `data.bis.org`, no published rate), shared by every client in the process;
  a faster `requests_per_second` raises `RateLimitError`. 429 is never
  retried.
- `BlockedError` for a host's HTML 403; `BISError` for other error answers.
  "No data" answers are empty frames.
- Incremental CSV updates (long or tidy) that re-fetch a look-back window
  (`lookback_days`, 730 by default) and upsert.
- python-fire CLI (`bis-api`) with `dataflows`, `dimensions`, `codes`,
  `build-key`, `availability`, `last-updated`, `bulk`, `data` and
  `update-csv`.
- No response cache: nothing is stored on disk unless exported.
- Shared plumbing from [wrapkit](https://github.com/hmorao95/wrapkit) v0.3.1.
- Network-mocked test suite on trimmed BIS answers, one opt-in live test,
  Sphinx docs.
- Requires Python 3.12 or later (3.10 reached end of life in October 2026);
  the lock carries soupsieve 4.x (security fixes).

### Changed

- This is the first release on PyPI. Publishing a GitHub release now uploads
  the package to PyPI as `pybis-client` (`publish.yml`, Trusted Publishing,
  only for a published release, from its tag, with no manual trigger). The
  docs are published to <https://hmorao95.github.io/pybis-client/> from
  `main` (`docs.yml`), instead of only being built in CI. CI runs the tests
  on Python 3.12 and 3.13 (the classifiers claim both) and spell-checks
  `docs/` too (`ci.yml`). The README and docs install from PyPI with
  `pip install pybis-client` (or `uv add pybis-client`).
- Require wrapkit 0.11 (`wrapkit>=0.11,<0.12`). Every answer the client receives is now recorded with its time and hashes, the client can record and replay snapshots, and files written through `wrapkit.io.write_frame` are now the same bytes on every run and OS (CSV with `\n` line endings).
- Every import carries a comment on what the module uses it for, and every
  docstring summary starts with "This module", "This class", "This method" or
  "This function".
- The bulk host's budget is declared as an entry of wrapkit 0.9's
  `rate_limits` table (`https://data.bis.org/`, chosen by each request's URL)
  instead of a throttle built in the constructor and passed to each bulk
  request. Its limit, its throttle key (`data.bis.org`, shared by every
  client in the process) and the caller's slower `requests_per_second` are
  unchanged; the throttle is now built on the first bulk request.
- Require wrapkit 0.9 (`wrapkit>=0.9,<0.10`).
- Require wrapkit 0.8 (`wrapkit>=0.8,<0.9`).
- `BIS` is built on wrapkit's `BaseClient` (`wrapkit.client`), which now
  provides the session handling, the User-Agent, the timeout, the retries and
  the API's throttle; the bulk host keeps its own throttle, passed per
  request. The BIS's error handling is the `_check` hook (an HTML 403 is
  `BlockedError`, a 404 is read by each caller as before). No cache folder is
  passed, so nothing is stored on disk. The constructor, methods, return
  values, exceptions and their messages, the limits, `repr` and the CLI are
  unchanged. Small differences:
  - `BIS` can be used as a context manager and has `close()`, which closes a
    session the client created; `session` is now a read-only property, and
    the client gains `base_url`, `user_agent` and `retries` attributes;
  - a caller's session that still has requests' stock User-Agent
    (`python-requests/...`) now sends the client's instead; a session with
    its own User-Agent keeps it, as before;
  - the User-Agent names the installed version (`pybis-client/0.1.0`, was
    `pybis-client/0.1`);
  - the HEAD request of `last_updated` is retried after a 5xx answer or a
    dropped connection, like every other request (it was sent once);
  - a bulk download is logged at DEBUG as `GET <file>` before it is sent;
  - a connection error is re-raised as the same `requests` exception type,
    without the original chained to it.
- Require wrapkit 0.7 (`wrapkit>=0.7,<0.8`).
- Require wrapkit 0.6 (`wrapkit>=0.6,<0.7`), whose `write_frame`
  refuses Excel output to a `.xls` name instead of writing an `.xlsx`
  workbook under it.
- Code moved to the standard wrapper layout: `core.py` is split into `client.py` (`BIS` and the limit), `exceptions.py` (`BISError`, `BlockedError`), `keys.py` (dataflows, `KeySpec`, `build_key`), `periods.py` (`parse_period`), `structure.py` (structure messages, `Availability`), `frames.py` (the long, wide and tidy shapes), `incremental.py` (`update_csv` helpers) and `cli.py` (the Fire CLI). The console script now targets `pybis.cli:cli`, and `pybis.__version__` gives the version. Public imports from `pybis` and the `pybis-client` command are unchanged.
- Renamed to `pybis-client` (was `bis-api`): the PyPI distribution and the repository (and the console command, where it carried the old name). The import package is unchanged.
- wrapkit now comes from PyPI.
- Maintenance: pre-commit hooks are pinned to commit SHAs and also check
  `pyproject.toml`, `uv.lock` and the GitHub workflows; `.editorconfig`, a
  pull-request template and "Writing for human readers" and "Code review"
  sections in `AGENTS.md` are added. No change to the package.

### Security

- GitHub Actions are pinned to commit SHAs, checkouts no longer keep the
  token, workflows get a read-only token by default (the Pages deploy job
  alone can write), and Dependabot waits seven days before proposing a
  new release.
- wrapkit is now required at `>=0.5,<0.6` (was `>=0.4,<0.5`, locked at
  0.4.0) for its security fixes. Excel output (`to_excel`, `--out` with
  an `.xlsx` file) stores API text that starts with `=`, in cells and
  column names, as text instead of a live formula that ran when the file
  was opened. A CLI error outside the expected ones prints its traceback
  masked like the log and exits 1, instead of reaching Python's own
  handler.

[Unreleased]: https://github.com/hmorao95/pybis-client/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/hmorao95/pybis-client/releases/tag/v0.1.0

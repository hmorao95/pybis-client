# Agent guide

Instructions for AI coding agents working in this repository. Human contributors
may find it useful too.

## What this is

`pybis-client` is a small, typed Python wrapper for the statistics API of the Bank
for International Settlements (BIS), the SDMX 2.1 REST web service behind the
BIS Data Portal (`https://stats.bis.org/api/v1`), plus the Data Portal's
bulk files (`https://data.bis.org/static/bulk`). The import package is
`pybis`. It mirrors the design of
[`abs-api`](https://github.com/hmorao95/abs-api) and
[`oecd-api`](https://github.com/hmorao95/oecd-api) (other SDMX wrappers):
one client class (`BIS`), typed pandas DataFrames with an opt-in tidy shape
and polars output, CSV/Excel/Parquet/JSON export, incremental CSV updates and
a python-fire CLI. There is no response cache.

Layout:

- `src/pybis/`: the package.
  - `__init__.py` re-exports the public names and defines `__version__`.
  - `client.py`: the `BIS` client, a subclass of wrapkit's `BaseClient`
    (which brings the session, `close` and `with`, the User-Agent, the
    timeout, the retries and the throttles), with the BIS's own parts
    declared as settings and hooks (`_check`, `_announce`), the bulk host's
    entry in `rate_limits`, the limit and the HTTP helpers; the only module
    that makes HTTP requests.
  - `exceptions.py`: `BISError`, `BlockedError` (and wrapkit's
    `RateLimitError`, re-exported).
  - `keys.py`: dataflow references, `KeySpec` and `build_key`.
  - `periods.py`: period labels (`parse_period`) and bounds.
  - `structure.py`: SDMX-JSON structure messages, `Availability`, code checks.
  - `frames.py`: SDMX-CSV answers into the long, wide and tidy shapes.
  - `incremental.py`: the look-back window and upsert of `update_csv`.
  - `cli.py`: the Fire CLI, `main()` and `cli()`, the console-script entry
    point (`pybis-client = "pybis.cli:cli"`).
  - `__main__.py` enables `python -m pybis`.
  `client` may import the helper modules, never `cli`.
- `tests/`: network-mocked pytest suite, one `test_<module>.py` per module,
  shared fakes in `tests/fakes.py` and fixtures in `tests/conftest.py`; the
  one test marked `live` is in `test_live.py`.
  `tests/fixtures/` holds small BIS answers, trimmed, and two adapted files
  (see its `NOTICE.md`; BIS statistics may be reproduced with the BIS cited
  as the source).
- `docs/`: Sphinx site (the Docs workflow builds it on every push and pull
  request; the site deploys to GitHub Pages,
  https://hmorao95.github.io/pybis-client/, from `main`).
- `outputs/`: default destination for CLI extracts (contents gitignored).

Shared plumbing comes from [`wrapkit`](https://github.com/hmorao95/wrapkit),
a PyPI dependency (`wrapkit>=0.11,<0.12`): the client base class
(`wrapkit.client.BaseClient`); the package logger and CLI log handlers;
retries, the throttle and the User-Agent; the tidy frame and
polars conversion; the incremental helpers; the file writer, the Fire
helpers and the `main()` runner. Fix shared bugs there, release it to PyPI, then
bump the requirement here.

What stays here: the period-label parser, dataflow-reference and key
handling, the SDMX-JSON structure and constraint parsers, the SDMX-CSV 2.0
reader (`_columns`, `_spread_attributes`, `_typed`), the wide and tidy
reshapes and unit label, the look-back update, the bulk downloads, the BIS
error handling and the CLI.

## Setup

```bash
uv sync
uv run pybis-client --help
```

No API key is needed, and the test suite needs no network.

## Quality gate (must pass before every commit)

CI runs exactly these; run them locally first:

```bash
uv run ruff check .
uv run ruff format --check .
uv run codespell src tests docs README.md CHANGELOG.md
uv run deptry src
uv run interrogate -c pyproject.toml src tests         # docstring coverage >= 95%
uv run mypy                                             # strict
uv run ty check
uv run pytest                                           # also checks pyproject == CITATION == README
uv run --group docs sphinx-build -W --keep-going -b html docs docs/_build/html
```

`uv run pytest` also enforces test coverage >= 95% (`fail_under` in
`[tool.coverage.report]`). CI runs the checks and the docs build on Python
3.12, and the tests on Python 3.12 and 3.13. The docs build (warnings are
errors) runs in `.github/workflows/docs.yml`; the site deploys to GitHub Pages
(https://hmorao95.github.io/pybis-client/) from `main`.

`uv run pytest -m live` runs one smoke test against the real API (one
request); CI does not.

`uvx pre-commit run --all-files` runs the hooks in `.pre-commit-config.yaml`
(install them once with `uvx pre-commit install`). Besides ruff, codespell,
mypy and ty, they validate `pyproject.toml` (validate-pyproject), check that
`uv.lock` matches it (uv-lock) and check the workflows (zizmor, actionlint,
check-github-workflows). mypy and ty run through `uv run` at the locked
versions; every other hook is pinned to a commit SHA. Update them with
`uvx pre-commit autoupdate --freeze`, then set ruff and codespell back to the
versions in `uv.lock` if it moved them past those.

Do not weaken the gate to make it pass. Fix the code, or if a rule is genuinely
wrong for a case, add a narrowly-scoped ignore with a comment explaining why.

`.python-version` pins the local environment to Python 3.12, the minimum
supported version. CI runs the checks there by setting `UV_PYTHON` for the job.

## The API, as found

Checked live on 5 December 2026 with about thirty small, sequential
requests. The docs (`https://stats.bis.org/api-doc/v1/`, `/v2/`) are rendered
by JavaScript; the endpoints below were confirmed live. The server is
Fusion Registry ("FusionEdgeServer"); it states compliance with the SDMX
RESTful 2.1.0 specification.

### Limits and terms

- **No published request rate.** The terms (`https://data.bis.org/help/legal`,
  read 2026-12-05) reserve the right to limit or suspend any IP address's
  access to the APIs without notice.
- `BIS_LIMIT = RateLimit(requests_per_second=1)`, a conservative choice
  (wrapkit README rule for providers without a published number), with one
  throttle key per host: `stats.bis.org` (API) and `data.bis.org` (bulk
  files, HEAD for `last_updated`). Keep every request behind them, and keep
  live exploration to a handful of requests.
- 5xx answers are retried (`max_retries=2`); 429 never.
- An HTML 403 (the Data Portal's CDN can challenge clients; its CSP names
  Cloudflare Turnstile) is `BlockedError`. Not seen on the API.
- No API key.
- Data: use unrestricted provided the BIS is cited when reproduced; no extra
  charge for including them in a commercial product; see the README.

### Endpoints (v1, `https://stats.bis.org/api/v1`)

- **Dataflow list:** `dataflow/BIS/all/latest?detail=allstubs`, Accept
  `application/vnd.sdmx.structure+json` (SDMX-JSON 1.0): 29 dataflows,
  including `BIS_REL_CAL` (the release calendar, no bulk file). Every
  dataflow belongs to `BIS`.
- **Structure:** `dataflow/BIS/{id}/latest?references=descendants` (DSD,
  concept scheme `STANDALONE_CONCEPT_SCHEME`, code lists; 34 kB gzipped for
  `WS_CBPOL`, about 590 kB raw because code lists such as `CL_BIS_UNIT`
  (1,105 codes) and `CL_BIS_GL_REF_AREA` (239) are shared).
  `references=all` adds provision agreements and predefined queries. No
  content constraints come with the structure.
- **Codes with data:** `availableconstraint/BIS,{id}/{key|all}`: a
  `contentConstraints` entry of type `actual` with a `series_count`
  annotation and `cubeRegions[0].keyValues` (plain string values). No
  observation count, time range or update time. The v2 path
  `/api/v2/availability/dataflow/BIS/{id}/~/{key}` answers the same.
- **Data:** `data/BIS,{id}[,{version}]/{key}`; `all` for everything. The
  `format` parameter is ignored (always a BIS CSV without labels); the
  client asks by Accept header for SDMX-CSV 2.0:
  `application/vnd.sdmx.data+csv;version=2.0.0;labels=name` (with labels)
  or without `;labels=name` (codes only).
  - Header: `STRUCTURE,STRUCTURE_ID,[STRUCTURE_NAME,]ACTION`, then the
    components. With labels, only **coded** components are followed by a
    label column, headed by the concept name ("Reference area"); free-text
    attributes (`COMPILATION`, `TITLE`) are not. Where a concept is named
    after its id the header repeats it (`CATEGORY,CATEGORY` in
    `BIS_REL_CAL`). `_columns` treats a cell as a label column when it
    follows a component and either is not an upper-case identifier or
    repeats the id. No concept name in `STANDALONE_CONCEPT_SCHEME` is an
    upper-case identifier (checked); if one ever is, that column would be
    read as a component.
  - Attributes attached to part of the key (EER's `UNIT_MEASURE`, not
    attached to `FREQ`) come as extra rows with empty `FREQ`, `TIME_PERIOD`
    and `OBS_VALUE`; `_spread_attributes` fills them into the matching
    observations and drops the rows.
  - `WS_SPP` (property prices) has a dimension called `VALUE`, nominal or
    real (seen in the header of its bulk file, 25 December 2026). The tidy
    shape has a `value` of its own, so `_to_tidy` calls the dimension
    `dim_value`.
  - `A.GB.628` in `WS_LONG_CPI` begins in 1661, before nanosecond dates do
    (`_days`).
  - An index can move to another base year under the same key where
    `UNIT_MEASURE` is an attribute: the effective exchange rates went from
    `Index, 2010 = 100` to `Index, 2020 = 100` with the release of 19 January
    2023 (dated by ALFRED's record of the releases).
  - `startPeriod`, `endPeriod`, `firstNObservations` and
    `lastNObservations` work. A key with too many parts was answered with
    data (the extra part ignored), so the client does not count parts.
  - Not checked: whether a period that began before the day of `startPeriod`
    is left out (the ECB's service leaves out the year 2023 for 2 January
    2023). `_lookback_start` goes back by calendar years, so that it does not
    matter.
- **Bulk files:** `https://data.bis.org/static/bulk/{id}_{fmt}.zip`, with
  `fmt` in `csv_flat`, `csv_col`, `csv_row`, `sdmx-compact-2.1`,
  `sdmx-generic-2.1`, `sdmx_edi` (listed on
  `https://data.bis.org/bulkdownload`; `csv_row` and `sdmx_edi` missing for
  some dataflows). `Last-Modified` (e.g. `Wed, 02 Dec 2026 09:48:42 GMT`)
  is the release time; `last_updated` uses a HEAD on `{id}_csv_col.zip`.

### Errors (SDMX-ML bodies)

- **404 `No data for data query against the dataflow: ...`** (code 100):
  nothing matches the key. Empty frame.
- **404 `No Dataflow exists for query : ...`**: unknown dataflow.
- **429:** not seen. Never retried.

## Conventions

- **Docstrings**: Google style with typed `Args:` / `Returns:` / `Raises:`;
  `interrogate` and the ruff `D`/`DOC` rules enforce this.
- **Typing**: `mypy --strict` and `ty` must pass; annotate everything.
- **Exceptions**: assign the message to a `msg` variable, then `raise` (ruff
  `EM`). Service errors are `BISError` (a `RuntimeError`).
- **HTTP**: every API request goes through `BIS._request`; every bulk-host
  request through `BIS._bulk_get` or `BIS._bulk_head`. All three call
  `BaseClient._send`, which waits on the throttle its URL picks (the bulk
  host's is its `rate_limits` entry, `https://data.bis.org/`, key
  `data.bis.org`; every other URL the API's, key `stats.bis.org`), retries
  (`_RETRY_POLICY`: 5xx and dropped connections, never 429, HEAD included)
  and runs `BIS._check`: an HTML 403 is
  `BlockedError`, any other error but a 404 is `BISError`. Each caller reads
  its own 404: "no data" (`missing_ok`), an unknown dataflow, a missing bulk
  file. `_request` decodes the body itself (UTF-8, no byte-order mark;
  `response_encoding = None`). The base class adds the User-Agent only when
  the session has none or requests' stock one (`force_user_agent = False`), so
  a caller's session keeps its own; the client's own session carries it.
  `_announce` logs `HEAD <file>` for a HEAD. No `cache_dir` is passed, so
  `BaseClient`'s cache stays off. Tests mock `_request` (or put a fake
  session underneath); never hit the network in the default test run.
- **No caching**: never store API answers on disk; do not add a response
  cache. The only memos are in-memory, per client: the dataflow list, the
  structures and the codes with data. Bulk files go to memory or to the
  caller's path, never anywhere else.
- **Imports**: this package never imports fire directly; wrapkit's CLI helpers
  import it lazily.

## Tests

- Feed the fake service in `tests/fakes.py` (`FakeBis.request`, which
  routes paths to fixtures and treats unknown data paths as "no data"; it
  ignores `startPeriod`, so assert on the parameters sent) by monkeypatching
  `BIS._request` (the `client` fixture), or pass a `FakeSession` (which
  answers `get`, and `request` for the HEAD).
- `tests/conftest.py` loads `wrapkit.testing` (`pytest_plugins`); its autouse
  `sleeps` fixture turns on `wrapkit_sleeps` (sleeps recorded, not slept; the
  clock moves only by them) and `wrapkit_fresh_throttles` (fresh throttle
  state), so the spacing costs nothing in tests; `cli_logger_fixture` undoes
  any CLI logging setup after each test.
- New fixtures: keep them small, credit the BIS and list them in
  `tests/fixtures/NOTICE.md`, saying whether they were trimmed or adapted.
- CLI tests drive fire directly: `fire.Fire(cli._Cli, command=[...])`; they
  patch `pybis.cli.BIS`.
- Add tests for every new behavior; keep coverage healthy.

## Citation and data terms

Keep `CITATION.cff` and the README citation in step with each release (the
author e-mail is the GitHub no-reply address), and keep the README "Data and
terms" section true: the MIT License covers the code only, the BIS's terms of
permitted use and the credit line are stated, and nothing that the BIS's terms
forbid redistributing is committed or shipped in the package.

## Writing for human readers

- Code comments, docstrings, docs, changelog entries, commit messages and PR
  descriptions are read later by someone who was not in the session that
  produced them. Write them for that reader.
- Base public text on the final code and on facts you checked. Lead with the
  behaviour a user sees, or the problem being fixed, then the implementation.
  Spell functions, files and parameters exactly as the code does.
- Leave out discarded approaches, intermediate edits, the tools and local
  commands used, branch or draft status and the session's history, unless the
  reader needs them to follow the change.
- A PR description says what changed and why. It does not list the checks CI
  runs; it does mention what CI cannot show, such as a run against the live
  API or a decision about the source's data terms.
- Keep existing comments that are still useful; change them only when the
  change makes them wrong.
- Before finishing, reread each text you changed as a reader without the
  session's context.

## Code review

- Review thoroughly: report bugs, regressions, missing or weak tests, unclear
  code, needless complexity and departures from this guide.
- Number the findings and order them from most to least severe. Cite the file
  and line for each, and say whether it blocks the merge.
- Review the change itself: leave pre-existing problems in code it does not
  touch out of it, and do not hold human authors to rules meant only for
  agents (committing as the repo owner, for example).

## Git and releases

- Work on a branch (`feature/…`, `fix/…`, `chore/…`), open a PR, and squash-merge
  once CI is green.
- **Commit as the repo owner.** Do not skip hooks or bypass signing.
- **Releasing** (SemVer):
  1. Move the `[Unreleased]` changelog items under a new version.
  2. Bump the version in `pyproject.toml`, `src/pybis/__init__.py`,
     `CITATION.cff`, the README citation and `uv.lock` (`uv lock`).
  3. Commit, push and wait for CI.
  4. Run `git tag -a vX.Y.Z` and `gh release create vX.Y.Z`.
- A published GitHub release publishes to PyPI as `pybis-client`:
  `.github/workflows/publish.yml` (uv build + `uv publish` via PyPI Trusted
  Publishing, no token) runs on `release: published`, from the release tag, and
  first checks that the tag, `pyproject`, `CITATION` and `__version__` versions
  agree. It needs the `pypi` environment and the PyPI trusted publisher.

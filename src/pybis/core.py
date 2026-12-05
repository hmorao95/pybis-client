"""
Client and helpers for the Bank for International Settlements (BIS) statistics API.

The BIS publishes its statistics (central bank policy rates, effective and
bilateral exchange rates, credit to the non-financial sector, credit-to-GDP
gaps, debt service ratios, property prices, consumer prices, banking,
debt securities and derivatives statistics) through the BIS Data Portal
(https://data.bis.org). Its statistics API is an SDMX 2.1 REST web service at
``https://stats.bis.org/api/v1``. Data are grouped in dataflows owned by the
agency ``BIS`` (``WS_CBPOL`` holds the policy rates), each series is
addressed by a dot-separated key with one code per dimension of the
dataflow's data structure (``M.US`` is the monthly US policy rate), and
structure queries describe the dimensions and their code lists. No key is
needed. The Data Portal also offers each dataflow as a bulk zip file.

This module hides that behind a small, typed client. :class:`BIS`:

  * lists the dataflows (:meth:`~BIS.dataflows`), a dataflow's dimensions
    (:meth:`~BIS.dimensions`) and the codes of a dimension or attribute
    (:meth:`~BIS.codes`), by default only the codes that have data,
  * builds series keys from a mapping of dimension values
    (:meth:`~BIS.build_key`), checking every code,
  * fetches data into a typed long DataFrame, one row per series and
    observation with every code's label and every attribute
    (:meth:`~BIS.data`), or a wide one (``wide=True``), or the tidy long
    shape shared with the other wrappers (``tidy=True``),
  * tells what a dataflow or a key holds (:meth:`~BIS.availability`) and
    when the Data Portal last rebuilt a dataflow's bulk file
    (:meth:`~BIS.last_updated`),
  * downloads the bulk files into memory or to a path of your choice
    (:meth:`~BIS.bulk`),
  * writes CSV/Excel/Parquet/JSON and keeps a CSV current by re-fetching a
    look-back window and upserting (:meth:`~BIS.update_csv`),
  * keeps to one request a second per host and stores nothing on disk
    unless you export it.

The module also defines a small :class:`_Cli` facade that `python-fire
<https://github.com/google/python-fire>`_ turns into a command-line interface.

Data source (no API key needed):
    https://data.bis.org/

Example:
    >>> from pybis import BIS
    >>> bis = BIS()
    >>> bis.data("WS_CBPOL", "M.US+GB", start="2024-01")
    >>> bis.data("WS_CBPOL", {"freq": "M", "ref_area": ["US", "GB"]}, last_n=3)
    >>> bis.bulk("WS_CBPOL", "csv_col", path="cbpol.zip")

Command line:
    bis-api dataflows --search "exchange"
    bis-api data WS_CBPOL M.US+GB --start 2024-01 --out policy.csv
    bis-api update-csv policy.csv WS_CBPOL M.US+GB --tidy
"""

from __future__ import annotations

import datetime as dt  # Period bounds and update times.
import email.utils  # Parses the Last-Modified header.
import io  # Reads CSV answers from text.
import json  # Structure messages are SDMX-JSON.
import math  # Tells NaN cells apart.
import numbers  # Accepts numpy integers where ints are.
import re  # Validates keys, flows and period labels.
from collections.abc import Iterable, Mapping, Sequence  # Keys and code lists.
from itertools import starmap  # Pairs each unit with its multiplier.
from pathlib import Path  # Cross-platform paths for the outputs.
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, Union, overload

import pandas as pd  # The tabular data type returned throughout.
import requests  # HTTP client for the BIS web services.

# Shared plumbing of the wrappers (logging, retries, frames, CLI).
from wrapkit.cli import as_text, resolve_out, run, set_parse_fns
from wrapkit.frames import as_polars as _to_polars
from wrapkit.frames import empty_tidy, tidy_frame
from wrapkit.http import (
    RateLimit,
    RateLimitError,
    RetryPolicy,
    Throttle,
    get_with_retries,
    user_agent,
)
from wrapkit.incremental import read_existing, select_new, upsert
from wrapkit.io import write_frame
from wrapkit.log import configure_logging, loggable, package_logger

if TYPE_CHECKING:
    # Imported only for type checking; these names are used purely in annotations.
    from collections.abc import Callable

    import polars as pl
    from wrapkit.io import FrameFormat

# Only the public surface is exported; helpers and the CLI facade stay private.
__all__ = [
    "BASE_URL",
    "BIS",
    "BIS_LIMIT",
    "BULK_FORMATS",
    "BULK_URL",
    "Availability",
    "BISError",
    "BlockedError",
    "KeySpec",
    "RateLimitError",
    "build_key",
    "main",
    "parse_period",
]

# Package name, also the logger name.
_PACKAGE = "pybis"

# Distribution name, for the polars install hint.
_DIST = "bis-api"

#: Root of the BIS statistics API (SDMX 2.1 REST).
BASE_URL = "https://stats.bis.org/api/v1"

#: Folder of the BIS Data Portal's bulk download files.
BULK_URL = "https://data.bis.org/static/bulk"

#: The bulk file formats the Data Portal offers (not every dataflow has all
#: of them; ``csv_flat`` and ``csv_col`` exist for every dataflow).
BULK_FORMATS = (
    "csv_flat",
    "csv_col",
    "csv_row",
    "sdmx-compact-2.1",
    "sdmx-generic-2.1",
    "sdmx_edi",
)

#: The request limit this client keeps to, on each host. The BIS publishes
#: no request rate; its terms reserve the right to limit or suspend any IP
#: address's access to the APIs without notice, so the client picks a
#: conservative one request a second. Every client in the process shares it.
BIS_LIMIT = RateLimit(
    requests_per_second=1,
    source=(
        "no published limit; data.bis.org/help/legal reserves the right to "
        "limit IP access (read 2026-12-05); conservative choice"
    ),
)

# Throttle keys: one request budget per host, shared by every client in the
# process. The API and the bulk files are served by different hosts.
_API_HOST = "stats.bis.org"
_BULK_HOST = "data.bis.org"

# The agency that owns every BIS dataflow.
_AGENCY = "BIS"

# Accept header of structure queries (SDMX-JSON).
_STRUCTURE_JSON = "application/vnd.sdmx.structure+json"

# Accept headers of data queries: SDMX-CSV 2.0, with or without the labels
# of coded components. The API ignores the ``format`` parameter.
_CSV = "application/vnd.sdmx.data+csv;version=2.0.0"
_CSV_LABELS = f"{_CSV};labels=name"

# User-Agent naming this project.
_USER_AGENT = user_agent("bis-api", "0.1", "https://github.com/hmorao95/bis-api")

#: What a series key argument accepts: a key string (``M.US+GB``; empty
#: parts are wildcards, ``+`` joins alternatives), a mapping of dimension ids
#: to a code, a list of codes or ``None`` (wildcard), or ``None`` for every
#: series of the dataflow. ``Union`` keeps it valid at runtime on Python 3.10.
KeySpec = Union[str, Mapping[str, Union[str, Sequence[str], None]], None]  # ruff: ignore[non-pep604-annotation-union]

# The columns the long frame always has besides the dimensions and attributes.
_KEY = "key"
_PERIOD = "time_period"
_DATE = "date"
_VALUE = "obs_value"

# Suffix of the label column next to each code column.
_LABEL = "_label"

# The leading columns of an SDMX-CSV 2.0 answer, before the components.
_LEAD = ("STRUCTURE", "STRUCTURE_ID", "STRUCTURE_NAME", "ACTION")

# A component id in an SDMX-CSV header (label columns carry concept names).
_COMPONENT = re.compile(r"^[A-Z][A-Z0-9_]*$")

# The tidy shape's compared columns.
_TIDY_VALUES = ("value", "unit")

# Days re-fetched before the earliest last stored date on an update. BIS
# quarterly statistics (credit, property prices, banking) are revised at
# later releases; two years covers most revisions.
_LOOKBACK_DAYS = 730

# A dataflow reference: ``ID``, ``AGENCY,ID`` or ``AGENCY,ID,VERSION``.
_ID = r"[A-Za-z0-9_@$\-]+(?:\.[A-Za-z0-9_@$\-]+)*"
_FLOW = re.compile(rf"^(?:({_ID}),)?({_ID})(?:,([0-9][0-9.]*|latest)?)?$")

# A series key: codes, ``+`` alternatives and dots between dimensions.
_KEY_TEXT = re.compile(r"^[A-Za-z0-9_@$\-+.]*$")

# An SDMX URN: ``...=AGENCY:ID(VERSION)``, then ``.ITEM`` for a concept.
_URN = re.compile(r"=([^:=]+):([^(]+)\(([^)]*)\)(?:\.(.+))?$")

# The message of an SDMX-ML error answer.
_XML_TEXT = re.compile(r"<(?:\w+:)?Text[^>]*>(.*?)</(?:\w+:)?Text>", re.DOTALL)

# Period labels, by frequency.
_YEAR = re.compile(r"^(\d{4})(?:-A1)?$")
_HALF = re.compile(r"^(\d{4})-S([12])$")
_QUARTER = re.compile(r"^(\d{4})-Q([1-4])$")
_MONTH = re.compile(r"^(\d{4})-M?(0[1-9]|1[0-2])$")
_WEEK = re.compile(r"^(\d{4})-W(\d{2})$")
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# Each label pattern with the first day of its period.
_PERIODS: tuple[tuple[re.Pattern[str], Callable[[re.Match[str]], dt.date]], ...] = (
    (_YEAR, lambda m: dt.date(int(m[1]), 1, 1)),
    (_HALF, lambda m: dt.date(int(m[1]), 6 * int(m[2]) - 5, 1)),
    (_QUARTER, lambda m: dt.date(int(m[1]), 3 * int(m[2]) - 2, 1)),
    (_MONTH, lambda m: dt.date(int(m[1]), int(m[2]), 1)),
    (_WEEK, lambda m: dt.date.fromisocalendar(int(m[1]), int(m[2]), 1)),
    (_DAY, lambda m: dt.date.fromisoformat(m[0])),
)

# Each label pattern with the length of its period.
_LENGTHS: tuple[tuple[re.Pattern[str], pd.DateOffset], ...] = (
    (_YEAR, pd.DateOffset(years=1)),
    (_HALF, pd.DateOffset(months=6)),
    (_QUARTER, pd.DateOffset(months=3)),
    (_MONTH, pd.DateOffset(months=1)),
    (_WEEK, pd.DateOffset(days=7)),
    (_DAY, pd.DateOffset(days=1)),
)

# The start of the message of a 404 that means "the query matched nothing".
_NO_DATA = "No data"

# The words for common UNIT_MULT powers of ten.
_MULTIPLIERS = {
    "1": "tens",
    "2": "hundreds",
    "3": "thousands",
    "6": "millions",
    "9": "billions",
    "12": "trillions",
    "-2": "hundredths",
    "-3": "thousandths",
}

# Columns the CLI prints for the long shape, when present.
_MAIN_COLUMNS = (
    _KEY,
    _PERIOD,
    _VALUE,
    "obs_status",
    "unit_measure",
    "unit_measure_label",
    "unit_mult",
)

# The package logger. As a library it only emits records; the NullHandler keeps
# them silent until an application (or the CLI) attaches a handler.
_log = package_logger(_PACKAGE)

# Marks the handlers the CLI installs, so reconfiguring replaces them.
_CLI_HANDLER_FLAG = "_pybis_cli_handler"


class BISError(RuntimeError):
    """The BIS service answered with an error."""


class BlockedError(BISError):
    """
    A BIS host refused the request with an HTML page (HTTP 403).

    The Data Portal sits behind a content-delivery network that can
    challenge automated clients, and the BIS reserves the right to limit or
    suspend an IP address's access to its APIs without notice.
    """


# --------------------------------------------------------------------------- #
# Periods
# --------------------------------------------------------------------------- #
def _period_start(label: object) -> pd.Timestamp | None:
    """
    Return the first day of a period label, or ``None`` if it is not one.

    Args:
        label (object): A label such as ``2024``, ``2024-S2``, ``2024-Q3``,
            ``2024-07``, ``2024-M07``, ``2024-W27`` or ``2024-07-01``.

    Returns:
        pd.Timestamp | None: The period's first day (a week starts on its ISO
        Monday), or ``None``.
    """
    text = str(label).strip().upper()
    for pattern, first_day in _PERIODS:
        if m := pattern.match(text):
            try:
                return pd.Timestamp(first_day(m))
            except ValueError:  # week 53 of a 52-week year, 2024-02-30
                return None
    return None


def parse_period(label: str) -> pd.Timestamp:
    """
    Turn an SDMX period label into the first day of the period.

    The labels follow the frequency: ``2024`` (annual), ``2024-S1``
    (half-year), ``2024-Q2`` (quarter), ``2024-06`` or ``2024-M06`` (month),
    ``2024-W23`` (ISO week, which starts on Monday) and ``2024-06-03`` (day).

    Args:
        label (str): The label.

    Returns:
        pd.Timestamp: The period start.

    Raises:
        ValueError: If ``label`` is not a period label.
    """
    start = _period_start(label)
    if start is None:
        msg = (
            f"Cannot parse period {label!r}; use 2024, 2024-S1, 2024-Q2, "
            "2024-06, 2024-W23 or 2024-06-03."
        )
        raise ValueError(msg)
    return start


def _period_after(label: str) -> pd.Timestamp:
    """
    Return the first day after the period of a label.

    An end bound covers its whole period: ``end="2024"`` runs to the end of
    2024, so the day after is 2025-01-01.

    Args:
        label (str): A period label, already checked (see :func:`_bound`).

    Returns:
        pd.Timestamp: The first day of the next period.
    """
    start = parse_period(label)
    text = label.strip().upper()
    length = next(step for pattern, step in _LENGTHS if pattern.match(text))
    return start + length


def _bound(value: str | dt.date | None, name: str) -> str | None:
    """
    Check a ``start``/``end`` argument and return it as the service expects it.

    Args:
        value (str | dt.date | None): A period label or a date.
        name (str): The argument name, for the error message.

    Returns:
        str | None: The label (dates in ISO form), or ``None``.

    Raises:
        ValueError: If the value is not a period label.
    """
    if value is None:
        return None
    if isinstance(value, dt.date):
        day = value.date() if isinstance(value, dt.datetime) else value
        return day.isoformat()
    label = str(value).strip().upper()
    if _period_start(label) is None:
        msg = (
            f"{name}={value!r} is not a period; use 2024, 2024-S1, 2024-Q2, "
            "2024-06, 2024-W23 or 2024-06-03."
        )
        raise ValueError(msg)
    return label


# --------------------------------------------------------------------------- #
# Dataflows and keys
# --------------------------------------------------------------------------- #
class _Flow(NamedTuple):
    """A dataflow reference: agency, id and version (if pinned)."""

    agency: str
    id: str
    version: str | None

    def structure_path(self) -> str:
        """
        Return the dataflow's path in a structure query.

        Returns:
            str: ``AGENCY/ID/VERSION``, ``latest`` when not pinned.
        """
        return f"{self.agency}/{self.id}/{self.version or 'latest'}"

    def text(self) -> str:
        """
        Return the reference as a data query (and a user) writes it.

        Returns:
            str: ``AGENCY,ID``, with ``,VERSION`` when pinned.
        """
        head = f"{self.agency},{self.id}"
        return f"{head},{self.version}" if self.version else head


def _flow(flow: str) -> _Flow:
    """
    Parse and check a dataflow reference.

    Args:
        flow (str): ``WS_CBPOL``, ``BIS,WS_CBPOL`` or ``BIS,WS_CBPOL,1.0``. A
            bare id belongs to the agency ``BIS``. Case is kept: the service
            matches identifiers exactly.

    Returns:
        _Flow: The parts.

    Raises:
        ValueError: If it is not a dataflow reference.
    """
    text = re.sub(r"\s+", "", str(flow))
    m = _FLOW.match(text)
    if not m:
        msg = (
            f"{flow!r} is not a dataflow reference; use the id (WS_CBPOL), "
            "BIS,ID or BIS,ID,VERSION (BIS,WS_CBPOL,1.0)."
        )
        raise ValueError(msg)
    version = m[3] if m[3] and m[3] != "latest" else None
    return _Flow(m[1] or _AGENCY, m[2], version)


def _codes_text(value: object) -> str:
    """
    Render one dimension's value in a key: a code, ``+`` alternatives or a wildcard.

    Args:
        value (object): A code (``"US"`` or ``"US+GB"``), several codes, or
            ``None`` for any. Any other scalar (such as an int) is one code.

    Returns:
        str: The key part (empty for a wildcard).
    """
    if value is None:
        return ""
    if isinstance(value, str) or not isinstance(value, Iterable):
        return str(value).strip()
    return "+".join(str(v).strip() for v in value if str(v).strip())


def build_key(dimensions: Sequence[str], values: Mapping[str, Any]) -> str:
    """
    Build a series key from dimension values, in the data structure's order.

    Dimension ids match ignoring case (``ref_area`` or ``REF_AREA``). A
    dimension left out, or given ``None`` or an empty list, is a wildcard.
    Codes are kept as given: the service matches them exactly.

    Args:
        dimensions (Sequence[str]): The dimension ids in key order (see
            :meth:`BIS.dimensions`).
        values (Mapping[str, Any]): Dimension id to a code, a ``+``-joined
            string of codes, a list of codes or ``None``.

    Returns:
        str: The key, such as ``M.US+GB``.

    Raises:
        ValueError: If a name is not one of the dimensions.
    """
    order = [d.upper() for d in dimensions]
    given = {str(k).strip().upper(): v for k, v in values.items()}
    if unknown := sorted(set(given) - set(order)):
        msg = (
            f"Unknown dimension(s) {', '.join(unknown)}; the key's dimensions "
            f"are {', '.join(order)}."
        )
        raise ValueError(msg)
    return ".".join(_codes_text(given.get(d)) for d in order)


def _key_text(key: str) -> str:
    """
    Normalise and check a key string.

    Args:
        key (str): Such as ``M.US``; ``all`` for every series.

    Returns:
        str: The key without blanks (``all`` for an empty one).

    Raises:
        ValueError: If it holds characters a key cannot have.
    """
    text = re.sub(r"\s+", "", str(key))
    if not text or text.lower() == "all":
        return "all"
    if not _KEY_TEXT.match(text):
        msg = f"{key!r} is not a series key (codes joined by dots, such as M.US)."
        raise ValueError(msg)
    return text


# --------------------------------------------------------------------------- #
# Structure messages (SDMX-JSON)
# --------------------------------------------------------------------------- #
class _Component(NamedTuple):
    """A dimension or attribute of a data structure."""

    id: str
    position: int | None
    codelist: tuple[str, str, str] | None  # (agency, id, version)
    concept: tuple[str, str]  # (scheme id, concept id)


class Availability(NamedTuple):
    """
    What a dataflow (or a key of it) holds, from an "actual" content constraint.

    Attributes:
        flow (str): The dataflow, ``BIS,ID``.
        series (int | None): The number of series (``None`` when the BIS
            does not say).
        codes (dict[str, tuple[str, ...]]): Each dimension's codes that have
            data.
    """

    flow: str
    series: int | None
    codes: dict[str, tuple[str, ...]]


class _Structure(NamedTuple):
    """The parts of a dataflow's structure message this package uses."""

    flow: _Flow
    name: str
    dimensions: tuple[_Component, ...]
    attributes: tuple[_Component, ...]
    concepts: dict[tuple[str, str], str]
    codelists: dict[tuple[str, str, str], dict[str, str]]


def _json(text: str) -> dict[str, Any]:
    """
    Parse a structure message and return its ``data`` part.

    Args:
        text (str): The SDMX-JSON document.

    Returns:
        dict[str, Any]: The message's ``data`` object (empty if missing).

    Raises:
        BISError: If the text is not an SDMX-JSON message.
    """
    try:
        message = json.loads(text)
    except ValueError as exc:
        msg = f"Unexpected answer from the BIS (not JSON): {text[:200]!r}"
        raise BISError(msg) from exc
    if not isinstance(message, dict):
        msg = (
            f"Unexpected answer from the BIS (not an SDMX-JSON message): {text[:200]!r}"
        )
        raise BISError(msg)
    data = message.get("data")
    return data if isinstance(data, dict) else {}


def _urn(urn: object) -> tuple[str, str, str, str]:
    """
    Split an SDMX URN.

    Args:
        urn (object): Such as ``urn:...Codelist=BIS:CL_FREQ(1.0)`` or
            ``urn:...Concept=BIS:STANDALONE_CONCEPT_SCHEME(1.0).FREQ``.

    Returns:
        tuple[str, str, str, str]: Agency, id, version and item (``""`` where
        absent; all empty for anything that is not a URN).
    """
    m = _URN.search(str(urn or ""))
    if not m:
        return "", "", "", ""
    return m[1], m[2], m[3], m[4] or ""


def _name(item: Mapping[str, Any]) -> str:
    """
    Return an item's English name (or its name, or its id).

    Args:
        item (Mapping[str, Any]): A dataflow, concept, codelist or code.

    Returns:
        str: The name.
    """
    names = item.get("names")
    if isinstance(names, Mapping) and names.get("en"):
        return str(names["en"]).strip()
    if item.get("name"):
        return str(item["name"]).strip()
    return str(item.get("id", ""))


def _parse_dataflows(text: str) -> pd.DataFrame:
    """
    Read the dataflow list.

    Args:
        text (str): A ``dataflow/BIS/all/latest`` structure message (stubs
            suffice).

    Returns:
        pd.DataFrame: Columns ``[agency, flow, version, name]``, sorted by
        agency and flow.
    """
    rows = [
        {
            "agency": str(flow.get("agencyID", "")),
            "flow": str(flow.get("id", "")),
            "version": str(flow.get("version", "")),
            "name": _name(flow),
        }
        for flow in _json(text).get("dataflows", [])
    ]
    frame = pd.DataFrame(rows, columns=["agency", "flow", "version", "name"])
    return frame.sort_values(["agency", "flow"]).reset_index(drop=True)


def _component(item: Mapping[str, Any]) -> _Component:
    """
    Read a dimension or attribute definition.

    Args:
        item (Mapping[str, Any]): A dimension or attribute object.

    Returns:
        _Component: Its id, key position, code list and concept.
    """
    cid = str(item.get("id", ""))
    representation = item.get("localRepresentation") or {}
    agency, list_id, version, _ = _urn(representation.get("enumeration"))
    _, scheme, _, concept = _urn(item.get("conceptIdentity"))
    position = item.get("position")
    return _Component(
        cid,
        int(position) if position is not None else None,
        (agency, list_id, version) if list_id else None,
        (scheme, concept or cid),
    )


def _availability(constraint: Mapping[str, Any]) -> Availability:
    """
    Read an "actual" content constraint.

    Args:
        constraint (Mapping[str, Any]): A content constraint of type actual.

    Returns:
        Availability: The series count and the codes with data.
    """
    attached = (constraint.get("constraintAttachment") or {}).get("dataflows") or [""]
    agency, flow_id, _, _ = _urn(attached[0])
    count = None
    for note in constraint.get("annotations", []):
        if note.get("id") == "series_count":
            title = str(note.get("title", "")).strip()
            count = int(title) if title.isdigit() else None
    codes: dict[str, tuple[str, ...]] = {}
    for region in constraint.get("cubeRegions", [])[:1]:
        for kv in region.get("keyValues", []):
            values = tuple(
                str(v.get("value", "") if isinstance(v, Mapping) else v).strip()
                for v in kv.get("values", [])
            )
            if values:
                codes[str(kv.get("id", ""))] = values
    return Availability(
        flow=f"{agency},{flow_id}" if flow_id else "",
        series=count,
        codes=codes,
    )


def _actual_constraint(data: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """
    Pick the "actual" content constraint of a structure message.

    Args:
        data (Mapping[str, Any]): A structure message's ``data`` object.

    Returns:
        Mapping[str, Any] | None: The first constraint of type (or role)
        actual, or ``None`` if there is none.
    """
    for key in ("contentConstraints", "dataConstraints"):
        for c in data.get(key, []):
            if str(c.get("type", c.get("role", ""))).lower() == "actual":
                found: Mapping[str, Any] = c
                return found
    return None


def _concepts(data: Mapping[str, Any]) -> dict[tuple[str, str], str]:
    """
    Read the concept names of a structure message.

    Args:
        data (Mapping[str, Any]): The message's ``data`` object.

    Returns:
        dict[tuple[str, str], str]: (scheme id, concept id) to its name.
    """
    return {
        (str(scheme.get("id", "")), str(c.get("id", ""))): _name(c)
        for scheme in data.get("conceptSchemes", [])
        for c in scheme.get("concepts", [])
    }


def _codelists(data: Mapping[str, Any]) -> dict[tuple[str, str, str], dict[str, str]]:
    """
    Read the code lists of a structure message.

    Args:
        data (Mapping[str, Any]): The message's ``data`` object.

    Returns:
        dict[tuple[str, str, str], dict[str, str]]: (agency, id, version) to
        each code's name.
    """
    return {
        (
            str(cl.get("agencyID", "")),
            str(cl.get("id", "")),
            str(cl.get("version", "")),
        ): {str(c.get("id", "")): _name(c) for c in cl.get("codes", [])}
        for cl in data.get("codelists", [])
    }


def _parse_structure(text: str, flow: _Flow) -> _Structure:
    """
    Read a dataflow's structure message (with ``references=descendants``).

    Code lists are keyed by agency, id and version, because one message can
    hold two versions of a list.

    Args:
        text (str): The structure message.
        flow (_Flow): The dataflow asked for.

    Returns:
        _Structure: The dataflow, dimensions in key order, attributes, concept
        names and code lists.

    Raises:
        BISError: If the message has no such dataflow or no data structure.
    """
    data = _json(text)
    flows = [
        d
        for d in data.get("dataflows", [])
        if d.get("id") == flow.id and d.get("agencyID", _AGENCY) == flow.agency
    ]
    if not flows:
        msg = f"The BIS sent no dataflow {flow.text()}."
        raise BISError(msg)
    dataflow = flows[0]
    _, dsd_id, dsd_version, _ = _urn(dataflow.get("structure"))
    dsds = data.get("dataStructures", [])
    wanted = [
        d for d in dsds if (d.get("id"), d.get("version")) == (dsd_id, dsd_version)
    ]
    candidates = wanted or dsds
    if not candidates:
        msg = f"The BIS sent no data structure for {flow.text()}."
        raise BISError(msg)
    parts = candidates[0].get("dataStructureComponents", {})
    dims = (parts.get("dimensionList") or {}).get("dimensions", [])
    attrs = (parts.get("attributeList") or {}).get("attributes", [])
    return _Structure(
        flow=_Flow(str(dataflow.get("agencyID", flow.agency)), flow.id, flow.version),
        name=_name(dataflow),
        dimensions=tuple(sorted(map(_component, dims), key=lambda d: d.position or 0)),
        attributes=tuple(map(_component, attrs)),
        concepts=_concepts(data),
        codelists=_codelists(data),
    )


def _concept_name(spec: _Structure, component: _Component) -> str:
    """
    Return a component's concept name.

    Args:
        spec (_Structure): The structure.
        component (_Component): A dimension or attribute.

    Returns:
        str: The name, or the id when the concept is not in the message.
    """
    if name := spec.concepts.get(component.concept):
        return name
    by_id = [n for (_, cid), n in spec.concepts.items() if cid == component.concept[1]]
    return by_id[0] if by_id else component.id


# --------------------------------------------------------------------------- #
# Frames
# --------------------------------------------------------------------------- #
def _read_csv(text: str) -> pd.DataFrame:
    """
    Read an SDMX-CSV answer as text, keeping its header as written.

    Only empty cells count as missing: ``NA`` is the code of Namibia.

    Args:
        text (str): The CSV body; empty for a query without observations.

    Returns:
        pd.DataFrame: Every column as text (missing cells as NaN); the header
        row is the first row, so repeated label names survive.
    """
    if not text.strip():
        return pd.DataFrame()
    return pd.read_csv(
        io.StringIO(text), dtype=str, keep_default_na=False, na_values=[""],
        header=None,
    )  # fmt: skip


def _columns(header: Sequence[str]) -> tuple[list[str], list[str], bool]:
    """
    Name the columns of an SDMX-CSV 2.0 answer.

    After ``STRUCTURE``, ``STRUCTURE_ID``, ``STRUCTURE_NAME`` (with labels
    only) and ``ACTION`` come the components: the dimensions,
    ``TIME_PERIOD``, ``OBS_VALUE``, then the attributes. With
    ``labels=name``, each *coded* component is followed by a column of its
    labels headed by the concept's name; free-text components are not. A
    cell is a label column when it follows a component and either is not an
    upper-case identifier (``Reference area``) or repeats the component's id
    (``CATEGORY,CATEGORY``, where the concept is named after its id).

    Args:
        header (Sequence[str]): The header row.

    Returns:
        tuple[list[str], list[str], bool]: The new column names (lower-case
        ids, ``<id>_label`` for label columns, ``""`` for the leading
        columns), the dimension ids in key order, and whether labels are
        present.

    Raises:
        BISError: If the header is not SDMX-CSV 2.0.
    """
    cells = [str(c).strip() for c in header]
    if not cells or cells[0] != _LEAD[0] or "TIME_PERIOD" not in cells:
        msg = (
            f"Unexpected answer from the BIS (not SDMX-CSV): {','.join(cells)[:200]!r}"
        )
        raise BISError(msg)
    lead = 1
    while lead < len(cells) and cells[lead] in _LEAD[1:]:
        lead += 1
    names = [""] * lead
    dims: list[str] = []
    in_dims = True
    labels = False
    previous: str | None = None
    for cell in cells[lead:]:
        if previous is not None and (cell == previous or not _COMPONENT.match(cell)):
            names.append(f"{previous.lower()}{_LABEL}")
            labels = True
            previous = None
            continue
        if cell == "TIME_PERIOD":
            in_dims = False
        elif in_dims:
            dims.append(cell.lower())
        names.append(cell.lower())
        previous = cell
    return names, dims, labels


def _typed(text: str) -> tuple[pd.DataFrame, list[str]]:
    """
    Build the typed long frame from an SDMX-CSV 2.0 answer.

    One row per series and observation: ``key`` (the dimension codes joined
    by dots), each dimension's code and (with labels) its label, the raw
    ``time_period``, ``date`` (the period start), ``obs_value`` (float) and
    every attribute's code and label, as text. Rows are sorted by key, then
    date. Attribute rows without a period are spread over the observations
    they describe (see :func:`_spread_attributes`).

    Args:
        text (str): The CSV body.

    Returns:
        tuple[pd.DataFrame, list[str]]: The rows (empty, without columns, for
        no observations) and the dimension columns.
    """
    raw = _read_csv(text)
    if raw.empty:
        return raw, []
    names, dims, _ = _columns(raw.iloc[0].fillna("").tolist())
    frame = raw.iloc[1:].copy()
    frame.columns = pd.Index(names)
    frame = _spread_attributes(frame.loc[:, [n for n in names if n]], dims)
    if frame.empty:
        return pd.DataFrame(), dims
    key = frame[dims].fillna("").astype(str).agg(".".join, axis=1) if dims else ""
    frame.insert(0, _KEY, key)
    labels = frame[_PERIOD].astype(str)
    starts = {label: _period_start(label) for label in labels.unique()}
    dates = pd.to_datetime(labels.map(starts)).astype("datetime64[ns]")
    frame.insert(list(frame.columns).index(_PERIOD) + 1, _DATE, dates)
    frame[_VALUE] = pd.to_numeric(frame[_VALUE], errors="coerce").astype("float64")
    frame = frame.sort_values([_KEY, _DATE], kind="stable").reset_index(drop=True)
    return frame, dims


def _spread_attributes(frame: pd.DataFrame, dims: Sequence[str]) -> pd.DataFrame:
    """
    Spread attribute-only rows over the observations they describe.

    An attribute attached to some of the dimensions (``UNIT_MEASURE`` of the
    effective exchange rates, attached to every dimension but ``FREQ``)
    comes as a row of its own: the dimensions it is attached to, the
    attribute, and no period or value. Each such row fills that attribute
    (and its label) in the observation rows with the same codes in those
    dimensions; the row itself is dropped.

    Args:
        frame (pd.DataFrame): The answer's rows, columns named.
        dims (Sequence[str]): The dimension columns.

    Returns:
        pd.DataFrame: The observation rows only, attributes filled in.
    """
    has_period = frame[_PERIOD].notna()
    extra = frame[~has_period]
    rows = frame[has_period].copy()
    if extra.empty or rows.empty:
        return rows
    fixed = {_PERIOD, _VALUE, *dims, *(f"{d}{_LABEL}" for d in dims)}
    fill = [c for c in frame.columns if c not in fixed]
    pattern = extra[list(dims)].notna().astype(int).astype(str).agg("".join, axis=1)
    for mask, group in extra.groupby(pattern, sort=False):
        on = [d for d, bit in zip(dims, str(mask), strict=True) if bit == "1"]
        cols = [c for c in fill if group[c].notna().any()]
        if not cols:
            continue
        if on:
            table = group[[*on, *cols]].drop_duplicates(on, keep="last")
            found = rows[on].merge(table, on=on, how="left")[cols]
            found.index = rows.index
        else:
            last = group[cols].ffill().iloc[-1]
            found = pd.DataFrame({c: last[c] for c in cols}, index=rows.index)
        for c in cols:
            rows[c] = rows[c].fillna(found[c])
    return rows


def _cell(value: object) -> str:
    """
    Return a cell as trimmed text, with missing values as ``""``.

    Args:
        value (object): A cell (text, NaN, ``pd.NA`` or ``None``).

    Returns:
        str: The text.
    """
    if (
        value is None
        or value is pd.NA
        or (isinstance(value, float) and math.isnan(value))
    ):
        return ""
    return str(value).strip()


def _unit_label(unit: object, mult: object) -> object:
    """
    Combine the unit of measure and ``UNIT_MULT`` into the tidy ``unit``.

    Args:
        unit (object): The unit's label (``Per cent per year``) or code
            (``368``), or NaN.
        mult (object): The ``UNIT_MULT`` power of ten (``6``) or NaN.

    Returns:
        object: ``US dollar`` for a multiplier of 0 or none, ``US dollar
        millions`` for 6, ``US dollar x 10^5`` for a power without a word; NA
        without a unit.
    """
    text, power = _cell(unit), _cell(mult)
    if not text:
        return pd.NA
    if power in {"", "0"}:
        return text
    word = _MULTIPLIERS.get(power, f"x 10^{power}")
    return f"{text} {word}"


def _dimension_columns(frame: pd.DataFrame) -> list[str]:
    """
    Return a long frame's dimension columns.

    They sit between ``key`` and ``time_period``, each code column possibly
    followed by its label column.

    Args:
        frame (pd.DataFrame): A long frame.

    Returns:
        list[str]: The dimension code columns in key order (empty without
        rows).
    """
    if frame.empty or _KEY not in frame.columns or _PERIOD not in frame.columns:
        return []
    cols = list(frame.columns)
    middle = cols[cols.index(_KEY) + 1 : cols.index(_PERIOD)]
    return [c for c in middle if not c.endswith(_LABEL)]


def _to_tidy(frame: pd.DataFrame) -> pd.DataFrame:
    """
    Reshape a long frame to the tidy shape.

    Columns ``date``, the key's dimensions (their codes), ``value`` and
    ``unit``: the unit of measure's label (its code when the frame has no
    labels) with ``UNIT_MULT`` folded in, see :func:`_unit_label`. Rows are
    sorted by the dimensions, then date.

    Args:
        frame (pd.DataFrame): The typed long frame.

    Returns:
        pd.DataFrame: The tidy frame.
    """
    dims = _dimension_columns(frame)
    if frame.empty:
        return empty_tidy(dims)
    mult = (
        frame["unit_mult"]
        if "unit_mult" in frame.columns
        else pd.Series(pd.NA, index=frame.index)
    )
    unit_column = next(
        (c for c in ("unit_measure_label", "unit_measure") if c in frame.columns), None
    )
    units = (
        list(starmap(_unit_label, zip(frame[unit_column], mult, strict=True)))
        if unit_column
        else [pd.NA] * len(frame)
    )
    long = pd.DataFrame(
        {
            _DATE: frame[_DATE].to_numpy(),
            **{d: frame[d].to_numpy() for d in dims},
            "value": frame[_VALUE].to_numpy(),
            "unit": units,
        }
    )
    return tidy_frame(long, dims)


def _to_wide(frame: pd.DataFrame) -> pd.DataFrame:
    """
    Pivot a long frame to one column per series key.

    Args:
        frame (pd.DataFrame): The typed long frame.

    Returns:
        pd.DataFrame: ``date`` and one float column per key, sorted by date.
    """
    if frame.empty:
        return pd.DataFrame({_DATE: pd.Series(dtype="datetime64[ns]")})
    wide = frame.pivot_table(
        index=_DATE, columns=_KEY, values=_VALUE, aggfunc="last", dropna=False
    )
    wide.columns.name = None
    return wide.reset_index()


def _main_columns(frame: pd.DataFrame) -> list[str]:
    """
    Pick the columns the CLI prints for a long frame.

    Args:
        frame (pd.DataFrame): A long frame.

    Returns:
        list[str]: Key, period, value, status, unit and multiplier, when
        present.
    """
    return [c for c in _MAIN_COLUMNS if c in frame.columns]


def _error_text(resp: requests.Response) -> str:
    """
    Extract a short error message from a BIS error answer.

    The API answers errors as SDMX-ML ``<message:Error>`` documents (``No
    data for data query against the dataflow: ...``); other answers can be
    JSON, HTML pages or plain text.

    Args:
        resp (requests.Response): The failed answer.

    Returns:
        str: The message.
    """
    text = resp.content.decode("utf-8-sig", errors="replace").strip()
    if text.startswith("{"):
        try:
            body = json.loads(text)
        except ValueError:
            body = None
        if isinstance(body, dict) and body.get("message"):
            return str(body["message"])[:300]
    if text.startswith("<"):
        if m := _XML_TEXT.search(text):
            return " ".join(m[1].split())[:300]
        return f"{resp.reason or 'error'} (an HTML error page)"
    return text[:300] or resp.reason or "no details"


def _is_blocked(resp: requests.Response) -> bool:
    """
    Tell whether a host refused a request with an HTML page.

    Args:
        resp (requests.Response): An answer.

    Returns:
        bool: True for a 403 whose body is an HTML page (a content-delivery
        network's block or challenge), not an SDMX error message.
    """
    if resp.status_code != 403:  # ruff: ignore[magic-value-comparison] - HTTP 403
        return False
    head = resp.content[:4000].decode("utf-8", errors="replace").lstrip()
    return head.startswith("<") and not head.startswith("<?xml")


def _bulk_flow(flow: str, fmt: str) -> tuple[str, str]:
    """
    Check a bulk-file request and return the dataflow id and file name.

    Args:
        flow (str): The dataflow (its version, if any, is ignored: bulk files
            hold the latest data).
        fmt (str): One of :data:`BULK_FORMATS`.

    Returns:
        tuple[str, str]: The dataflow id and ``<ID>_<fmt>.zip``.

    Raises:
        ValueError: If the format is not a bulk format.
    """
    ref = _flow(flow)
    if fmt not in BULK_FORMATS:
        msg = f"fmt={fmt!r} is not a bulk format; use one of {', '.join(BULK_FORMATS)}."
        raise ValueError(msg)
    return ref.id, f"{ref.id}_{fmt}.zip"


def _stream_zip(resp: requests.Response, partial: Path, name: str) -> int:
    """
    Stream a bulk zip file's body to a file.

    Args:
        resp (requests.Response): The streamed answer.
        partial (Path): The file to write.
        name (str): The bulk file's name, for the error message.

    Returns:
        int: The number of bytes written.

    Raises:
        BISError: If the body is not a zip file.
    """
    size = 0
    with partial.open("wb") as out:
        for chunk in resp.iter_content(chunk_size=1 << 20):
            if size == 0 and not chunk.startswith(b"PK"):
                msg = f"The BIS sent {name} but it is not a zip file: {chunk[:100]!r}"
                raise BISError(msg)
            out.write(chunk)
            size += len(chunk)
    return size


# --------------------------------------------------------------------------- #
# Client
# --------------------------------------------------------------------------- #
class BIS:
    """
    Client for the BIS statistics API and the Data Portal's bulk files.

    One instance lists dataflows, describes their dimensions and codes, builds
    series keys, pulls data into typed DataFrames and downloads bulk files.
    Network access and retries are handled internally; every call goes to the
    service and no answer is stored on disk unless you ask for a file. No API
    key is needed.

    The BIS publishes no request rate, so the client sends at most one
    request a second to each host (:data:`BIS_LIMIT`): the API
    (``stats.bis.org``) and the bulk files (``data.bis.org``) have one budget
    each.

    Args:
        timeout (float): Per-request timeout in seconds.
        requests_per_second (float | None): Rate of network requests per
            host. ``None`` or ``0`` means :data:`BIS_LIMIT`, one a second; a
            slower rate is allowed, a faster one raises
            :class:`RateLimitError`. It cannot be turned off. Every client in
            the process shares one budget per host.
        max_retries (int): Retries after a 5xx answer or a dropped
            connection, with exponential back-off (each retry also waits its
            turn under the limit).
        session (requests.Session | None): Optional pre-configured session.
    """

    def __init__(
        self,
        timeout: float = 60.0,
        requests_per_second: float | None = None,
        max_retries: int = 2,
        session: requests.Session | None = None,
    ) -> None:
        """
        Initialise the client; performs no network access.

        Args:
            timeout (float): Per-request timeout in seconds.
            requests_per_second (float | None): Rate of network requests per
                host; ``None`` or ``0`` for :data:`BIS_LIMIT`. A faster rate
                raises :class:`RateLimitError` (from the throttle).
            max_retries (int): Retries for 5xx answers and transport errors.
            session (requests.Session | None): Optional pre-built HTTP session.
        """
        self.timeout = timeout
        # A 429 would mean the BIS wants fewer requests (its terms let it
        # limit an IP address): retrying would not help, so only server
        # errors are retried.
        self._policy = RetryPolicy(
            max_retries=max_retries, statuses=frozenset({500, 502, 503, 504})
        )
        if session is None:
            session = requests.Session()
            session.headers["User-Agent"] = _USER_AGENT
        self.session = session
        self._throttle = Throttle(
            requests_per_second, _log, limit=BIS_LIMIT, key=_API_HOST
        )
        self._bulk_throttle = Throttle(
            requests_per_second, _log, limit=BIS_LIMIT, key=_BULK_HOST
        )
        # Per-client, in-memory memos of the dataflow list, structure
        # messages and codes with data (reference metadata); nothing is
        # written to disk.
        self._flows: pd.DataFrame | None = None
        self._structures: dict[tuple[str, str, str | None], _Structure] = {}
        self._with_data: dict[tuple[str, str, str | None], Availability | None] = {}

    def __repr__(self) -> str:
        """
        Describe the client.

        Returns:
            str: ``BIS(timeout=...)``.
        """
        return f"BIS(timeout={self.timeout!r})"

    # ------------------------------------------------------------------ #
    # HTTP
    # ------------------------------------------------------------------ #
    def _headers(self, accept: str | None = None) -> dict[str, str]:
        """
        Return the headers of one request.

        Args:
            accept (str | None): The Accept header, if any.

        Returns:
            dict[str, str]: gzip, the Accept header and, when the session has
            none, the package User-Agent.
        """
        headers = {"Accept-Encoding": "gzip"}
        if accept:
            headers["Accept"] = accept
        if "User-Agent" not in self.session.headers:
            headers["User-Agent"] = _USER_AGENT
        return headers

    def _request(
        self,
        path: str,
        params: Sequence[tuple[str, str]] = (),
        *,
        accept: str = _STRUCTURE_JSON,
        missing_ok: bool = False,
    ) -> str:
        """
        Perform one GET below :data:`BASE_URL` and return the body as text.

        Waits its turn under :data:`BIS_LIMIT` (key ``stats.bis.org``), calls
        the service (retrying 5xx answers and dropped connections) and turns
        an HTTP error into a short message. Nothing is stored on disk.

        Args:
            path (str): Path below the base URL, e.g. ``"dataflow/BIS/all/latest"``.
            params (Sequence[tuple[str, str]]): Query parameters.
            accept (str): The Accept header: SDMX-JSON for structure queries,
                SDMX-CSV for data.
            missing_ok (bool): Answer ``""`` when the service says no data
                matched (a 404 "No data for data query"), instead of raising.

        An error answer raises :class:`BlockedError` (an HTML 403) or
        :class:`BISError` (see :meth:`_raise_for`).

        Returns:
            str: The body.
        """
        url = f"{BASE_URL}/{path}"
        _log.debug("GET %s %s", path, loggable(params, ()))
        resp = get_with_retries(
            self.session,
            url,
            policy=self._policy,
            throttle=self._throttle,
            logger=_log,
            label=path,
            params=list(params),
            headers=self._headers(accept),
            timeout=self.timeout,
        )
        if self._raise_for(resp, path, missing_ok=missing_ok):
            return ""
        return resp.content.decode("utf-8-sig", errors="replace")

    @staticmethod
    def _raise_for(resp: requests.Response, name: str, *, missing_ok: bool) -> bool:
        """
        Turn an error answer into an exception.

        Args:
            resp (requests.Response): The answer.
            name (str): What was asked for, for the message.
            missing_ok (bool): Let a 404 "No data" pass.

        Returns:
            bool: True when the answer is a 404 "No data" let pass (the query
            matched nothing); False for a successful answer.

        Raises:
            BlockedError: If the host refused the request with an HTML page.
            BISError: If the answer is another HTTP error.
        """
        if _is_blocked(resp):
            msg = (
                f"The BIS refused {name} (HTTP 403, an HTML page). The host may "
                "be challenging automated clients, or limiting this IP address "
                "(the BIS's terms allow it); wait before trying again."
            )
            raise BlockedError(msg)
        if resp.status_code < 400:  # ruff: ignore[magic-value-comparison] - HTTP error statuses
            return False
        detail = _error_text(resp)
        not_found = resp.status_code == 404  # ruff: ignore[magic-value-comparison] - HTTP 404
        if missing_ok and not_found and detail.startswith(_NO_DATA):
            _log.debug("No data for %s", name)
            return True
        msg = f"BIS API error (HTTP {resp.status_code}) for {name}: {detail}"
        if resp.status_code == 429:  # ruff: ignore[magic-value-comparison] - HTTP 429
            msg += ". The BIS asks for fewer requests; wait before trying again."
        raise BISError(msg)

    def _bulk_get(self, name: str, *, stream: bool = False) -> requests.Response:
        """
        GET one bulk file of the Data Portal.

        Waits its turn under :data:`BIS_LIMIT` (key ``data.bis.org``).

        Args:
            name (str): The file name, ``WS_CBPOL_csv_col.zip``.
            stream (bool): Leave the body unread, to stream it to a file.

        Returns:
            requests.Response: The answer (status below 400).

        Raises:
            BISError: If the file does not exist or the host answers with
                another error.
        """
        resp = get_with_retries(
            self.session,
            f"{BULK_URL}/{name}",
            policy=self._policy,
            throttle=self._bulk_throttle,
            logger=_log,
            label=name,
            headers=self._headers(),
            timeout=self.timeout,
            stream=stream,
        )
        if resp.status_code == 404:  # ruff: ignore[magic-value-comparison] - HTTP 404
            resp.close()
            msg = (
                f"The BIS Data Portal has no bulk file {name} (HTTP 404). Not "
                "every dataflow has every format; csv_flat and csv_col exist "
                "for all. See https://data.bis.org/bulkdownload."
            )
            raise BISError(msg)
        self._raise_for(resp, name, missing_ok=False)
        return resp

    def _bulk_head(self, name: str) -> requests.Response:
        """
        Ask for the headers of one bulk file (HEAD, nothing downloaded).

        Waits its turn under :data:`BIS_LIMIT` (key ``data.bis.org``). A HEAD
        request is not retried.

        Args:
            name (str): The file name.

        Returns:
            requests.Response: The answer (status below 400).

        Raises:
            BISError: If the file does not exist or the host answers with an
                error.
        """
        self._bulk_throttle.wait()
        _log.debug("HEAD %s", name)
        resp = self.session.head(
            f"{BULK_URL}/{name}",
            headers=self._headers(),
            timeout=self.timeout,
            allow_redirects=True,
        )
        if resp.status_code == 404:  # ruff: ignore[magic-value-comparison] - HTTP 404
            msg = f"The BIS Data Portal has no bulk file {name} (HTTP 404)."
            raise BISError(msg)
        self._raise_for(resp, name, missing_ok=False)
        return resp

    # ------------------------------------------------------------------ #
    # Browsing
    # ------------------------------------------------------------------ #
    def dataflows(self, search: str | None = None) -> pd.DataFrame:
        """
        List the dataflows of the BIS statistics API.

        The list (about thirty dataflows) is fetched once per client.

        Args:
            search (str | None): Keep the dataflows whose agency, id or name
                contains this text, ignoring case.

        Returns:
            pd.DataFrame: Columns ``[agency, flow, version, name]``.
        """
        if self._flows is None:
            text = self._request(
                f"dataflow/{_AGENCY}/all/latest", [("detail", "allstubs")]
            )
            self._flows = _parse_dataflows(text)
        flows = self._flows
        if search:
            needle = search.strip().lower()
            text_cols = flows["agency"] + " " + flows["flow"] + " " + flows["name"]
            flows = flows[
                text_cols.str.lower().str.contains(needle, regex=False).to_numpy()
            ]
        return flows.reset_index(drop=True)

    def _structure(self, flow: str | _Flow) -> _Structure:
        """
        Fetch (once per client) a dataflow's structure with its descendants.

        One request brings the data structure, the concept names and the
        code lists.

        Args:
            flow (str | _Flow): The dataflow.

        Returns:
            _Structure: The parsed structure.
        """
        ref = flow if isinstance(flow, _Flow) else _flow(flow)
        memo = (ref.agency, ref.id, ref.version)
        if memo not in self._structures:
            text = self._request(
                f"dataflow/{ref.structure_path()}", [("references", "descendants")]
            )
            self._structures[memo] = _parse_structure(text, ref)
        return self._structures[memo]

    def _flow_availability(self, flow: str | _Flow) -> Availability | None:
        """
        Fetch (once per client) the codes with data of a whole dataflow.

        Args:
            flow (str | _Flow): The dataflow.

        Returns:
            Availability | None: The codes with data, or ``None`` when the
            BIS sends none.
        """
        ref = flow if isinstance(flow, _Flow) else _flow(flow)
        memo = (ref.agency, ref.id, ref.version)
        if memo not in self._with_data:
            text = self._request(f"availableconstraint/{ref.text()}/all")
            found = _actual_constraint(_json(text))
            self._with_data[memo] = _availability(found) if found is not None else None
        return self._with_data[memo]

    def dimensions(self, flow: str) -> pd.DataFrame:
        """
        Describe a dataflow's key: its dimensions in order.

        The first call for a dataflow sends two requests (the structure and
        the codes with data); both are remembered by the client.

        Args:
            flow (str): The dataflow, ``WS_CBPOL`` or ``BIS,WS_CBPOL``.

        Returns:
            pd.DataFrame: Columns ``[position, dimension, name, codelist,
            codes, with_data]``: the dimension id, its concept name, its code
            list, the number of codes in the list and the number of them that
            have data in this dataflow (``<NA>`` when the BIS sends no
            availability).
        """
        spec = self._structure(flow)
        found = self._flow_availability(spec.flow)
        avail = found.codes if found else None
        frame = pd.DataFrame(
            [
                {
                    "position": d.position,
                    "dimension": d.id,
                    "name": _concept_name(spec, d),
                    "codelist": d.codelist[1] if d.codelist else None,
                    "codes": len(spec.codelists.get(d.codelist, {})) if d.codelist else 0,
                    "with_data": len(avail.get(d.id, ())) if avail is not None else None,
                }
                for d in spec.dimensions
            ],
            columns=["position", "dimension", "name", "codelist", "codes", "with_data"],
        )  # fmt: skip
        frame["with_data"] = frame["with_data"].astype("Int64")
        return frame

    def codes(
        self,
        flow: str,
        dimension: str,
        search: str | None = None,
        *,
        with_data: bool = True,
    ) -> pd.DataFrame:
        """
        List the codes of a dimension (or a coded attribute such as ``UNIT_MEASURE``).

        Args:
            flow (str): The dataflow.
            dimension (str): A dimension or attribute id, ignoring case.
            search (str | None): Keep the codes whose code or name contains
                this text, ignoring case.
            with_data (bool): Keep only the codes that have data in this
                dataflow (BIS code lists are shared and hold many codes a
                dataflow does not use). This costs one request the first time
                a client sees the dataflow. Attributes, and dataflows without
                availability, list every code.

        Returns:
            pd.DataFrame: Columns ``[code, name]``.

        Raises:
            ValueError: If the dataflow has no such dimension or attribute, or
                it is not coded.
        """
        spec = self._structure(flow)
        found = _find_component(spec, dimension)
        if found.codelist is None:
            msg = f"{spec.flow.id}'s {found.id} is free text, without a code list."
            raise ValueError(msg)
        listing = spec.codelists.get(found.codelist, {})
        frame = pd.DataFrame(list(listing.items()), columns=["code", "name"])
        is_dimension = any(d.id == found.id for d in spec.dimensions)
        if with_data and is_dimension:
            avail = self._flow_availability(spec.flow)
            kept = avail.codes.get(found.id) if avail is not None else None
            if kept is not None:
                frame = frame[frame["code"].isin(kept).to_numpy()]
        if search:
            needle = search.strip().lower()
            text = frame["code"].str.lower() + " " + frame["name"].str.lower()
            frame = frame[text.str.contains(needle, regex=False).to_numpy()]
        return frame.reset_index(drop=True)

    def build_key(self, flow: str, values: Mapping[str, Any] | None = None) -> str:
        """
        Build a series key for a dataflow from dimension values.

        Reads the dimension order from the dataflow's structure (one request,
        then remembered) and checks every code against the dimension's code
        list; see :func:`build_key`.

        Args:
            flow (str): The dataflow.
            values (Mapping[str, Any] | None): Dimension id (any case) to a
                code, ``+``-joined codes, a list of codes or ``None``; missing
                dimensions are wildcards.

        Returns:
            str: The key, such as ``M.US+GB``.
        """
        spec = self._structure(flow)
        key = build_key([d.id for d in spec.dimensions], values or {})
        _check_codes(spec, key)
        return key

    def _target(self, flow: str, key: KeySpec) -> tuple[_Flow, str]:
        """
        Resolve a dataflow and a key argument.

        The structure is fetched only for a mapping of dimension values.

        Args:
            flow (str): The dataflow.
            key (KeySpec): A key string, a mapping or ``None``.

        Returns:
            tuple[_Flow, str]: The dataflow and the key.
        """
        ref = _flow(flow)
        if isinstance(key, Mapping):
            return ref, self.build_key(flow, key)
        text = _key_text(key) if key is not None else "all"
        if text == "all":
            _log.warning(
                "%s: asking for every series ('all'); on a large dataflow this "
                "is a big answer. Narrow the key or the period, or use the "
                "bulk file (bulk()).",
                ref.id,
            )
        return ref, text

    # ------------------------------------------------------------------ #
    # Availability and updates
    # ------------------------------------------------------------------ #
    def availability(self, flow: str, key: KeySpec = None) -> Availability:
        """
        Ask what a dataflow, or a key of it, holds.

        One ``availableconstraint`` request, never remembered: the service
        computes the series count and the codes with data per dimension.

        Args:
            flow (str): The dataflow.
            key (KeySpec): A key string or mapping, or ``None`` for the whole
                dataflow.

        Returns:
            Availability: Series count and codes with data per dimension.

        Raises:
            BISError: If the BIS sends no availability.
        """
        if key is None:
            ref, text_key = _flow(flow), "all"
        else:
            ref, text_key = self._target(flow, key)
        text = self._request(f"availableconstraint/{ref.text()}/{text_key}")
        found = _actual_constraint(_json(text))
        if found is None:
            msg = f"The BIS sent no availability for {ref.text()}."
            raise BISError(msg)
        return _availability(found)

    def last_updated(self, flow: str) -> pd.Timestamp | None:
        """
        Return when the Data Portal last rebuilt a dataflow's bulk file.

        The API itself gives no update time; the Data Portal rebuilds a
        dataflow's bulk files at each release, so their ``Last-Modified``
        header tells when the dataflow last changed. One HEAD request to
        ``data.bis.org``, nothing downloaded. Compare it with the time of
        your last download and skip the download when nothing changed.

        Args:
            flow (str): The dataflow.

        Returns:
            pd.Timestamp | None: The time (UTC), or ``None`` when the host
            sends no ``Last-Modified`` header.
        """
        _, name = _bulk_flow(flow, "csv_col")
        stamp = self._bulk_head(name).headers.get("Last-Modified")
        if not stamp:
            return None
        try:
            when = email.utils.parsedate_to_datetime(stamp)
        except (TypeError, ValueError):
            return None
        return pd.Timestamp(when).tz_convert("UTC")

    # ------------------------------------------------------------------ #
    # Bulk files
    # ------------------------------------------------------------------ #
    @overload
    def bulk(self, flow: str, fmt: str = ..., path: None = ...) -> bytes: ...

    @overload
    def bulk(self, flow: str, fmt: str = ..., path: str | Path = ...) -> Path: ...

    def bulk(
        self, flow: str, fmt: str = "csv_flat", path: str | Path | None = None
    ) -> bytes | Path:
        """
        Download a dataflow's bulk file from the BIS Data Portal.

        The Data Portal (https://data.bis.org/bulkdownload) offers each
        dataflow as a zip file in several formats: ``csv_flat`` (one row per
        observation, SDMX-CSV with ``CODE: Label`` cells), ``csv_col`` (one
        row per series, one column per period), ``csv_row`` (one row per
        period, one column per series), ``sdmx-compact-2.1``,
        ``sdmx-generic-2.1`` and ``sdmx_edi``. Some are large (the unzipped
        ``csv_flat`` of the policy rates is about 480 MB). The client never
        keeps a copy: without ``path`` the zip comes back as bytes in memory;
        with ``path`` it is streamed to that file (or, for an existing
        folder, to the file's own name inside it).

        One request to ``data.bis.org``.

        Args:
            flow (str): The dataflow, ``WS_CBPOL`` (a version is ignored).
            fmt (str): One of :data:`BULK_FORMATS`.
            path (str | Path | None): Where to write the zip; ``None`` to
                return its bytes.

        Returns:
            bytes | Path: The zip's bytes, or the path written.

        Raises:
            BISError: If the answer is not a zip file.
        """
        _, name = _bulk_flow(flow, fmt)
        if path is None:
            resp = self._bulk_get(name)
            body = resp.content
            if not body.startswith(b"PK"):
                msg = f"The BIS sent {name} but it is not a zip file: {body[:100]!r}"
                raise BISError(msg)
            _log.info("Downloaded %s (%d bytes)", name, len(body))
            return body
        target = Path(path)
        if target.is_dir():
            target /= name
        partial = target.with_name(f"{target.name}.part")
        resp = self._bulk_get(name, stream=True)
        try:
            size = _stream_zip(resp, partial, name)
        except BaseException:
            partial.unlink(missing_ok=True)
            raise
        finally:
            resp.close()
        partial.replace(target)
        _log.info("Wrote %s (%d bytes) to %s", name, size, target)
        return target

    # ------------------------------------------------------------------ #
    # Data
    # ------------------------------------------------------------------ #
    def _fetch_long(
        self,
        flow: str,
        key: KeySpec = None,
        start: str | dt.date | None = None,
        end: str | dt.date | None = None,
        *,
        first_n: int | None = None,
        last_n: int | None = None,
        labels: bool = True,
    ) -> pd.DataFrame:
        """
        Run one data query and return the typed long frame.

        Args:
            flow (str): The dataflow.
            key (KeySpec): The series key.
            start (str | dt.date | None): Inclusive first period.
            end (str | dt.date | None): Inclusive last period.
            first_n (int | None): At most this many observations per series,
                from the first.
            last_n (int | None): At most this many observations per series,
                from the latest.
            labels (bool): Ask for the labels of the codes as well.

        Returns:
            pd.DataFrame: The rows.

        Raises:
            ValueError: For a bad bound, a start after the end or a bad count.
        """
        lo, hi = _bound(start, "start"), _bound(end, "end")
        # The end covers its whole period: 2024-07 to 2024 is a valid range.
        if lo and hi and parse_period(lo) >= _period_after(hi):
            msg = f"start={start!r} is after end={end!r}."
            raise ValueError(msg)
        firsts, lasts = _count(first_n, "first_n"), _count(last_n, "last_n")
        ref, text_key = self._target(flow, key)
        params: list[tuple[str, str]] = []
        for name, value in (
            ("startPeriod", lo),
            ("endPeriod", hi),
            ("firstNObservations", firsts),
            ("lastNObservations", lasts),
        ):
            if value is not None:
                params.append((name, value))
        body = self._request(
            f"data/{ref.text()}/{text_key}",
            params,
            accept=_CSV_LABELS if labels else _CSV,
            missing_ok=True,
        )
        frame, _ = _typed(body)
        _log.info("%s/%s: fetched %d rows", ref.id, text_key, len(frame))
        return frame

    @overload
    def data(
        self,
        flow: str,
        key: KeySpec = ...,
        start: str | dt.date | None = ...,
        end: str | dt.date | None = ...,
        *,
        first_n: int | None = ...,
        last_n: int | None = ...,
        labels: bool = ...,
        wide: bool = ...,
        tidy: bool = ...,
        as_polars: Literal[False] = ...,
    ) -> pd.DataFrame: ...

    @overload
    def data(
        self,
        flow: str,
        key: KeySpec = ...,
        start: str | dt.date | None = ...,
        end: str | dt.date | None = ...,
        *,
        first_n: int | None = ...,
        last_n: int | None = ...,
        labels: bool = ...,
        wide: bool = ...,
        tidy: bool = ...,
        as_polars: Literal[True],
    ) -> pl.DataFrame: ...

    def data(
        self,
        flow: str,
        key: KeySpec = None,
        start: str | dt.date | None = None,
        end: str | dt.date | None = None,
        *,
        first_n: int | None = None,
        last_n: int | None = None,
        labels: bool = True,
        wide: bool = False,
        tidy: bool = False,
        as_polars: bool = False,
    ) -> pd.DataFrame | pl.DataFrame:
        """
        Fetch data of a dataflow into a DataFrame.

        The default (long) frame has one row per series and observation:
        ``key`` (the dimension codes joined by dots, ``M.US``), each
        dimension's code and its label (``ref_area``, ``ref_area_label``,
        ...), the raw ``time_period`` label, ``date`` (the first day of the
        period), ``obs_value`` (float) and each attribute's code and, for
        coded attributes, its label (``unit_measure``, ``obs_status``,
        ``title``, ...), all as text under the BIS's ids in lower case. Rows
        are sorted by key, then date.

        ``wide=True`` pivots to ``date`` plus one column per series key;
        ``tidy=True`` returns the long shape shared with the other wrappers:
        ``date``, the key's dimensions, ``value`` and ``unit`` (the unit of
        measure with ``UNIT_MULT`` folded in: ``US dollar millions``).

        A query that matches nothing returns an empty frame. Both period
        bounds are inclusive; a coarser label covers its whole period
        (``end="2024"`` includes 2024-Q4 and 2024-12).

        Each call is one request; a mapping key adds one structure request
        the first time a client sees the dataflow. Keep keys narrow: ``all``
        (or no key) asks for the whole dataflow; for that, :meth:`bulk` is
        the better route.

        Args:
            flow (str): The dataflow: ``WS_CBPOL`` (the agency is ``BIS``),
                ``BIS,WS_CBPOL`` or ``BIS,WS_CBPOL,1.0`` (a pinned version).
            key (KeySpec): A key string (``M.US+GB``; empty parts are
                wildcards, ``+`` joins alternatives), a mapping of dimension
                values (``{"freq": "M", "ref_area": ["US", "GB"]}``, checked
                against the code lists) or ``None`` for every series.
            start (str | dt.date | None): Inclusive first period.
            end (str | dt.date | None): Inclusive last period.
            first_n (int | None): At most this many observations per series,
                counting from the first.
            last_n (int | None): At most this many observations per series,
                counting back from the latest.
            labels (bool): Include the label columns; ``False`` asks for the
                codes only (a smaller answer).
            wide (bool): Return one column per series.
            tidy (bool): Return the tidy long shape.
            as_polars (bool): Return a polars DataFrame (needs the ``polars``
                extra).

        A bad argument raises ``ValueError``; an error answer from the service
        raises :class:`BISError`.

        Returns:
            pd.DataFrame | pl.DataFrame: The observations.

        Raises:
            ValueError: If both ``wide`` and ``tidy`` are asked for.
        """
        if wide and tidy:
            msg = "Pick one of wide=True and tidy=True."
            raise ValueError(msg)
        frame = self._fetch_long(
            flow, key, start, end, first_n=first_n, last_n=last_n, labels=labels
        )
        if tidy:
            frame = _to_tidy(frame)
        elif wide:
            frame = _to_wide(frame)
        return _to_polars(frame, _DIST) if as_polars else frame

    def _fetch(
        self, flow: str, key: KeySpec, kwargs: Mapping[str, Any]
    ) -> pd.DataFrame:
        """
        Run :meth:`data` for a pandas result, ignoring ``as_polars``.

        Args:
            flow (str): The dataflow.
            key (KeySpec): The key.
            kwargs (Mapping[str, Any]): Further :meth:`data` arguments.

        Returns:
            pd.DataFrame: The rows.
        """
        options = {k: v for k, v in kwargs.items() if k != "as_polars"}
        return self.data(flow, key, **options, as_polars=False)

    # ------------------------------------------------------------------ #
    # Export
    # ------------------------------------------------------------------ #
    def _write(
        self,
        path: str | Path,
        fmt: FrameFormat,
        flow: str,
        key: KeySpec,
        kwargs: Mapping[str, Any],
    ) -> Path:
        """
        Fetch with :meth:`data` and write the result.

        Args:
            path (str | Path): Destination.
            fmt (FrameFormat): Output format.
            flow (str): The dataflow.
            key (KeySpec): The key.
            kwargs (Mapping[str, Any]): Further :meth:`data` arguments.

        Returns:
            Path: The path written.
        """
        frame = self._fetch(flow, key, kwargs)
        written = write_frame(frame, path, fmt)
        _log.info("Wrote %d rows to %s", len(frame), written)
        return written

    def to_csv(
        self, path: str | Path, flow: str, key: KeySpec = None, **kwargs: Any
    ) -> Path:
        """
        Fetch with :meth:`data` and write a CSV.

        Args:
            path (str | Path): Destination ``.csv`` path.
            flow (str): The dataflow.
            key (KeySpec): The key.
            **kwargs (Any): Further :meth:`data` arguments.

        Returns:
            Path: The path written.
        """
        return self._write(path, "csv", flow, key, kwargs)

    def to_excel(
        self, path: str | Path, flow: str, key: KeySpec = None, **kwargs: Any
    ) -> Path:
        """
        Fetch with :meth:`data` and write an Excel workbook (sheet ``data``).

        Args:
            path (str | Path): Destination ``.xlsx`` path.
            flow (str): The dataflow.
            key (KeySpec): The key.
            **kwargs (Any): Further :meth:`data` arguments.

        Returns:
            Path: The path written.
        """
        return self._write(path, "excel", flow, key, kwargs)

    def to_parquet(
        self, path: str | Path, flow: str, key: KeySpec = None, **kwargs: Any
    ) -> Path:
        """
        Fetch with :meth:`data` and write a Parquet file.

        Args:
            path (str | Path): Destination ``.parquet`` path.
            flow (str): The dataflow.
            key (KeySpec): The key.
            **kwargs (Any): Further :meth:`data` arguments.

        Returns:
            Path: The path written.
        """
        return self._write(path, "parquet", flow, key, kwargs)

    def to_json(
        self, path: str | Path, flow: str, key: KeySpec = None, **kwargs: Any
    ) -> Path:
        """
        Fetch with :meth:`data` and write JSON records (ISO dates).

        Args:
            path (str | Path): Destination ``.json`` path.
            flow (str): The dataflow.
            key (KeySpec): The key.
            **kwargs (Any): Further :meth:`data` arguments.

        Returns:
            Path: The path written.
        """
        return self._write(path, "json", flow, key, kwargs)

    # ------------------------------------------------------------------ #
    # Incremental update
    # ------------------------------------------------------------------ #
    def new_observations(
        self,
        existing: pd.DataFrame | str | Path,
        flow: str,
        key: KeySpec = None,
        *,
        include_revisions: bool = True,
        **kwargs: Any,
    ) -> pd.DataFrame:
        """
        Fetch only the observations missing from an already-extracted set.

        The file-free building block behind :meth:`update_csv`: it fetches with
        :meth:`data` and returns the rows whose key (series key and date; in
        the tidy shape the dimensions and date) is not in ``existing``, plus,
        with ``include_revisions``, rows whose values have since changed. Pass
        ``start`` to limit the fetch.

        Args:
            existing (pd.DataFrame | str | Path): The prior extract (long or
                tidy), or a path to its CSV (a missing file counts as empty).
            flow (str): The dataflow.
            key (KeySpec): The key.
            include_revisions (bool): Also return revised rows.
            **kwargs (Any): Further :meth:`data` arguments (``start``,
                ``tidy``, ...); not ``wide``.

        Returns:
            pd.DataFrame: The new (and revised) rows.
        """
        tidy = bool(kwargs.get("tidy"))
        _no_wide(kwargs)
        fresh = self._fetch(flow, key, kwargs)
        if fresh.empty:
            return fresh
        keys, values = _key_value(fresh, tidy=tidy)
        prior = read_existing(existing, fresh, _numeric(values))
        if len(prior.columns):  # an empty DataFrame() means nothing stored yet
            source = (
                "The existing extract"
                if isinstance(existing, pd.DataFrame)
                else existing
            )
            _checked(prior, source, tidy=tidy)
        new = select_new(
            fresh, prior, keys, values, include_revisions=include_revisions
        )
        _log.info("%s: %d new/revised rows versus the existing extract", flow, len(new))
        return new

    def update_csv(
        self,
        path: str | Path,
        flow: str,
        key: KeySpec = None,
        *,
        lookback_days: int = _LOOKBACK_DAYS,
        **kwargs: Any,
    ) -> pd.DataFrame:
        """
        Incrementally update a CSV with new and revised observations.

        On the first run the full extract is written. Later runs re-fetch a
        look-back window: from ``lookback_days`` (730 by default) before the
        earliest of the series' last stored dates. The rows are upserted on
        the key (series key and date; in the tidy shape the dimensions and
        date): new rows are appended, changed values overwrite stale ones,
        and stored history is kept. An unchanged file is left untouched. An
        explicit ``start`` replaces the look-back. Use the same key and
        filters on every run.

        Each run is one data request. To save it when nothing changed, check
        :meth:`last_updated` first.

        Args:
            path (str | Path): CSV to create or update in place.
            flow (str): The dataflow.
            key (KeySpec): The key.
            lookback_days (int): Days re-fetched before the earliest of the
                series' last stored dates.
            **kwargs (Any): Further :meth:`data` arguments (``start``,
                ``end``, ``tidy``, ``labels``, ...); not ``wide``.

        Returns:
            pd.DataFrame: The rows newly added or revised; empty when the file
            was already up to date.
        """
        path = Path(path)
        tidy = bool(kwargs.get("tidy"))
        _no_wide(kwargs)
        options = {k: v for k, v in kwargs.items() if k not in {"tidy", "as_polars"}}
        stored = path.exists() and path.stat().st_size > 0
        if stored and options.get("start") is None:
            options["start"] = _lookback_start(path, lookback_days, tidy=tidy)
        long = self.data(flow, key, **options)
        fresh = _to_tidy(long) if tidy else long
        if not stored:
            if fresh.empty:
                _log.info("Nothing to write to %s", path)
                return fresh
            write_frame(fresh, path, "csv")
            _log.info("Created %s with %d rows", path, len(fresh))
            return fresh
        return _apply_update(path, fresh, tidy=tidy)


def _find_component(spec: _Structure, name: str) -> _Component:
    """
    Find a dimension or attribute by id, ignoring case.

    Args:
        spec (_Structure): The structure.
        name (str): The id.

    Returns:
        _Component: The component.

    Raises:
        ValueError: If there is none.
    """
    wanted = name.strip().upper()
    found = {c.id.upper(): c for c in (*spec.attributes, *spec.dimensions)}.get(wanted)
    if found is None:
        dims = ", ".join(d.id for d in spec.dimensions)
        msg = f"{spec.flow.id} has no dimension {name!r}; its dimensions are {dims}."
        raise ValueError(msg)
    return found


def _check_codes(spec: _Structure, key: str) -> None:
    """
    Check every code of a key against its dimension's code list.

    Args:
        spec (_Structure): The structure.
        key (str): The key, one part per dimension.

    Raises:
        ValueError: If a code is not in its dimension's code list (with a
            hint when only its case differs).
    """
    for dim, part in zip(spec.dimensions, key.split("."), strict=True):
        listing = spec.codelists.get(dim.codelist) if dim.codelist else None
        if not listing:
            continue
        for code in filter(None, part.split("+")):
            if code in listing:
                continue
            close = [c for c in listing if c.lower() == code.lower()]
            hint = f" Did you mean {close[0]!r}?" if close else ""
            msg = (
                f"{code!r} is not a code of {spec.flow.id}'s {dim.id}.{hint} "
                f"See codes({spec.flow.id!r}, {dim.id!r})."
            )
            raise ValueError(msg)


def _lookback_start(path: Path, days: int, *, tidy: bool) -> dt.date | None:
    """
    Return where a look-back re-fetch of a stored extract starts.

    Each series' last stored date is found (by ``key`` in the long shape, by
    the dimensions in the tidy one); the earliest of them, less ``days``, is
    the start, so a series that lags the others is re-read too.

    Args:
        path (Path): The stored CSV (it exists and is not empty).
        days (int): The look-back in days.
        tidy (bool): Whether the extract is in the tidy shape.

    Returns:
        dt.date | None: The start, or ``None`` when no dates are stored.

    Raises:
        TypeError: If ``days`` is not a whole number.
        ValueError: If ``days`` is negative.
    """
    if isinstance(days, bool) or not isinstance(days, numbers.Integral):
        msg = f"lookback_days must be a whole number of days, got {days!r}."
        raise TypeError(msg)
    if days < 0:
        msg = f"lookback_days must be zero or more, got {days!r}."
        raise ValueError(msg)
    stored = _checked(pd.read_csv(path, dtype=str), path, tidy=tidy)
    series = (
        [c for c in stored.columns if c not in {_DATE, *_TIDY_VALUES}]
        if tidy
        else [_KEY]
    )
    dates = pd.to_datetime(stored[_DATE], format="ISO8601")
    last = dates.groupby([stored[c].fillna("") for c in series]).max().dropna()
    if last.empty:
        return None
    return (last.min() - pd.Timedelta(days=days)).date()


def _apply_update(path: Path, fresh: pd.DataFrame, *, tidy: bool) -> pd.DataFrame:
    """
    Merge fetched rows into a stored CSV extract.

    Args:
        path (Path): The stored CSV (it exists and is not empty).
        fresh (pd.DataFrame): The re-fetched observations.
        tidy (bool): Whether the extract is in the tidy shape.

    Returns:
        pd.DataFrame: The rows added or revised.
    """
    if fresh.empty:
        _log.info("%s is already up to date", path)
        return fresh
    keys, values = _key_value(fresh, tidy=tidy)
    prior = _checked(read_existing(path, fresh, _numeric(values)), path, tidy=tidy)
    delta = select_new(fresh, prior, keys, values)
    if delta.empty:
        _log.info("%s is already up to date", path)
        return delta
    combined = upsert(prior, fresh, keys)
    write_frame(combined, path, "csv")
    _log.info(
        "Upserted %d new/revised rows into %s (%d rows total)",
        len(delta), path, len(combined),
    )  # fmt: skip
    return delta


def _count(value: int | None, name: str) -> str | None:
    """
    Check an observation count.

    Args:
        value (int | None): The count.
        name (str): The argument name.

    Returns:
        str | None: The count as text, or ``None``.

    Raises:
        ValueError: If the count is not a positive whole number.
    """
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, numbers.Integral) or value < 1:
        msg = f"{name} must be a positive whole number, got {value!r}."
        raise ValueError(msg)
    return str(int(value))


def _no_wide(kwargs: Mapping[str, Any]) -> None:
    """
    Refuse the wide shape for incremental updates.

    Args:
        kwargs (Mapping[str, Any]): The :meth:`BIS.data` arguments.

    Raises:
        ValueError: If ``wide`` is set.
    """
    if kwargs.get("wide"):
        msg = "Incremental updates keep the long or tidy shape, not wide=True."
        raise ValueError(msg)


def _key_value(fresh: pd.DataFrame, *, tidy: bool) -> tuple[list[str], list[str]]:
    """
    Return the key and compared columns of an extract.

    Args:
        fresh (pd.DataFrame): A freshly fetched frame.
        tidy (bool): Whether it is in the tidy shape.

    Returns:
        tuple[list[str], list[str]]: Key columns and value columns.
    """
    if tidy:
        dims = [c for c in fresh.columns if c not in {_DATE, *_TIDY_VALUES}]
        return [*dims, _DATE], list(_TIDY_VALUES)
    dims = _dimension_columns(fresh)
    fixed = {_KEY, _PERIOD, _DATE, *dims, *(f"{d}{_LABEL}" for d in dims)}
    return [_KEY, _DATE], [c for c in fresh.columns if c not in fixed]


def _numeric(values: Sequence[str]) -> list[str]:
    """
    Return the value columns to parse as numbers when reading a stored CSV.

    Args:
        values (Sequence[str]): The compared value columns.

    Returns:
        list[str]: ``obs_value`` or ``value``; attributes stay text.
    """
    return [c for c in values if c in {_VALUE, "value"}]


def _checked(prior: pd.DataFrame, path: str | Path, *, tidy: bool) -> pd.DataFrame:
    """
    Check that a stored extract has the shape being updated.

    Args:
        prior (pd.DataFrame): The stored rows.
        path (str | Path): Their file (or a description of them).
        tidy (bool): Whether the update is in the tidy shape.

    Returns:
        pd.DataFrame: ``prior`` unchanged.

    Raises:
        ValueError: If the file is in the other shape.
    """
    column = "value" if tidy else _VALUE
    if column not in prior.columns:
        shape = "tidy" if tidy else "long"
        msg = f"{path} has no {column!r} column; is it a {shape} extract?"
        raise ValueError(msg)
    return prior


# --------------------------------------------------------------------------- #
# Command line
# --------------------------------------------------------------------------- #
# Bare boolean flags pinned to True by main(), so ``--tidy`` works anywhere.
_BOOL_FLAGS = ("tidy", "wide", "no_labels", "all_codes")

# CLI arguments kept as typed: python-fire would read ``2024-06`` as a
# subtraction, ``1.0`` as a float and ``US,GB`` as a tuple.
_RAW_TEXT_ARGS = (
    "flow",
    "key",
    "dims",
    "dimension",
    "search",
    "start",
    "end",
    "path",
    "out",
    "fmt",
)


def _dims(value: str | None) -> dict[str, str] | None:
    """
    Parse the CLI's ``--dims`` argument.

    Args:
        value (str | None): ``FREQ=M;REF_AREA=US+GB``.

    Returns:
        dict[str, str] | None: Dimension id to its key part, or ``None``.

    Raises:
        ValueError: If a pair has no ``=``.
    """
    if value is None:
        return None
    pairs: dict[str, str] = {}
    for part in str(value).split(";"):
        if not part.strip():
            continue
        name, sep, codes = part.partition("=")
        if not sep:
            msg = f"--dims takes DIMENSION=CODE pairs separated by ';', got {part!r}."
            raise ValueError(msg)
        pairs[name.strip()] = codes.strip()
    return pairs


def _availability_text(avail: Availability) -> str:
    """
    Render an :class:`Availability` for the CLI.

    Args:
        avail (Availability): The availability.

    Returns:
        str: One line per field, then one per dimension.
    """
    lines = [
        f"flow          {avail.flow}",
        f"series        {avail.series if avail.series is not None else '-'}",
    ]
    lines.extend(
        f"{dim:<13} {len(codes)} codes: {' '.join(codes[:12])}{' ...' if len(codes) > 12 else ''}"  # ruff: ignore[magic-value-comparison] - codes shown per line
        for dim, codes in avail.codes.items()
    )
    return "\n".join(lines)


class _Cli:
    """
    Command-line facade over :class:`BIS`, exposed through python-fire.

    Each method becomes a subcommand. Tables are returned as text; with
    ``--out`` the result is written instead (the suffix picks CSV, Excel,
    Parquet or JSON) and a bare filename goes into ``outputs/``. A series is
    chosen by a key string or by ``--dims "FREQ=M;REF_AREA=US+GB"``.

    The constructor's parameters become global flags, accepted with any
    command: ``--log-level`` and ``--log-file``.
    """

    def __init__(self, log_level: str = "WARNING", log_file: str | None = None) -> None:
        """
        Set up CLI logging and a default :class:`BIS` client.

        Tests replace ``BIS`` with a client fed by a fake service.

        Args:
            log_level (str): Console log threshold: ``DEBUG``, ``INFO``,
                ``WARNING`` (default, quiet) or ``ERROR``. Log lines go to
                stderr, so command output on stdout stays clean.
            log_file (str | None): Append a full DEBUG log with timestamps to
                this file. A bare filename is written into ``outputs/``.
        """
        configure_logging(
            _log,
            log_level,
            resolve_out(log_file) if log_file else None,
            flag=_CLI_HANDLER_FLAG,
        )
        self._bis = BIS()

    @staticmethod
    def _show(frame: pd.DataFrame, out: str | None, *, long: bool = False) -> str:
        """
        Render a frame as text, or write it to ``out``.

        Args:
            frame (pd.DataFrame): The result.
            out (str | None): Destination; the suffix picks the format.
            long (bool): A long frame: print only its main columns.

        Returns:
            str: The table, or a status line naming the file written.
        """
        if out:
            written = write_frame(frame, resolve_out(out))
            _log.info("Wrote %d rows to %s", len(frame), written)
            return f"Wrote {len(frame):,} rows -> {written}"
        if frame.empty:
            return "No observations."
        if long:
            frame = frame[_main_columns(frame)]
        return frame.to_string(index=False)

    def dataflows(self, search: str | None = None, out: str | None = None) -> str:
        """
        List the BIS's dataflows.

        Args:
            search (str | None): Text to look for in the agency, id or name.
            out (str | None): Write here instead of printing.

        Returns:
            str: The listing, or a status line when ``out`` is used.
        """
        return self._show(self._bis.dataflows(search), out)

    def dimensions(self, flow: str) -> str:
        """
        Describe a dataflow's key dimensions.

        Args:
            flow (str): The dataflow.

        Returns:
            str: The table rendered as text.
        """
        return self._bis.dimensions(flow).to_string(index=False)

    def codes(
        self,
        flow: str,
        dimension: str,
        search: str | None = None,
        out: str | None = None,
        *,
        all_codes: bool = False,
    ) -> str:
        """
        List the codes of a dimension or coded attribute.

        Args:
            flow (str): The dataflow.
            dimension (str): The dimension or attribute id.
            search (str | None): Text to look for in the code or name.
            out (str | None): Write here instead of printing.
            all_codes (bool): List the whole code list, not only the codes
                with data.

        Returns:
            str: The listing, or a status line when ``out`` is used.
        """
        frame = self._bis.codes(flow, dimension, search, with_data=not all_codes)
        return self._show(frame, out)

    def build_key(self, flow: str, dims: str | None = None) -> str:
        """
        Build a series key from dimension values.

        Args:
            flow (str): The dataflow.
            dims (str | None): ``DIMENSION=CODE`` pairs separated by ``;``.

        Returns:
            str: The key.
        """
        return self._bis.build_key(flow, _dims(dims))

    def availability(
        self, flow: str, key: str | None = None, dims: str | None = None
    ) -> str:
        """
        Show what a dataflow, or a key of it, holds.

        Args:
            flow (str): The dataflow.
            key (str | None): A key string; or use ``--dims``.
            dims (str | None): ``DIMENSION=CODE`` pairs separated by ``;``.

        Returns:
            str: Series count and codes with data.
        """
        return _availability_text(
            self._bis.availability(flow, _dims(dims) if dims else key)
        )

    def last_updated(self, flow: str) -> str:
        """
        Show when the Data Portal last rebuilt a dataflow's bulk file.

        Args:
            flow (str): The dataflow.

        Returns:
            str: The UTC timestamp, or ``unknown``.
        """
        stamp = self._bis.last_updated(flow)
        return stamp.isoformat() if stamp is not None else "unknown"

    def bulk(self, flow: str, fmt: str = "csv_flat", out: str | None = None) -> str:
        """
        Download a dataflow's bulk zip file.

        Args:
            flow (str): The dataflow.
            fmt (str): The format: csv_flat, csv_col, csv_row,
                sdmx-compact-2.1, sdmx-generic-2.1 or sdmx_edi.
            out (str | None): Where to write the zip; a bare name goes into
                ``outputs/``; by default the file's own name in ``outputs/``.

        Returns:
            str: A status line naming the file written.
        """
        _, name = _bulk_flow(flow, fmt)
        written = self._bis.bulk(flow, fmt, path=resolve_out(out or name))
        return f"Wrote {written.stat().st_size:,} bytes -> {written}"

    def data(
        self,
        flow: str,
        key: str | None = None,
        start: str | None = None,
        end: str | None = None,
        dims: str | None = None,
        first_n: int | None = None,
        last_n: int | None = None,
        out: str | None = None,
        *,
        tidy: bool = False,
        wide: bool = False,
        no_labels: bool = False,
    ) -> str:
        """
        Fetch data and print them or write them to ``out``.

        Args:
            flow (str): The dataflow.
            key (str | None): The key string; or use ``--dims``.
            start (str | None): Inclusive first period.
            end (str | None): Inclusive last period.
            dims (str | None): ``DIMENSION=CODE`` pairs separated by ``;``.
            first_n (int | None): Observations per series from the first.
            last_n (int | None): Observations per series from the latest.
            out (str | None): Write here instead of printing.
            tidy (bool): Return the tidy long shape.
            wide (bool): Return one column per series.
            no_labels (bool): Leave the label columns out.

        Returns:
            str: The rendered table (main columns of the long shape), or a
            status line when ``out`` is used.
        """
        frame = self._bis.data(
            flow, _dims(dims) if dims else key, as_text(start), as_text(end),
            first_n=first_n, last_n=last_n, labels=not no_labels, wide=wide,
            tidy=tidy,
        )  # fmt: skip
        return self._show(frame, out, long=not (tidy or wide))

    def update_csv(
        self,
        path: str,
        flow: str,
        key: str | None = None,
        start: str | None = None,
        end: str | None = None,
        dims: str | None = None,
        lookback_days: int = _LOOKBACK_DAYS,
        *,
        tidy: bool = False,
        no_labels: bool = False,
    ) -> str:
        """
        Incrementally update a CSV and report the row count.

        Args:
            path (str): CSV to create or update; a bare name goes to ``outputs/``.
            flow (str): The dataflow.
            key (str | None): The key string; or use ``--dims``.
            start (str | None): Inclusive first period.
            end (str | None): Inclusive last period.
            dims (str | None): ``DIMENSION=CODE`` pairs separated by ``;``.
            lookback_days (int): Days re-fetched before the earliest of the
                series' last stored dates.
            tidy (bool): Keep the CSV in the tidy long shape.
            no_labels (bool): Leave the label columns out of a long CSV.

        Returns:
            str: A status line with the number of rows added or revised.
        """
        path = resolve_out(path)
        changed = self._bis.update_csv(
            path, flow, _dims(dims) if dims else key, start=as_text(start),
            end=as_text(end), lookback_days=lookback_days, tidy=tidy,
            labels=not no_labels,
        )  # fmt: skip
        return f"Wrote {len(changed):,} new/revised rows -> {path}"


# Fire stores parse functions on the methods themselves; registering them here
# means fire.Fire(_Cli, ...) behaves the same in tests as through main().
set_parse_fns(_Cli, dict.fromkeys(_RAW_TEXT_ARGS, str))


def main() -> None:
    """
    Run the Fire-generated command-line interface.

    An expected error (bad key, period or argument type, unknown dimension,
    missing output folder, HTTP failure) prints a concise ``Error: ...``
    message on stderr and exits with code 1 (a :class:`SystemExit`); the
    traceback goes to the log.
    """
    run(
        _Cli,
        name="bis-api",
        logger=_log,
        expected=(
            ValueError,
            TypeError,
            RuntimeError,
            OSError,
            requests.RequestException,
        ),
        bool_flags=_BOOL_FLAGS,
    )


if __name__ == "__main__":
    main()

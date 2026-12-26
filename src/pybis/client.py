"""
This module provides the client for the Bank for International Settlements (BIS) statistics API.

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

This is the only module of the package that makes HTTP requests.

Data source (no API key needed):
    https://data.bis.org/

Example:
    >>> from pybis import BIS
    >>> bis = BIS()
    >>> bis.data("WS_CBPOL", "M.US+GB", start="2024-01")
    >>> bis.data("WS_CBPOL", {"freq": "M", "ref_area": ["US", "GB"]}, last_n=3)
    >>> bis.bulk("WS_CBPOL", "csv_col", path="cbpol.zip")
"""

from __future__ import annotations  # For postponed evaluation of annotations

import email.utils  # For parsing the Last-Modified header
import json  # For decoding SDMX-JSON error bodies
import numbers  # For accepting numpy integers as counts
import re  # For spotting HTML and XML error text
from collections.abc import Mapping  # For the dimension values type
from pathlib import Path  # For the bulk file paths
from types import MappingProxyType  # For the read-only table of host limits
from typing import (
    TYPE_CHECKING,  # For imports needed only by the type checker
    Any,  # For loosely typed values and options
    Literal,  # For the as_polars overloads
    overload,  # For the data return types
    override,  # For marking the base-client overrides
)

import pandas as pd  # For the result frames

# Shared plumbing of the wrappers (client base, retries, frames, CLI).
from wrapkit.client import BaseClient  # For the shared client base
from wrapkit.frames import as_polars as _to_polars  # For the polars conversion
from wrapkit.http import RateLimit, RetryPolicy  # For the request limit and retry rules
from wrapkit.incremental import (
    read_existing,  # For reading what is already held
    select_new,  # For picking new and revised rows
)
from wrapkit.io import write_frame  # For writing frames to files
from wrapkit.log import package_logger  # For the package logger

from pybis.exceptions import BISError, BlockedError  # For the service errors
from pybis.frames import _to_tidy, _to_wide, _typed  # For the wide and tidy shapes
from pybis.incremental import (
    _LOOKBACK_DAYS,  # For the default look-back
    _apply_update,  # For merging fetched rows into the CSV
    _check_units,  # For refusing codes and names in one unit column
    _checked,  # For checking a stored extract's shape
    _comparable,  # For the column types of a given extract
    _cut_short,  # For the series that need more than the look-back window
    _dates,  # For a stored extract's first date
    _joined,  # For adding the earlier rows of those series
    _key_value,  # For the key and compared columns
    _left_behind,  # For stored rows left in an old unit
    _lookback_start,  # For the look-back start
    _names,  # For naming series in a message
    _numeric,  # For the numeric value columns
    _series,  # For the series of fetched rows
    _series_columns,  # For the columns that name them
    _series_key,  # For asking for several series at once
    _stored_rows,  # For reading a stored extract
    _warn_cut_short,  # For naming the series a query cuts
)
from pybis.keys import (
    _AGENCY,  # For the default agency
    _Flow,  # For the flow reference type
    _flow,  # For parsing flow references
    _key_text,  # For normalising key strings
    build_key,  # For building keys from values
)
from pybis.periods import _bound, _period_after, parse_period  # For period bound checks
from pybis.structure import (
    _actual_constraint,  # For the actual content constraint
    _availability,  # For reading availability
    _check_codes,  # For checking key codes
    _concept_name,  # For dimension concept names
    _find_component,  # For finding a dimension or attribute
    _json,  # For decoding structure messages
    _parse_dataflows,  # For reading the dataflow list
    _parse_structure,  # For reading a structure message
)

if TYPE_CHECKING:
    # Imported only for type checking; these names are used purely in annotations.
    import datetime as dt  # For the date argument types
    from collections.abc import Sequence  # For the query parameters type

    import polars as pl  # For the polars return type
    import requests  # For the session and response types
    from wrapkit.io import FrameFormat  # For the output format type

    from pybis.keys import KeySpec  # For the key argument type
    from pybis.structure import (
        Availability,  # For the availability type
        _Structure,  # For the structure type
    )


# Package name, also the logger name.
_PACKAGE = "pybis"

# Distribution name, for the polars install hint.
_DIST = "pybis-client"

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


# Accept header of structure queries (SDMX-JSON).
_STRUCTURE_JSON = "application/vnd.sdmx.structure+json"

# Accept headers of data queries: SDMX-CSV 2.0, with or without the labels
# of coded components. The API ignores the ``format`` parameter.
_CSV = "application/vnd.sdmx.data+csv;version=2.0.0"
_CSV_LABELS = f"{_CSV};labels=name"

# Retries: a 429 would mean the BIS wants fewer requests (its terms let it
# limit an IP address), and retrying would not help, so only server errors
# (and dropped connections) are retried.
_RETRY_POLICY = RetryPolicy(max_retries=2, statuses=frozenset({500, 502, 503, 504}))

# Headers of every request; the base class adds the User-Agent.
_GZIP = {"Accept-Encoding": "gzip"}


# The message of an SDMX-ML error answer.
_XML_TEXT = re.compile(r"<(?:\w+:)?Text[^>]*>(.*?)</(?:\w+:)?Text>", re.DOTALL)


# The start of the message of a 404 that means "the query matched nothing".
_NO_DATA = "No data"


# The package logger. As a library it only emits records; the NullHandler keeps
# them silent until an application (or the CLI) attaches a handler.
_log = package_logger(_PACKAGE)


def _error_text(resp: requests.Response) -> str:
    """
    This function extracts a short error message from a BIS error answer.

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
    This function tells whether a host refused a request with an HTML page.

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


def _blocked_message(name: str) -> str:
    """
    This function describes a request a host refused with an HTML page.

    Args:
        name (str): What was asked for.

    Returns:
        str: The message, with advice.
    """
    return (
        f"The BIS refused {name} (HTTP 403, an HTML page). The host may "
        "be challenging automated clients, or limiting this IP address "
        "(the BIS's terms allow it); wait before trying again."
    )


def _error_message(resp: requests.Response, name: str) -> str:
    """
    This function describes an HTTP error answer in one short line.

    Args:
        resp (requests.Response): The answer (status 400 or more).
        name (str): What was asked for.

    Returns:
        str: The message, with advice for a 429.
    """
    msg = f"BIS API error (HTTP {resp.status_code}) for {name}: {_error_text(resp)}"
    if resp.status_code == 429:  # ruff: ignore[magic-value-comparison] - HTTP 429
        msg += ". The BIS asks for fewer requests; wait before trying again."
    return msg


def _bulk_flow(flow: str, fmt: str) -> tuple[str, str]:
    """
    This function checks a bulk-file request and returns the dataflow id and file name.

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
    This function streams a bulk zip file's body to a file.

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
class BIS(BaseClient):
    """
    This class is a client for the BIS statistics API and the Data Portal's bulk files.

    One instance lists dataflows, describes their dimensions and codes, builds
    series keys, pulls data into typed DataFrames and downloads bulk files.
    Network access and retries are handled internally; every call goes to the
    service and no answer is stored on disk unless you ask for a file. No API
    key is needed. Use it as a context manager, or call :meth:`close`, to
    close a session the client created.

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

    distribution = _DIST
    project_url = "https://github.com/hmorao95/pybis-client"
    default_base_url = BASE_URL
    default_timeout = 60.0
    rate_limit = BIS_LIMIT
    # The API's budget; the bulk host has one of its own (``rate_limits``).
    throttle_key = _API_HOST
    # Every request to the bulk host, chosen by its URL, waits on that host's
    # budget (key ``data.bis.org``, derived from the entry's host).
    rate_limits = MappingProxyType({f"https://{_BULK_HOST}/": BIS_LIMIT})
    retry_policy = _RETRY_POLICY
    logger = _log
    error_class = BISError
    # Bodies are decoded here (UTF-8, without a byte-order mark).
    response_encoding = None
    # A caller's session keeps its own User-Agent, as it always has; the
    # client's is sent only when the session has requests' stock one.
    force_user_agent = False

    def __init__(
        self,
        timeout: float = 60.0,
        requests_per_second: float | None = None,
        max_retries: int = 2,
        session: requests.Session | None = None,
    ) -> None:
        """
        This method initialises the client; it performs no network access.

        Args:
            timeout (float): Per-request timeout in seconds.
            requests_per_second (float | None): Rate of network requests per
                host; ``None`` or ``0`` for :data:`BIS_LIMIT`. A faster rate
                raises :class:`RateLimitError` (from the throttle).
            max_retries (int): Retries for 5xx answers and transport errors.
            session (requests.Session | None): Optional pre-built HTTP session.
        """
        # BaseClient owns the session (closed by close() and ``with`` when it
        # created it), the User-Agent, the timeout, the retries and the
        # throttles of both hosts. It is given no cache folder: nothing is
        # stored on disk.
        super().__init__(
            timeout=timeout,
            requests_per_second=requests_per_second,
            max_retries=max_retries,
            session=session,
        )
        if session is None:
            # The client's own session carries the User-Agent itself.
            self.session.headers["User-Agent"] = self.user_agent
        # Per-client, in-memory memos of the dataflow list, structure
        # messages and codes with data (reference metadata); nothing is
        # written to disk.
        self._flows: pd.DataFrame | None = None
        self._structures: dict[tuple[str, str, str | None], _Structure] = {}
        self._with_data: dict[tuple[str, str, str | None], Availability | None] = {}

    # ------------------------------------------------------------------ #
    # HTTP
    # ------------------------------------------------------------------ #
    @override
    def _announce(
        self,
        method: str,
        label: str,
        pairs: list[tuple[str, Any]],
        body: object = None,
    ) -> None:
        """
        This method logs a request at DEBUG: ``HEAD <file>``, else the method, path and query.

        Args:
            method (str): The HTTP method.
            label (str): The path below the base URL, or the bulk file's name.
            pairs (list[tuple[str, Any]]): The query parameters (the API has
                no key, so none is secret).
            body (object): Always ``None``: every request is a GET or a HEAD.
        """
        if method == "HEAD":
            self.logger.debug("HEAD %s", label)
            return
        super()._announce(method, label, pairs, body)

    @override
    def _check(self, resp: requests.Response, label: str) -> None:
        """
        This method turns an error answer into an exception, except a 404.

        A 404 is left to the caller, which knows what it means there: no
        data for a query (an empty answer with ``missing_ok``), an unknown
        dataflow, or a bulk file the Data Portal does not offer. The body of
        a streamed answer is read only for a 403.

        Args:
            resp (requests.Response): The answer.
            label (str): What was asked for, for the message.

        Raises:
            BlockedError: If the host refused the request with an HTML page.
            BISError: If the answer is another HTTP error.
        """
        if _is_blocked(resp):
            raise BlockedError(_blocked_message(label))
        if resp.status_code < 400 or resp.status_code == 404:  # ruff: ignore[magic-value-comparison] - HTTP error statuses
            return
        raise BISError(_error_message(resp, label))

    def _request(
        self,
        path: str,
        params: Sequence[tuple[str, str]] = (),
        *,
        accept: str = _STRUCTURE_JSON,
        missing_ok: bool = False,
    ) -> str:
        """
        This method performs one GET below :data:`BASE_URL` and returns the body as text.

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
        :class:`BISError` (see :meth:`_check`).

        Returns:
            str: The body.

        Raises:
            BISError: If the answer is a 404 other than "No data" let pass.
        """
        resp = self._send(
            "GET",
            path,
            params=list(params),
            headers={**_GZIP, "Accept": accept},
            label=path,
        )
        if resp.status_code == 404:  # ruff: ignore[magic-value-comparison] - HTTP 404
            if missing_ok and _error_text(resp).startswith(_NO_DATA):
                _log.debug("No data for %s", path)
                return ""
            raise BISError(_error_message(resp, path))
        return resp.content.decode("utf-8-sig", errors="replace")

    def _bulk_get(self, name: str, *, stream: bool = False) -> requests.Response:
        """
        This method sends a GET for one bulk file of the Data Portal.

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
        resp = self._send(
            "GET",
            f"{BULK_URL}/{name}",
            headers=_GZIP,
            label=name,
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
        return resp

    def _bulk_head(self, name: str) -> requests.Response:
        """
        This method asks for the headers of one bulk file (HEAD, nothing downloaded).

        Waits its turn under :data:`BIS_LIMIT` (key ``data.bis.org``), and is
        retried like any other request.

        Args:
            name (str): The file name.

        Returns:
            requests.Response: The answer (status below 400).

        Raises:
            BISError: If the file does not exist or the host answers with an
                error.
        """
        resp = self._send(
            "HEAD",
            f"{BULK_URL}/{name}",
            headers=_GZIP,
            label=name,
        )
        if resp.status_code == 404:  # ruff: ignore[magic-value-comparison] - HTTP 404
            msg = f"The BIS Data Portal has no bulk file {name} (HTTP 404)."
            raise BISError(msg)
        return resp

    # ------------------------------------------------------------------ #
    # Browsing
    # ------------------------------------------------------------------ #
    def dataflows(self, search: str | None = None) -> pd.DataFrame:
        """
        This method lists the dataflows of the BIS statistics API.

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
        This method fetches (once per client) a dataflow's structure with its descendants.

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
        This method fetches (once per client) the codes with data of a whole dataflow.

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
        This method describes a dataflow's key: its dimensions in order.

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
        This method lists the codes of a dimension (or a coded attribute such as ``UNIT_MEASURE``).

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
        This method builds a series key for a dataflow from dimension values.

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
        This method resolves a dataflow and a key argument.

        The structure is fetched only for a mapping of dimension values. A key
        of wildcards only (``..``) is sent as ``all``: a part of dots is a step
        to another folder in an address, and would take the dataflow with it.

        Args:
            flow (str): The dataflow.
            key (KeySpec): A key string, a mapping or ``None``.

        Returns:
            tuple[_Flow, str]: The dataflow and the key.
        """
        ref = _flow(flow)
        text = ""
        if isinstance(key, Mapping):
            text = self.build_key(flow, key)
        elif key is not None:
            text = _key_text(key)
        if not text.strip("."):
            text = "all"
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
        This method asks what a dataflow, or a key of it, holds.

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
        This method returns when the Data Portal last rebuilt a dataflow's bulk file.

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
        This method downloads a dataflow's bulk file from the BIS Data Portal.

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
        This method runs one data query and returns the typed long frame.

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
        This method fetches data of a dataflow into a DataFrame.

        The default (long) frame has one row per series and observation:
        ``key`` (the dimension codes joined by dots, ``M.US``), each
        dimension's code and its label (``ref_area``, ``ref_area_label``,
        ...), the raw ``time_period`` label, ``date`` (the first day of the
        period), ``obs_value`` (float) and each attribute's code and, for
        coded attributes, its label (``unit_measure``, ``obs_status``,
        ``title``, ...), all as text under the BIS's ids in lower case. Rows
        are sorted by key, then date. ``date`` is ``datetime64[ns]``, or
        ``datetime64[us]`` when a period begins before September 1677 (the
        consumer prices of the United Kingdom, from 1661).

        ``wide=True`` pivots to ``date`` plus one column per series key;
        ``tidy=True`` returns the long shape shared with the other wrappers:
        ``date``, the key's dimensions, ``value`` and ``unit`` (the unit of
        measure with ``UNIT_MULT`` folded in: ``US dollar millions``). A
        dimension called ``VALUE`` (nominal or real, in ``WS_SPP``) is
        ``dim_value`` there.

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
        This method runs :meth:`data` for a pandas result, ignoring ``as_polars``.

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
        This method fetches with :meth:`data` and writes the result.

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
        This method fetches with :meth:`data` and writes a CSV.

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
        This method fetches with :meth:`data` and writes an Excel workbook (sheet ``data``).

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
        This method fetches with :meth:`data` and writes a Parquet file.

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
        This method fetches with :meth:`data` and writes JSON records (ISO dates).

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
        This method fetches only the observations missing from an already-extracted set.

        The file-free building block behind :meth:`update_csv`: it fetches with
        :meth:`data` and returns the rows whose key (series key and date; in
        the tidy shape the dimensions and date) is not in ``existing``, plus,
        with ``include_revisions``, rows whose values have since changed. Pass
        ``start`` to limit the fetch; a warning in the log names the series
        that are new to ``existing``, or have another unit than there, and
        whose earlier rows it leaves out.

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
            prior = _comparable(_checked(prior, source, tidy=tidy), values)
            added, moved = _cut_short(prior, fresh, _first_day(kwargs), tidy=tidy)
            _warn_cut_short(source, prior, [*added, *moved])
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
        This method incrementally updates a CSV with new and revised observations.

        On the first run the full extract is written. Later runs re-fetch a
        look-back window: from ``lookback_days`` (730 by default) before the
        earliest of the series' last stored dates. A series that the file
        does not hold yet, such as a country the BIS added since, is fetched
        from the file's first date (one more request), and so is a series that
        the BIS moved to another unit or base year under the same key. The
        rows are upserted on the key (series key and date; in the tidy shape
        the dimensions and date): new rows are appended, changed values
        overwrite stale ones, and stored history is kept. An unchanged file is
        left untouched. An explicit ``start`` replaces all of this, and a
        warning names the series it cuts. Use the same key, filters and
        ``labels`` setting on every run. The update is wrapkit's
        ``update_frame``: the file is sorted by the key and has the same bytes
        on every run, and a stored file with other columns, or a tidy one with
        unit codes where the run gives names, raises
        ``wrapkit.incremental.SchemaChangeError``.

        A new series is noticed by its values in the look-back window. One
        that ended before the window is not, and nothing says so: after
        widening the key, run once with the file's first date as ``start``.

        Each run is one data request, or two when series are read from the
        file's first date. To save it when nothing changed, check
        :meth:`last_updated` first.

        Args:
            path (str | Path): CSV to create or update in place.
            flow (str): The dataflow.
            key (KeySpec): The key.
            lookback_days (int): Days re-fetched before the earliest of the
                series' last stored dates; every 365 days are one calendar
                year.
            **kwargs (Any): Further :meth:`data` arguments (``start``,
                ``end``, ``tidy``, ``labels``, ...); not ``wide``.

        Returns:
            pd.DataFrame: The rows newly added or revised; empty when the file
            was already up to date.
        """
        path = Path(path)
        tidy = bool(kwargs.get("tidy"))
        _no_wide(kwargs)
        options = dict(kwargs)
        stored = path.exists() and path.stat().st_size > 0
        chosen = options.get("start") is not None
        if stored and not chosen:
            options["start"] = _lookback_start(path, lookback_days, tidy=tidy)
        fresh = self._fetch(flow, key, options)
        if fresh.empty:
            if stored:
                _log.info("%s is already up to date", path)
            else:
                _log.info("Nothing to write to %s", path)
            return fresh
        if stored:
            fresh = self._completed(path, flow, fresh, options, chosen=chosen)
        return _apply_update(path, fresh, tidy=tidy)

    def _completed(
        self,
        path: Path,
        flow: str,
        fresh: pd.DataFrame,
        options: Mapping[str, Any],
        *,
        chosen: bool,
    ) -> pd.DataFrame:
        """
        This method adds what the rows of a look-back window miss about a stored extract.

        Series that are new to the file, or that the BIS moved to another unit
        or base year under the same key, are fetched once more from the file's
        first date: the window alone would store a cut history, or one series
        in two units.

        Args:
            path (Path): The stored CSV.
            flow (str): The dataflow.
            fresh (pd.DataFrame): The rows of the window, not empty.
            options (Mapping[str, Any]): The :meth:`data` arguments they were
                fetched with.
            chosen (bool): Whether the caller chose the start. It is then
                kept, and a warning names the series it cuts.

        Returns:
            pd.DataFrame: The rows to store.
        """
        tidy = bool(options.get("tidy"))
        prior = _stored_rows(path)
        if set(prior.columns) != set(fresh.columns):
            return fresh  # left for update_frame to refuse
        if tidy:
            _check_units(path, prior, fresh, labels=options.get("labels", True))
        new, moved = _cut_short(prior, fresh, _first_day(options), tidy=tidy)
        wanted = [*new, *moved]
        if chosen:
            _warn_cut_short(path, prior, wanted)
        if chosen or not wanted:
            return fresh
        first = _dates(prior).min().date()
        if new:
            _log.info(
                "Series new to %s: %s. Reading them from %s on",
                path, _names(new), first,
            )  # fmt: skip
        if moved:
            _log.warning(
                "Series of %s with another unit or base year than before: %s. "
                "Reading them again from %s on",
                path, _names(moved), first,
            )  # fmt: skip
        more = self._fetch(flow, _series_key(wanted), {**options, "start": first})
        if more.empty:
            _warn_cut_short(path, prior, wanted)
            return fresh
        names = _series(more, _series_columns(more, tidy=tidy))
        _warn_cut_short(path, prior, sorted(set(wanted) - set(names)))
        fresh = _joined(fresh, more[names.isin(wanted)], tidy=tidy)
        if left := _left_behind(prior, fresh, moved, tidy=tidy):
            _log.warning(
                "%d stored rows of %s are not in the BIS's answer and stay in the "
                "old unit. If an end left them out, update once without it; "
                "otherwise delete them from the file to end this warning.",
                len(left), _names(sorted(set(left))),
            )  # fmt: skip
        return fresh


def _first_day(options: Mapping[str, Any]) -> pd.Timestamp | None:
    """
    This function returns the first day that the ``start`` of a query asks for.

    Args:
        options (Mapping[str, Any]): The :meth:`BIS.data` arguments.

    Returns:
        pd.Timestamp | None: The day, or ``None`` without a start.
    """
    label = _bound(options.get("start"), "start")
    return parse_period(label) if label else None


def _count(value: int | None, name: str) -> str | None:
    """
    This function checks an observation count.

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
    This function refuses the wide shape for incremental updates.

    Args:
        kwargs (Mapping[str, Any]): The :meth:`BIS.data` arguments.

    Raises:
        ValueError: If ``wide`` is set.
    """
    if kwargs.get("wide"):
        msg = "Incremental updates keep the long or tidy shape, not wide=True."
        raise ValueError(msg)

"""
This module provides fakes shared by the tests: an in-memory BIS service and a fake HTTP session.

The fake service answers with SDMX-JSON structure messages and SDMX-CSV
answers trimmed from the live service (``tests/fixtures``, see its
``NOTICE.md``).
"""

from __future__ import annotations  # For postponed evaluation of annotations

import csv  # For writing answers with quoted names
import io  # For the streamed body
from pathlib import Path  # For the fixtures folder
from typing import TYPE_CHECKING, Any, cast  # For type-only imports, Any and cast

import requests  # For the response and session types

from pybis import (
    BIS,  # For the client under test
    BISError,  # For the service error
    periods,  # For reading period labels
)
from pybis import client as client_module  # For the client's media types

if TYPE_CHECKING:
    from collections.abc import (
        Iterator,  # For the chunk iterator type
        Mapping,  # For the names of codes
    )

    import pytest  # For the monkeypatch type


FIXTURES = Path(__file__).parent / "fixtures"

CBPOL = "BIS,WS_CBPOL"
KEY = "M.US+GB"
MIXED = "D+Q+A.US+XM+JP"
_DIMS = ["FREQ", "REF_AREA"]

# A tiny zip file (made here, not BIS data) standing in for a bulk file.
_ZIP = b"PK\x03\x04" + b"\x00" * 60


def _load(name: str) -> str:
    """This function reads one fixture as text."""
    return (FIXTURES / name).read_text("utf-8")


# --------------------------------------------------------------------------- #
# A fake BIS service
# --------------------------------------------------------------------------- #
class FakeBis:
    """This class is an in-memory stand-in for the BIS statistics API."""

    def __init__(self) -> None:
        """This method sets up the fake."""
        self.data: dict[str, str] = {
            f"data/{CBPOL}/{KEY}": "cbpol_monthly.csv",
            f"data/{CBPOL}/{MIXED}": "cbpol_mixed.csv",
            "data/BIS,WS_EER/M.N.B.US+GB": "eer_attributes.csv",
        }
        self.revised = False
        self.calls: list[tuple[str, dict[str, str], str]] = []

    def data_calls(self) -> list[tuple[str, dict[str, str]]]:
        """This method returns the data requests so far."""
        return [(p, q) for p, q, _ in self.calls if p.startswith("data/")]

    def request(
        self,
        path: str,
        params: Any = (),
        *,
        accept: str = client_module._STRUCTURE_JSON,
        missing_ok: bool = False,
    ) -> str:
        """This method answers one request like the service would."""
        query = dict(params)
        self.calls.append((path, query, accept))
        if path == "dataflow/BIS/all/latest":
            return _load("dataflows.json")
        if path in {"dataflow/BIS/WS_CBPOL/latest", "dataflow/BIS/WS_CBPOL/1.0"}:
            return _load("structure_cbpol.json")
        if path == f"availableconstraint/{CBPOL}/all":
            return _load("available_cbpol.json")
        if path.startswith(f"availableconstraint/{CBPOL}/"):
            return _load("available_key.json")
        if path in self.data:
            name = self.data[path]
            if self.revised and name == "cbpol_monthly.csv":
                name = "cbpol_revised.csv"
            if accept == client_module._CSV and name == "cbpol_monthly.csv":
                name = "cbpol_monthly_codes.csv"
            return _load(name)
        if path.startswith("data/") and missing_ok:
            return ""
        msg = f"BIS API error (HTTP 404) for {path}: No Dataflow exists"
        raise BISError(msg)


class FakeResponse:
    """This class is a minimal stand-in for :class:`requests.Response`."""

    def __init__(
        self,
        status: int,
        text: str | bytes = "",
        headers: dict[str, str] | None = None,
    ) -> None:
        """This method sets up the fake."""
        self.status_code = status
        self.content = text if isinstance(text, bytes) else text.encode("utf-8")
        self.text = self.content.decode("utf-8", errors="replace")
        self.reason = "Reason"
        self.headers: dict[str, str] = headers or {}
        self.closed = False

    def iter_content(self, chunk_size: int = 1) -> Iterator[bytes]:
        """This method yields the body in chunks."""
        body = io.BytesIO(self.content)
        while chunk := body.read(min(chunk_size, 16)):
            yield chunk

    def close(self) -> None:
        """This method marks the answer closed."""
        self.closed = True


class FakeSession:
    """This class answers requests from a queue of responses and records the calls."""

    def __init__(self, *responses: FakeResponse) -> None:
        """This method sets up the fake."""
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []
        self.headers: dict[str, str] = {}

    def get(self, url: str, **kwargs: Any) -> FakeResponse:
        """This method returns the next queued response."""
        self.calls.append({"method": "GET", "url": url, **kwargs})
        return self.responses.pop(0)

    def request(self, method: str, url: str, **kwargs: Any) -> FakeResponse:
        """This method returns the next queued response (wrapkit sends a HEAD this way)."""
        self.calls.append({"method": method, "url": url, **kwargs})
        return self.responses.pop(0)


def _session_client(session: FakeSession, **kwargs: Any) -> BIS:
    """This function builds a client on a fake session (the throttle's sleeps are recorded)."""
    return BIS(session=cast("requests.Session", session), **kwargs)


# --------------------------------------------------------------------------- #
# A dataflow that applies the query
# --------------------------------------------------------------------------- #
class FakeFlow:
    """
    This class is one made-up dataflow whose answers follow the query, as the BIS's do.

    It keeps the series the key asks for and the periods that begin within
    ``startPeriod`` and ``endPeriod``, and answers in SDMX-CSV 2.0, with or
    without names, as the Accept header asks.

    Args:
        columns (str): The components, comma-separated: the dimensions,
            ``TIME_PERIOD``, ``OBS_VALUE``, then the attributes.
        rows (list[str]): The rows, comma-separated, in the same order.
        names (Mapping[str, str] | None): The names of codes; a code without
            one is its own name.
    """

    def __init__(
        self, columns: str, rows: list[str], names: Mapping[str, str] | None = None
    ) -> None:
        """This method sets up the fake."""
        self.columns = columns.split(",")
        self.rows = rows
        self.names = dict(names or {})
        self.calls: list[tuple[str, dict[str, str]]] = []

    def request(
        self,
        path: str,
        params: Any = (),
        *,
        accept: str = client_module._CSV_LABELS,
        missing_ok: bool = False,
    ) -> str:
        """This method answers one data request like the service would."""
        query = dict(params)
        key = path.rsplit("/", 1)[1]
        self.calls.append((key, query))
        dims = self.columns.index("TIME_PERIOD")
        asked = [] if key == "all" else key.split(".")
        kept = [
            cells
            for cells in (row.split(",") for row in self.rows)
            if _within(cells[dims], query)
            and all(
                not part or code in part.split("+")
                for part, code in zip(asked, cells[:dims], strict=False)
            )
        ]
        if not kept and missing_ok:
            return ""
        labels = accept == client_module._CSV_LABELS
        out = io.StringIO()
        writer = csv.writer(out, lineterminator="\n")
        lead = ["STRUCTURE", "STRUCTURE_ID", "ACTION"]
        writer.writerow([*lead, *self._cells(self.columns, None, labels=labels)])
        for cells in kept:
            filled = self._cells(cells, self.names, labels=labels)
            writer.writerow(["dataflow", "BIS:X(1.0)", "I", *filled])
        return out.getvalue()

    def _cells(
        self, cells: list[str], names: Mapping[str, str] | None, *, labels: bool
    ) -> list[str]:
        """This method puts a name after each code (in the header, the component's name)."""
        filled: list[str] = []
        for column, cell in zip(self.columns, cells, strict=True):
            filled.append(cell)
            if labels and column not in {"TIME_PERIOD", "OBS_VALUE"}:
                name = cell.replace("_", " ").capitalize()
                filled.append(name if names is None else names.get(cell, cell))
        return filled


def _within(label: str, query: dict[str, str]) -> bool:
    """This function tells whether a period begins within a query's bounds."""
    first = periods.parse_period(label)
    start, end = query.get("startPeriod"), query.get("endPeriod")
    return (start is None or first >= periods.parse_period(start)) and (
        end is None or first < periods._period_after(end)
    )


def _flow_client(monkeypatch: pytest.MonkeyPatch, flow: FakeFlow) -> BIS:
    """This function returns a client whose requests are answered by a made-up dataflow."""
    monkeypatch.setattr(
        BIS,
        "_request",
        lambda self, path, params=(), *, accept="", missing_ok=False: flow.request(
            path, params, accept=accept, missing_ok=missing_ok
        ),
    )
    return BIS()

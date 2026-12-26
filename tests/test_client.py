"""
This module tests :mod:`pybis.client`, never on the network.

The fake service is fed to the client by monkeypatching :meth:`BIS._request`
(the API's HTTP choke point), or a fake ``requests.Session`` is put
underneath it.
"""

from __future__ import annotations  # For postponed evaluation of annotations

import builtins  # For hiding polars from imports
import json  # For decoding structure bodies
import logging  # For capturing log lines
from pathlib import Path  # For the temporary file paths
from typing import TYPE_CHECKING, Any, cast  # For type-only imports, Any and cast

import numpy as np  # For numpy counts and NaN checks
import pandas as pd  # For timestamps and reading CSVs
import polars as pl  # For checking polars results
import pytest  # For monkeypatching, log capture, approx and raises
import requests  # For connection errors and session types
from wrapkit.http import Throttle  # For the shared throttle state
from wrapkit.incremental import SchemaChangeError  # For the column-change error
from wrapkit.testing import FakeResponse as WrapkitResponse  # For wrapkit's answers
from wrapkit.testing import FakeSession as WrapkitSession  # For wrapkit's fake session

from pybis import (
    BASE_URL,  # For the API root
    BIS,  # For the client under test
    BIS_LIMIT,  # For the request limit
    BULK_URL,  # For the bulk files folder
    BISError,  # For the service error
    BlockedError,  # For the blocked-request error
    RateLimitError,  # For the rate-limit error
    structure,  # For the code checks
)
from pybis import client as client_module  # For the media types and block check
from tests.fakes import (
    _DIMS,  # For the policy-rate dimensions
    _ZIP,  # For a canned zip body
    CBPOL,  # For the policy-rate dataflow
    KEY,  # For a series key
    MIXED,  # For a mixed-frequency key
    FakeBis,  # For the fake service type
    FakeFlow,  # For a dataflow that applies the query
    FakeResponse,  # For canned answers
    FakeSession,  # For a fake session
    _flow_client,  # For a client on such a dataflow
    _load,  # For reading fixtures
    _session_client,  # For a client on a fake session
)

if TYPE_CHECKING:
    pass


def test_dataflows(client: BIS, fake: FakeBis) -> None:
    """This function checks the dataflow list, with search, fetched once."""
    flows = client.dataflows()
    assert list(flows.columns) == ["agency", "flow", "version", "name"]
    assert len(flows) == 6
    tc = flows[flows["flow"].eq("WS_TC").to_numpy()].iloc[0]
    assert tc["agency"] == "BIS"
    assert tc["version"] == "2.0"
    assert tc["name"] == "Total credit"
    assert client.dataflows("exchange")["flow"].tolist() == ["WS_EER", "WS_XRU"]
    assert fake.calls == [
        (
            "dataflow/BIS/all/latest",
            {"detail": "allstubs"},
            client_module._STRUCTURE_JSON,
        )
    ]


def test_dimensions(client: BIS, fake: FakeBis) -> None:
    """This function checks the dimensions in key order, with concept names and code counts."""
    dims = client.dimensions("WS_CBPOL")
    assert dims["dimension"].tolist() == _DIMS
    assert dims["position"].tolist() == [1, 2]
    assert dims.iloc[1].to_dict() == {
        "position": 2,
        "dimension": "REF_AREA",
        "name": "Reference area",
        "codelist": "CL_BIS_GL_REF_AREA",
        "codes": 7,
        "with_data": 49,
    }
    client.dimensions(CBPOL)  # the same dataflow: remembered
    assert [c[:2] for c in fake.calls] == [
        ("dataflow/BIS/WS_CBPOL/latest", {"references": "descendants"}),
        (f"availableconstraint/{CBPOL}/all", {}),
    ]


def test_structure_parts(client: BIS) -> None:
    """This function checks the DSD, its code lists and attributes."""
    spec = client._structure(CBPOL)
    assert spec.name == "Central bank policy rates"
    assert spec.dimensions[1].codelist == ("BIS", "CL_BIS_GL_REF_AREA", "1.0")
    assert [a.id for a in spec.attributes][:2] == ["TIME_FORMAT", "OBS_STATUS"]


def test_codes(client: BIS) -> None:
    """This function checks that codes with data come by default, every code on request, and attributes too."""
    assert client.codes(CBPOL, "freq")["code"].tolist() == ["D", "M"]
    assert len(client.codes(CBPOL, "FREQ", with_data=False)) == 8
    assert client.codes(CBPOL, "ref_area", search="united")["code"].tolist() == [
        "GB",
        "US",
    ]
    assert "368" in client.codes(CBPOL, "unit_measure")["code"].tolist()
    with pytest.raises(ValueError, match="has no dimension 'country'"):
        client.codes(CBPOL, "country")
    with pytest.raises(ValueError, match="free text"):
        client.codes(CBPOL, "title")


def test_client_build_key_checks_codes(client: BIS) -> None:
    """This function checks that codes are checked against the code lists, with a hint for case."""
    assert client.build_key(CBPOL, {"ref_area": ["US", "GB"], "freq": "M"}) == KEY
    with pytest.raises(ValueError, match=r"'m' is not a code.*Did you mean 'M'"):
        client.build_key(CBPOL, {"freq": "m"})
    with pytest.raises(ValueError, match="'ZZ' is not a code of WS_CBPOL's REF_AREA"):
        client.build_key(CBPOL, {"ref_area": "ZZ"})
    spec = client._structure(CBPOL)
    structure._check_codes(spec._replace(codelists={}), "X.X")


# --------------------------------------------------------------------------- #
# Availability and updates
# --------------------------------------------------------------------------- #
def test_availability(client: BIS, fake: FakeBis) -> None:
    """This function checks the whole dataflow's availability: series count and codes with data."""
    avail = client.availability("WS_CBPOL")
    assert avail.flow == CBPOL
    assert avail.series is not None
    assert avail.series > 0
    assert "US" in avail.codes["REF_AREA"]
    assert avail.codes["FREQ"] == ("D", "M")
    assert fake.calls[-1][:2] == (f"availableconstraint/{CBPOL}/all", {})


def test_availability_of_a_key(client: BIS, fake: FakeBis) -> None:
    """This function checks that a key's availability is computed by the service."""
    avail = client.availability(CBPOL, KEY)
    assert avail.series == 2
    assert avail.codes == {"REF_AREA": ("GB", "US"), "FREQ": ("M",)}
    assert fake.calls[-1][0] == f"availableconstraint/{CBPOL}/{KEY}"
    client.availability(CBPOL, {"freq": "M", "ref_area": "US"})
    assert fake.calls[-1][0] == f"availableconstraint/{CBPOL}/M.US"


def test_availability_missing(client: BIS, monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that no actual constraint is an error; without one, every code is listed."""
    text = _load("available_cbpol.json").replace('"actual"', '"allowed"')
    monkeypatch.setattr(BIS, "_request", lambda *a, **k: text)
    with pytest.raises(BISError, match="no availability"):
        BIS().availability(CBPOL)
    structure = _load("structure_cbpol.json")
    monkeypatch.setattr(
        BIS,
        "_request",
        lambda self, path, *a, **k: structure if "dataflow" in path else text,
    )
    bis = BIS()
    assert bis.dimensions(CBPOL)["with_data"].isna().all()
    assert len(bis.codes(CBPOL, "freq")) == 8


# --------------------------------------------------------------------------- #
# Data
# --------------------------------------------------------------------------- #
def test_data_long_frame(client: BIS, fake: FakeBis) -> None:
    """This function checks the long frame: key, codes and labels, period, date, value, attributes."""
    frame = client.data(CBPOL, KEY, start="2026-07")
    assert list(frame.columns[:5]) == [
        "key",
        "freq",
        "freq_label",
        "ref_area",
        "ref_area_label",
    ]
    assert frame["key"].iloc[0] == "M.GB"
    assert frame["ref_area_label"].iloc[0] == "United Kingdom"
    us = frame[frame["ref_area"].eq("US").to_numpy()]
    assert us["time_period"].tolist() == [
        "2026-07",
        "2026-08",
        "2026-09",
        "2026-10",
        "2026-11",
    ]
    assert us["date"].iloc[0] == pd.Timestamp("2026-07-01")
    assert frame["obs_value"].dtype == "float64"
    assert us["obs_value"].iloc[-1] == pytest.approx(3.875)
    assert frame["unit_measure_label"].iloc[0] == "Per cent per year"
    assert "compilation_label" not in frame.columns  # free text: no label column
    assert frame["source_ref"].iloc[0] == "Bank of England"
    assert frame["obs_pre_break"].isna().all()
    assert fake.data_calls() == [(f"data/{CBPOL}/{KEY}", {"startPeriod": "2026-07"})]
    assert fake.calls[0][2] == client_module._CSV_LABELS
    assert len(fake.calls) == 1  # a key string: one request


def test_data_codes_only(client: BIS, fake: FakeBis) -> None:
    """This function checks that labels=False asks for plain SDMX-CSV 2.0 and has no label columns."""
    frame = client.data("WS_CBPOL", KEY, labels=False)
    assert not any(c.endswith("_label") for c in frame.columns)
    assert list(frame.columns[:3]) == ["key", "freq", "ref_area"]
    assert len(frame) == 10
    assert fake.calls[-1][2] == client_module._CSV


def test_data_mapping_key(client: BIS, fake: FakeBis) -> None:
    """This function checks that a mapping fetches the structure once, then the data."""
    values = {"freq": "M", "ref_area": ["US", "GB"]}
    assert len(client.data("WS_CBPOL", values)) == 10
    client.data("WS_CBPOL", values)
    assert [c[0] for c in fake.calls] == [
        "dataflow/BIS/WS_CBPOL/latest",
        f"data/{CBPOL}/{KEY}",
        f"data/{CBPOL}/{KEY}",
    ]


def test_data_pinned_version_and_counts(client: BIS, fake: FakeBis) -> None:
    """This function checks that a pinned version goes into the path; counts become parameters."""
    fake.data[f"data/{CBPOL},1.0/{KEY}"] = "cbpol_monthly.csv"
    client.data(
        f"{CBPOL},1.0", KEY, end="2026", first_n=cast("int", np.int64(2)), last_n=3
    )
    assert fake.data_calls()[-1] == (
        f"data/{CBPOL},1.0/{KEY}",
        {"endPeriod": "2026", "firstNObservations": "2", "lastNObservations": "3"},
    )


def test_data_all_series_warns(
    client: BIS, fake: FakeBis, caplog: pytest.LogCaptureFixture
) -> None:
    """This function checks that no key asks for 'all' with a warning; nothing matching is empty."""
    with caplog.at_level(logging.WARNING, logger="pybis"):
        assert client.data(CBPOL).empty
    assert "asking for every series" in caplog.text
    assert fake.data_calls()[-1][0] == f"data/{CBPOL}/all"
    assert client.data(CBPOL, "M.ZZ", tidy=True).empty
    assert client.data(CBPOL, "M.ZZ", wide=True).columns.tolist() == ["date"]


def test_data_argument_errors(client: BIS) -> None:
    """This function checks that bad bounds, counts and shapes are refused before any request."""
    with pytest.raises(ValueError, match="is after end"):
        client.data(CBPOL, KEY, start="2025-02", end="2025-01")
    with pytest.raises(ValueError, match="first_n must be a positive whole number"):
        client.data(CBPOL, KEY, first_n=0)
    with pytest.raises(ValueError, match="last_n must be a positive whole number"):
        client.data(CBPOL, KEY, last_n=True)
    with pytest.raises(ValueError, match="Pick one of wide"):
        client.data(CBPOL, KEY, wide=True, tidy=True)
    assert not client.data(CBPOL, KEY, start="2025-07", end="2026").empty


def test_mixed_frequencies_units(client: BIS) -> None:
    """This function checks days, quarters and years; a quoted label with a comma; a missing value."""
    frame = client.data(CBPOL, MIXED)
    assert frame["key"].tolist() == ["A.JP", "D.US", "Q.XM"]
    assert frame["date"].tolist() == [
        pd.Timestamp("2025-01-01"),
        pd.Timestamp("2026-11-03"),
        pd.Timestamp("2026-07-01"),
    ]
    assert frame["ref_area_label"].iloc[2] == "Euro area, members"
    assert np.isnan(frame["obs_value"].iloc[2])
    tidy = client.data(CBPOL, MIXED, tidy=True)
    assert tidy.columns.tolist() == ["date", "freq", "ref_area", "value", "unit"]
    assert tidy["unit"].tolist() == [
        "Per cent per year x 10^5",
        "Per cent per year",
        "US dollar millions",
    ]


def test_attribute_rows_are_spread(client: BIS) -> None:
    """This function checks that attribute-only rows fill the observations they describe, then go."""
    frame = client.data("WS_EER", "M.N.B.US+GB")
    assert frame["key"].tolist() == ["M.N.B.GB", "M.N.B.US"]
    assert frame["unit_measure"].tolist() == ["882", "882"]
    assert frame["unit_measure_label"].tolist() == ["Index, 2020 = 100"] * 2
    tidy = client.data("WS_EER", "M.N.B.US+GB", tidy=True)
    assert set(tidy["unit"]) == {"Index, 2020 = 100"}


def test_wide_and_tidy(client: BIS) -> None:
    """This function checks the wide shape (one column per key) and the tidy one (the shared long shape)."""
    wide = client.data(CBPOL, KEY, wide=True)
    assert wide.columns.tolist() == ["date", "M.GB", "M.US"]
    assert len(wide) == 5
    tidy = client.data(CBPOL, KEY, tidy=True)
    assert set(tidy["unit"]) == {"Per cent per year"}
    assert tidy["ref_area"].tolist()[:5] == ["GB"] * 5
    assert str(tidy["ref_area"].dtype) == "string"
    codes = client.data(CBPOL, KEY, tidy=True, labels=False)
    assert set(codes["unit"]) == {"368"}  # the code without labels


def test_polars_output(client: BIS) -> None:
    """This function checks that as_polars returns a polars frame."""
    frame = client.data(CBPOL, KEY, tidy=True, as_polars=True)
    assert isinstance(frame, pl.DataFrame)
    assert frame.height == 10


def test_polars_missing_gives_hint(
    client: BIS, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This function checks that without polars, the error names the extra."""
    real_import = builtins.__import__

    def fake_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "polars":
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    with pytest.raises(ImportError, match=r"pybis-client\[polars\]"):
        client.data(CBPOL, KEY, as_polars=True)


def test_request_headers_decoding_and_no_cache() -> None:
    """This function checks that User-Agent, gzip and the Accept header are sent; nothing is cached."""
    body = "﻿STRUCTURE,X\n"
    session = FakeSession(FakeResponse(200, body), FakeResponse(200, "{}"))
    bis = _session_client(session)
    params = [("startPeriod", "2024")]
    assert bis._request("data/X/all", params, accept=client_module._CSV) == body[1:]
    call = session.calls[0]
    assert call["url"] == f"{BASE_URL}/data/X/all"
    assert call["params"] == params
    assert call["timeout"] == pytest.approx(60.0)
    assert call["headers"]["Accept-Encoding"] == "gzip"
    assert call["headers"]["Accept"] == client_module._CSV
    assert "pybis-client" in call["headers"]["User-Agent"]  # the session had none
    bis._request("dataflow/BIS/all/latest")
    assert (
        session.calls[1]["headers"]["Accept"] == "application/vnd.sdmx.structure+json"
    )


def test_default_session() -> None:
    """This function checks that the default client's session sends the package User-Agent."""
    bis = BIS()
    assert "pybis-client" in str(bis.session.headers["User-Agent"])
    assert repr(bis) == "BIS(timeout=60.0)"
    assert repr(BIS(timeout=5)) == "BIS(timeout=5)"


def test_callers_session_keeps_its_user_agent() -> None:
    """This function checks that a caller's own User-Agent is kept; requests' stock one is replaced."""
    custom = WrapkitSession(WrapkitResponse(text="a"))
    custom.headers["User-Agent"] = "custom/1.0"
    BIS(session=custom)._request("dataflow/BIS/all/latest")
    assert "User-Agent" not in custom.calls[0][2]["headers"]
    stock = WrapkitSession(WrapkitResponse(text="b"))
    BIS(session=stock)._request("dataflow/BIS/all/latest")
    assert "pybis-client" in stock.calls[0][2]["headers"]["User-Agent"]


def test_close_and_context_manager(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that the client closes a session it made, never a caller's."""
    closed: list[bool] = []
    with BIS() as bis:
        monkeypatch.setattr(bis.session, "close", lambda: closed.append(True))
    assert closed
    theirs = WrapkitSession()
    with BIS(session=theirs):
        pass
    assert not theirs.closed


def test_request_lines_are_logged(caplog: pytest.LogCaptureFixture) -> None:
    """This function checks that GET lines carry the path and query; a HEAD line names the bulk file."""
    session = FakeSession(
        FakeResponse(200, "a"),
        FakeResponse(200, headers={"Last-Modified": "Wed, 02 Dec 2026 09:48:42 GMT"}),
    )
    bis = _session_client(session)
    with caplog.at_level(logging.DEBUG, logger="pybis"):
        bis._request("data/X/all", [("startPeriod", "2024")])
        bis.last_updated("WS_CBPOL")
    messages = [r.getMessage() for r in caplog.records]
    assert "GET data/X/all startPeriod=2024" in messages
    assert "HEAD WS_CBPOL_csv_col.zip" in messages


def test_head_waits_on_bulk_throttle_and_is_retried(sleeps: list[float]) -> None:
    """This function checks that a HEAD goes to the bulk host's budget and is retried after a 503."""
    session = FakeSession(
        FakeResponse(503, "busy"),
        FakeResponse(200, headers={"Last-Modified": "Wed, 02 Dec 2026 09:48:42 GMT"}),
    )
    bis = _session_client(session)
    assert bis.last_updated("WS_CBPOL") == pd.Timestamp("2026-12-02T09:48:42Z")
    assert [c["method"] for c in session.calls] == ["HEAD", "HEAD"]
    assert sleeps  # the retry waited
    bulk = bis._throttle_for(f"{BULK_URL}/x.zip")
    assert bulk is not bis._throttle
    assert bulk is bis._throttle_for(f"{BULK_URL}/y.zip")  # built once
    assert bis._throttle_for("data/X/all") is bis._throttle


def test_bulk_host_budget_keeps_its_key() -> None:
    """This function checks that the bulk host's budget is shared under ``data.bis.org``, as before."""
    bis = BIS()
    bulk = bis._throttle_for(f"{BULK_URL}/WS_CBPOL_csv_col.zip")
    assert bulk._state is Throttle(key="data.bis.org")._state
    assert bis._throttle._state is Throttle(key="stats.bis.org")._state
    assert bulk.limit == BIS_LIMIT
    assert bulk.within is None  # bulk requests do not count against the API
    # Any URL on the host is the host's, whatever its path or case.
    assert bis._throttle_for("https://Data.BIS.org/static/other") is bulk


def test_transport_error_is_raised_as_its_type() -> None:
    """This function checks that a dropped connection, once retries are spent, keeps its requests type."""
    session = WrapkitSession(requests.ConnectionError("down"))
    with pytest.raises(requests.ConnectionError, match="down"):
        BIS(session=session, max_retries=0)._request("data/X/Y")


def test_no_data_is_empty() -> None:
    """This function checks that a 404 'No data' is empty with missing_ok, an error without."""
    nothing = _load("no_data.xml")
    session = FakeSession(FakeResponse(404, nothing), FakeResponse(404, nothing))
    bis = _session_client(session)
    assert not bis._request("data/X/Y", missing_ok=True)
    with pytest.raises(
        BISError, match=r"HTTP 404\) for data/X/Y: No data for data query"
    ):
        bis._request("data/X/Y")


def test_http_errors_are_short() -> None:
    """This function checks that error answers become one short line, with advice where it helps."""
    session = FakeSession(
        FakeResponse(404, _load("no_dataflow.xml")),
        FakeResponse(429, "Too Many Requests"),
        FakeResponse(500, "<!DOCTYPE html><html></html>"),
        FakeResponse(400, '{"message": "Bad request"}'),
        FakeResponse(400, "{not json"),
        FakeResponse(502, ""),
    )
    bis = _session_client(session, max_retries=0)
    with pytest.raises(BISError, match="No Dataflow exists for query"):
        bis._request("data/BIS,WS_NOPE/all", missing_ok=True)
    with pytest.raises(BISError, match="asks for fewer requests"):
        bis._request("data/BIS,WS_CBPOL/all")
    with pytest.raises(BISError, match=r"HTTP 500\).*an HTML error page"):
        bis._request("data/BIS,WS_CBPOL/all")
    with pytest.raises(BISError, match=r"Bad request$"):
        bis._request("data/BIS,WS_CBPOL/all")
    with pytest.raises(BISError, match=r"not json$"):
        bis._request("data/BIS,WS_CBPOL/all")
    with pytest.raises(BISError, match=r"HTTP 502\).*Reason"):
        bis._request("data/BIS,WS_CBPOL/all")


def test_html_403_is_blocked() -> None:
    """This function checks that a 403 HTML page is a block, raised at once; an XML 403 is not."""
    session = FakeSession(FakeResponse(403, "<html>Just a moment...</html>"))
    with pytest.raises(BlockedError, match="limiting this IP address"):
        _session_client(session)._request("data/X/Y")
    assert len(session.calls) == 1
    xml = FakeResponse(
        403, "<?xml version='1.0'?><Error><Text>Forbidden</Text></Error>"
    )
    assert not client_module._is_blocked(cast("requests.Response", xml))
    assert not client_module._is_blocked(
        cast("requests.Response", FakeResponse(200, "<x>"))
    )


def test_server_errors_are_retried_but_429_is_not(sleeps: list[float]) -> None:
    """This function checks that a 503 is retried (each attempt throttled); a 429 is raised at once."""
    session = FakeSession(FakeResponse(503, "busy"), FakeResponse(200, "ok"))
    assert _session_client(session)._request("data/X/Y") == "ok"
    assert len(session.calls) == 2
    limited = FakeSession(FakeResponse(429, "slow down"), FakeResponse(200, "ok"))
    with pytest.raises(BISError, match="HTTP 429"):
        _session_client(limited, max_retries=2)._request("data/X/Y")
    assert len(limited.calls) == 1


def test_rate_limit_default_and_ceiling() -> None:
    """This function checks the rate: one a second by default; slower is kept, faster raises."""
    assert BIS_LIMIT.requests_per_second == 1
    assert BIS_LIMIT.interval == pytest.approx(1.0)
    assert "no published limit" in BIS_LIMIT.source
    assert "data.bis.org/help/legal" in BIS_LIMIT.source
    assert "2026-12-05" in BIS_LIMIT.source
    assert BIS()._throttle.interval == pytest.approx(1.0)
    slow = BIS(requests_per_second=0.5)
    assert slow._throttle.interval == pytest.approx(2.0)
    assert slow._throttle_for(f"{BULK_URL}/x.zip").interval == pytest.approx(2.0)
    assert BIS()._throttle_for(f"{BULK_URL}/x.zip").interval == pytest.approx(1.0)
    with pytest.raises(RateLimitError, match="exceeds the provider's limit"):
        BIS(requests_per_second=2.0)


@pytest.mark.parametrize("rate", [None, 0])
def test_rate_limit_cannot_be_disabled(rate: float | None) -> None:
    """This function checks that ``None`` and ``0`` mean the limit's rate, not "no throttle"."""
    assert BIS(requests_per_second=rate)._throttle.interval == pytest.approx(1.0)


def test_every_request_waits_on_shared_throttle(sleeps: list[float]) -> None:
    """This function checks that every API request waits; clients share one budget per host."""
    first = FakeSession(FakeResponse(200, "a"))
    second = FakeSession(FakeResponse(200, "b"), FakeResponse(200, "c"))
    assert _session_client(first)._request("dataflow/BIS/all/latest") == "a"
    assert not sleeps  # the first request never waits
    other = _session_client(second)
    assert other._request("dataflow/BIS/WS_CBPOL/latest") == "b"
    assert other._request("data/X/all") == "c"
    assert len(sleeps) == 2
    assert all(s == pytest.approx(1.0, abs=0.1) for s in sleeps)


def test_hosts_have_separate_budgets(sleeps: list[float]) -> None:
    """This function checks that the bulk host's first request does not wait behind the API's."""
    session = FakeSession(
        FakeResponse(200, "a"),
        FakeResponse(200, headers={"Last-Modified": "Wed, 02 Dec 2026 09:48:42 GMT"}),
    )
    bis = _session_client(session)
    bis._request("dataflow/BIS/all/latest")
    bis.last_updated("WS_CBPOL")
    assert not sleeps


def test_bulk_host_budget_is_shared_by_clients(sleeps: list[float]) -> None:
    """This function checks that two clients share the bulk host's budget: the second request waits."""
    stamp = {"Last-Modified": "Wed, 02 Dec 2026 09:48:42 GMT"}
    _session_client(FakeSession(FakeResponse(200, headers=stamp))).last_updated(
        "WS_CBPOL"
    )
    assert not sleeps
    _session_client(FakeSession(FakeResponse(200, headers=stamp))).last_updated(
        "WS_CBPOL"
    )
    assert sleeps == [pytest.approx(1.0, abs=0.1)]


# --------------------------------------------------------------------------- #
# Bulk files and update times
# --------------------------------------------------------------------------- #
def test_last_updated() -> None:
    """This function checks that last_updated reads the bulk file's Last-Modified header as UTC, by HEAD, downloading nothing."""
    session = FakeSession(
        FakeResponse(200, headers={"Last-Modified": "Wed, 02 Dec 2026 09:48:42 GMT"}),
        FakeResponse(200),
        FakeResponse(200, headers={"Last-Modified": "yesterday"}),
        FakeResponse(404, "Not Found"),
    )
    bis = _session_client(session)
    assert bis.last_updated("BIS,WS_CBPOL") == pd.Timestamp("2026-12-02T09:48:42Z")
    call = session.calls[0]
    assert call["method"] == "HEAD"
    assert call["url"] == f"{BULK_URL}/WS_CBPOL_csv_col.zip"
    assert bis.last_updated("WS_CBPOL") is None
    assert bis.last_updated("WS_CBPOL") is None
    with pytest.raises(BISError, match=r"no bulk file BIS_REL_CAL_csv_col.zip"):
        bis.last_updated("BIS_REL_CAL")


def test_bulk_to_memory() -> None:
    """This function checks that without a path, the zip comes back as bytes."""
    session = FakeSession(FakeResponse(200, _ZIP))
    body = _session_client(session).bulk("WS_CBPOL", "csv_col")
    assert body == _ZIP
    assert session.calls[0]["url"] == f"{BULK_URL}/WS_CBPOL_csv_col.zip"
    assert not session.calls[0].get("stream")


def test_bulk_to_path(tmp_path: Path) -> None:
    """This function checks that with a path, the zip is streamed there; a folder gets the file's name."""
    session = FakeSession(FakeResponse(200, _ZIP), FakeResponse(200, _ZIP))
    bis = _session_client(session)
    written = bis.bulk("WS_EER", "sdmx_edi", path=tmp_path / "eer.zip")
    assert written == tmp_path / "eer.zip"
    assert written.read_bytes() == _ZIP
    assert session.calls[0]["stream"] is True
    in_folder = bis.bulk("WS_CBPOL", path=tmp_path)
    assert in_folder == tmp_path / "WS_CBPOL_csv_flat.zip"
    assert not list(tmp_path.glob("*.part"))


def test_bulk_errors(tmp_path: Path) -> None:
    """This function checks that bad formats, missing files and non-zip answers are errors; no partial file."""
    bis = _session_client(FakeSession())
    with pytest.raises(ValueError, match="is not a bulk format"):
        bis.bulk("WS_CBPOL", "xlsx")
    session = FakeSession(
        FakeResponse(404, "Not Found"),
        FakeResponse(200, "<html>challenge</html>"),
        FakeResponse(200, "<html>challenge</html>"),
        FakeResponse(403, "<html>blocked</html>"),
    )
    bis = _session_client(session)
    with pytest.raises(BISError, match=r"no bulk file WS_CBTA_sdmx_edi.zip"):
        bis.bulk("WS_CBTA", "sdmx_edi")
    with pytest.raises(BISError, match="not a zip file"):
        bis.bulk("WS_CBPOL")
    with pytest.raises(BISError, match="not a zip file"):
        bis.bulk("WS_CBPOL", path=tmp_path / "x.zip")
    assert not list(tmp_path.iterdir())
    with pytest.raises(BlockedError):
        bis.bulk("WS_CBPOL")


# --------------------------------------------------------------------------- #
# Writers and incremental updates
# --------------------------------------------------------------------------- #
def test_writers(client: BIS, tmp_path: Path) -> None:
    """This function checks the CSV, Excel, Parquet and JSON writers."""
    assert client.to_csv(tmp_path / "a.csv", CBPOL, KEY).exists()
    assert client.to_excel(tmp_path / "a.xlsx", CBPOL, KEY, tidy=True).exists()
    assert client.to_parquet(tmp_path / "a.parquet", CBPOL, KEY, wide=True).exists()
    path = client.to_json(tmp_path / "a.json", CBPOL, KEY, as_polars=True)
    records = json.loads(path.read_text("utf-8"))
    assert records[0]["ref_area"] == "GB"


def test_new_observations(client: BIS, fake: FakeBis, tmp_path: Path) -> None:
    """This function checks that only new and revised rows come back."""
    prior = client.data(CBPOL, KEY)
    assert client.new_observations(prior, CBPOL, KEY).empty
    fake.revised = True
    new = client.new_observations(prior, CBPOL, KEY)
    assert sorted(new["time_period"]) == ["2026-11", "2026-12"]
    only_new = client.new_observations(prior, CBPOL, KEY, include_revisions=False)
    assert only_new["time_period"].tolist() == ["2026-12"]
    tidy = client.new_observations(tmp_path / "none.csv", CBPOL, KEY, tidy=True)
    assert len(tidy) == 11
    assert client.new_observations(prior, CBPOL, "M.ZZ").empty
    with pytest.raises(ValueError, match="no 'value' column"):
        client.new_observations(prior, CBPOL, KEY, tidy=True)


def test_update_csv_lookback(client: BIS, fake: FakeBis, tmp_path: Path) -> None:
    """This function checks that update_csv creates, then re-fetches a look-back window and upserts."""
    path = tmp_path / "policy.csv"
    assert len(client.update_csv(path, CBPOL, KEY, start="2026-07")) == 10
    assert fake.data_calls()[-1][1]["startPeriod"] == "2026-07"
    assert client.update_csv(path, CBPOL, KEY).empty  # nothing changed
    # The earliest last stored date is 2026-11-01; 730 days before it.
    assert fake.data_calls()[-1][1]["startPeriod"] == "2024-11-01"
    fake.revised = True
    changed = client.update_csv(path, CBPOL, KEY, lookback_days=30)
    assert fake.data_calls()[-1][1]["startPeriod"] == "2026-10-02"
    assert sorted(changed["time_period"]) == ["2026-11", "2026-12"]
    stored = pd.read_csv(path, dtype=str)
    assert len(stored) == 11
    revised = stored[stored["key"].eq("M.US") & stored["time_period"].eq("2026-11")]
    assert revised["obs_value"].tolist() == ["3.625"]


def test_update_csv_tidy_and_errors(client: BIS, tmp_path: Path) -> None:
    """This function checks tidy extracts, shape mismatches, empty answers and bad look-backs."""
    path = tmp_path / "tidy.csv"
    assert len(client.update_csv(path, CBPOL, KEY, tidy=True)) == 10
    assert client.update_csv(path, CBPOL, KEY, tidy=True).empty
    with pytest.raises(ValueError, match="no 'obs_value' column; is it a long extract"):
        client.update_csv(path, CBPOL, KEY)
    with pytest.raises(ValueError, match="not wide=True"):
        client.update_csv(path, CBPOL, KEY, wide=True)
    with pytest.raises(TypeError, match="whole number of days"):
        client.update_csv(path, CBPOL, KEY, tidy=True, lookback_days=cast("int", 1.5))
    with pytest.raises(ValueError, match="zero or more"):
        client.update_csv(path, CBPOL, KEY, tidy=True, lookback_days=-1)
    empty = tmp_path / "empty.csv"
    assert client.update_csv(empty, CBPOL, "M.ZZ").empty
    assert not empty.exists()
    assert client.update_csv(path, CBPOL, "M.ZZ", tidy=True).empty


def test_update_csv_refuses_other_columns(client: BIS, tmp_path: Path) -> None:
    """This function checks that a stored file with other columns raises and is left as it is."""
    path = tmp_path / "policy.csv"
    client.update_csv(path, CBPOL, KEY, start="2026-07")
    written = path.read_bytes()
    with pytest.raises(SchemaChangeError, match="lack"):
        client.update_csv(path, CBPOL, KEY, start="2026-07", labels=False)
    assert path.read_bytes() == written


def test_update_csv_sorted_and_reproducible(
    client: BIS, fake: FakeBis, tmp_path: Path
) -> None:
    """This function checks that the file is sorted by key and date and rewritten with the same bytes."""
    path = tmp_path / "policy.csv"
    client.update_csv(path, CBPOL, KEY, start="2026-07")
    stored = pd.read_csv(path, dtype=str)
    assert stored.equals(stored.sort_values(["key", "date"]).reset_index(drop=True))
    fake.revised = True
    client.update_csv(path, CBPOL, KEY, start="2026-07")
    other = tmp_path / "other.csv"
    client.update_csv(other, CBPOL, KEY, start="2026-07")
    assert other.read_bytes() == path.read_bytes()
    assert b"\r\n" not in path.read_bytes()


# --------------------------------------------------------------------------- #
# Made-up dataflows
# --------------------------------------------------------------------------- #
_INDEX = "BIS,WS_X"
_COLUMNS = "FREQ,REF_AREA,TIME_PERIOD,OBS_VALUE,UNIT_MEASURE,UNIT_MULT"
_NAMES = {
    "628": "Index, 2010 = 100",
    "882": "Index, 2020 = 100",
    "368": "Per cent per year",
}


def _years(area: str, first: int, last: int, unit: str = "628") -> list[str]:
    """This function returns made-up annual rows of one area; the later base is a fifth lower."""
    factor = 0.8 if unit == "882" else 1.0
    return [
        f"A,{area},{y},{round((100 + y - 1990) * factor, 2)},{unit},0"
        for y in range(first, last + 1)
    ]


# --------------------------------------------------------------------------- #
# What an update reads again
# --------------------------------------------------------------------------- #
def _stored(path: Path, area: str) -> dict[int, float]:
    """This function returns the stored values of one area by year."""
    stored = pd.read_csv(path, keep_default_na=False)
    mine = stored[stored["ref_area"].eq(area).to_numpy()]
    value = "obs_value" if "obs_value" in stored.columns else "value"
    years = mine["date"].str[:4].astype(int)
    return dict(zip(years, mine[value].astype(float), strict=True))


@pytest.mark.parametrize("tidy", [False, True])
def test_update_csv_completes_a_new_series(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, tidy: bool
) -> None:
    """This function checks that a series new to the file is fetched from the file's first date."""
    flow = FakeFlow(_COLUMNS, [*_years("US", 1995, 2024), *_years("GB", 1995, 2024)])
    client = _flow_client(monkeypatch, flow)
    path = tmp_path / "index.csv"
    client.update_csv(path, _INDEX, "A.", tidy=tidy)
    # The BIS adds Namibia (NA, a code and not a missing value) and a year.
    flow.rows = [*_years("US", 1995, 2025), *_years("NA", 1990, 2025)]
    changed = client.update_csv(path, _INDEX, "A.", tidy=tidy)
    assert list(_stored(path, "NA")) == list(range(1995, 2026))
    assert list(_stored(path, "GB")) == list(range(1995, 2025))
    assert len(changed) == 32  # the new area, and one more year of an old one
    assert flow.calls[-1] == ("A.NA", {"startPeriod": "1995-01-01"})
    assert len(flow.calls) == 3
    assert client.update_csv(path, _INDEX, "A.", tidy=tidy).empty
    assert len(flow.calls) == 4  # nothing new: one request


def test_update_csv_completes_a_new_series_the_service_does_not_repeat(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """This function checks that a new series which cannot be fetched alone is named in a warning."""
    flow = FakeFlow(_COLUMNS, _years("US", 1995, 2024))
    client = _flow_client(monkeypatch, flow)
    path = tmp_path / "index.csv"
    client.update_csv(path, _INDEX, tidy=True)
    flow.rows += _years("GB", 1995, 2024)
    answer = flow.request
    monkeypatch.setattr(
        flow,
        "request",
        lambda path, *a, **k: "" if path.endswith("A.GB") else answer(path, *a, **k),
    )
    client.update_csv(path, _INDEX, tidy=True)
    assert min(_stored(path, "GB")) > 1995
    assert "A.GB" in caplog.text
    assert "start='1995-01-01'" in caplog.text


def test_an_explicit_start_that_cuts_a_new_series_is_reported(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """This function checks that a chosen start is kept, with a warning that names the series it cuts."""
    flow = FakeFlow(_COLUMNS, _years("US", 1995, 2024))
    client = _flow_client(monkeypatch, flow)
    path = tmp_path / "index.csv"
    client.update_csv(path, _INDEX, "A.", tidy=True)
    flow.rows += _years("GB", 1995, 2024)
    new = client.new_observations(path, _INDEX, "A.", start="2023", tidy=True)
    assert len(new) == 2
    assert "A.GB" in caplog.text
    caplog.clear()
    client.update_csv(path, _INDEX, "A.", start="2023", tidy=True)
    assert list(_stored(path, "GB")) == [2023, 2024]
    assert len(flow.calls) == 3
    assert "A.GB" in caplog.text
    assert "start='1995-01-01'" in caplog.text
    caplog.clear()
    client.update_csv(path, _INDEX, "A.", start="1995", tidy=True)
    assert list(_stored(path, "GB")) == list(range(1995, 2025))
    assert not caplog.records


@pytest.mark.parametrize("tidy", [False, True])
def test_update_csv_reads_a_rebased_series_again(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    *,
    tidy: bool,
) -> None:
    """This function checks that a series moved to another base year is not stored half on each."""
    rows = [*_years("US", 2000, 2024), *_years("GB", 2000, 2024)]
    flow = FakeFlow(_COLUMNS, rows, _NAMES)
    client = _flow_client(monkeypatch, flow)
    path = tmp_path / "index.csv"
    client.update_csv(path, _INDEX, "A.", tidy=tidy)
    flow.rows = [*_years("US", 2000, 2025, "882"), *_years("GB", 2000, 2025)]
    client.update_csv(path, _INDEX, "A.", tidy=tidy)
    rebased = client.data(_INDEX, "A.US")["obs_value"].tolist()
    assert list(_stored(path, "US").values()) == rebased
    assert flow.calls[2] == ("A.US", {"startPeriod": "2000-01-01"})
    assert "A.US" in caplog.text
    assert "A.GB" not in caplog.text
    caplog.clear()
    # A start of the caller's own mixes the bases with a warning; the next
    # ordinary run repairs the file.
    flow.rows = _years("GB", 2000, 2025, "882")
    client.update_csv(path, _INDEX, "A.GB", tidy=tidy, start="2024")
    assert "A.GB" in caplog.text
    client.update_csv(path, _INDEX, "A.GB", tidy=tidy)
    assert _stored(path, "GB") == _stored(path, "US")


def test_rebased_rows_the_service_no_longer_sends_are_reported(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """This function checks that rows which only the old base had are counted in a warning."""
    flow = FakeFlow(_COLUMNS, _years("US", 2000, 2024), _NAMES)
    client = _flow_client(monkeypatch, flow)
    path = tmp_path / "index.csv"
    client.update_csv(path, _INDEX)
    flow.rows = _years("US", 2005, 2025, "882")
    client.update_csv(path, _INDEX)
    assert "5 stored rows of A.US" in caplog.text


def test_rebased_rows_after_a_chosen_end_are_repaired_without_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """This function checks that rows which an end leaves in the old unit are reported, and repaired later."""
    flow = FakeFlow(_COLUMNS, _years("US", 2000, 2025), _NAMES)
    client = _flow_client(monkeypatch, flow)
    path = tmp_path / "index.csv"
    client.update_csv(path, _INDEX, "A.US")
    flow.rows = _years("US", 2000, 2025, "882")
    client.update_csv(path, _INDEX, "A.US", end="2024")
    assert "1 stored rows of A.US" in caplog.text
    assert "update once without it" in caplog.text
    client.update_csv(path, _INDEX, "A.US")
    assert set(pd.read_csv(path)["unit_measure"]) == {882}


def test_update_csv_reads_two_full_years_across_a_29_february(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """This function checks that a revised year is stored when the two years hold a leap day."""
    flow = FakeFlow(_COLUMNS, _years("US", 2000, 2025), _NAMES)
    client = _flow_client(monkeypatch, flow)
    path = tmp_path / "index.csv"
    client.update_csv(path, _INDEX, "A.US")
    flow.rows = [r.replace("A,US,2023,133.0", "A,US,2023,150") for r in flow.rows]
    client.update_csv(path, _INDEX, "A.US")
    assert flow.calls[-1][1] == {"startPeriod": "2023-01-01"}
    assert _stored(path, "US")[2023] == 150


def test_ordinary_revisions_stay_one_request(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """This function checks that revised values alone do not make update_csv read a series again."""
    flow = FakeFlow(_COLUMNS, _years("US", 2000, 2024), _NAMES)
    client = _flow_client(monkeypatch, flow)
    path = tmp_path / "index.csv"
    client.update_csv(path, _INDEX, "A.US", tidy=True)
    flow.rows = [*flow.rows[:-1], "A,US,2024,150,628,0"]
    assert len(client.update_csv(path, _INDEX, "A.US", tidy=True)) == 1
    assert len(flow.calls) == 2
    assert not caplog.records


@pytest.mark.parametrize("labels", [False, True])
def test_update_csv_refuses_the_other_labels_setting_in_a_tidy_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, labels: bool
) -> None:
    """This function checks that a tidy file does not get unit codes in some rows and names in others."""
    rows = [*_years("US", 2000, 2024, "368"), "A,GB,2024,1,USD,9"]
    names = {**_NAMES, "USD": "US dollar"}
    client = _flow_client(monkeypatch, FakeFlow(_COLUMNS, rows, names))
    path = tmp_path / "index.csv"
    client.update_csv(path, _INDEX, "A.US", tidy=True, labels=labels)
    written = path.read_bytes()
    with pytest.raises(SchemaChangeError, match=f"Use labels={labels}"):
        client.update_csv(path, _INDEX, "A.US", tidy=True, labels=not labels)
    with pytest.raises(SchemaChangeError, match="'368'"):
        client.update_csv(
            path, _INDEX, "A.US", tidy=True, labels=not labels, start="2024"
        )
    assert path.read_bytes() == written
    # A file that already holds both is refused with either setting.
    other = client.data(_INDEX, "A.US", start="2023", tidy=True, labels=not labels)
    mixed = pd.concat([pd.read_csv(path, dtype=str).iloc[:-2], other.astype(str)])
    mixed.to_csv(path, index=False)
    for setting in (True, False):
        with pytest.raises(SchemaChangeError, match="delete the file"):
            client.update_csv(path, _INDEX, "A.US", tidy=True, labels=setting)
    # A multiplier follows a code (USD billions) as it follows a name.
    money = tmp_path / "money.csv"
    client.update_csv(money, _INDEX, "A.GB", tidy=True, labels=labels)
    with pytest.raises(SchemaChangeError, match="'USD billions'"):
        client.update_csv(money, _INDEX, "A.GB", tidy=True, labels=not labels)
    assert client.update_csv(money, _INDEX, "A.GB", tidy=True, labels=labels).empty


# --------------------------------------------------------------------------- #
# A dimension called VALUE, and days before 1677
# --------------------------------------------------------------------------- #
_PRICES = "FREQ,REF_AREA,VALUE,UNIT_MEASURE,TIME_PERIOD,OBS_VALUE,UNIT_MULT"


@pytest.mark.parametrize("labels", [False, True])
def test_tidy_with_a_dimension_called_value(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, labels: bool
) -> None:
    """This function checks that nominal and real property prices stay two series in the tidy shape."""
    rows = [
        f"Q,US,{kind},628,2026-Q{quarter},{price + quarter},0"
        for kind, price in (("N", 200), ("R", 140))
        for quarter in (1, 2)
    ]
    flow = FakeFlow(_PRICES, rows, {"N": "Nominal", "R": "Real", **_NAMES})
    client = _flow_client(monkeypatch, flow)
    frame = client.data("WS_SPP", "Q.US..628", tidy=True, labels=labels)
    assert list(frame.columns) == [
        "date", "freq", "ref_area", "dim_value", "unit_measure", "value", "unit",
    ]  # fmt: skip
    assert frame["dim_value"].tolist() == ["N", "N", "R", "R"]
    assert frame["value"].tolist() == [201, 202, 141, 142]
    path = tmp_path / "prices.csv"
    options: dict[str, Any] = {"tidy": True, "labels": labels}
    assert len(client.update_csv(path, "WS_SPP", "Q.US..628", **options)) == 4
    assert client.update_csv(path, "WS_SPP", "Q.US..628", **options).empty
    flow.rows = [*rows[:3], "Q,US,R,628,2026-Q2,150,0", "Q,GB,R,628,2026-Q2,90,0"]
    changed = client.update_csv(path, "WS_SPP", "Q...628", **options)
    assert changed["value"].tolist() == [90, 150]
    assert client.new_observations(path, "WS_SPP", "Q...628", **options).empty
    assert pd.read_csv(path)["value"].tolist() == [90, 201, 202, 141, 150]
    # The long and the wide shape keep the BIS's name.
    assert client.data("WS_SPP", labels=labels)["value"].unique().tolist() == ["R", "N"]


@pytest.mark.parametrize("shape", [{}, {"tidy": True}, {"wide": True}])
def test_periods_before_1677(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, shape: dict[str, Any]
) -> None:
    """This function checks that a series from 1661 comes back whole, beside one that begins later."""
    rows = [*_years("GB", 1661, 2024), *_years("US", 1774, 2024)]
    client = _flow_client(monkeypatch, FakeFlow(_COLUMNS, rows, _NAMES))
    frame = client.data(_INDEX, "A.GB", **shape)
    assert len(frame) == 364
    assert frame["date"].iloc[0] == pd.Timestamp("1661-01-01")
    assert frame["date"].is_monotonic_increasing
    both = client.data(_INDEX, "A.", **shape)
    assert len(both) == (364 if "wide" in shape else 364 + 251)
    early = client.data(_INDEX, "A.GB", start="1661", end="1700", **shape)
    assert len(early) == 40
    assert client.data(_INDEX, "A.US", **shape)["date"].dtype == "datetime64[ns]"
    polars = client.data(_INDEX, "A.GB", as_polars=True, **shape)
    assert polars["date"][0].year == 1661
    path = client.to_csv(tmp_path / "prices.csv", _INDEX, "A.GB", **shape)
    assert "1661-01-01" in path.read_text("utf-8")


@pytest.mark.parametrize("tidy", [False, True])
def test_update_csv_with_periods_before_1677(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, tidy: bool
) -> None:
    """This function checks that a file which begins in 1661 is updated, and completed, like any other."""
    flow = FakeFlow(_COLUMNS, _years("GB", 1661, 2024), _NAMES)
    client = _flow_client(monkeypatch, flow)
    path = tmp_path / "prices.csv"
    assert len(client.update_csv(path, _INDEX, "A.", tidy=tidy)) == 364
    assert client.update_csv(path, _INDEX, "A.", tidy=tidy).empty
    assert flow.calls[-1][1] == {"startPeriod": "2022-01-01"}
    flow.rows = [*_years("GB", 1661, 2025), *_years("SE", 1661, 2025)]
    assert len(client.update_csv(path, _INDEX, "A.", tidy=tidy)) == 366
    assert flow.calls[-1] == ("A.SE", {"startPeriod": "1661-01-01"})
    assert _stored(path, "SE") == _stored(path, "GB")
    assert client.new_observations(path, _INDEX, "A.", tidy=tidy).empty


# --------------------------------------------------------------------------- #
# Keys of wildcards, and extracts read by pandas
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("key", ["..", ".", " . . "])
def test_a_key_of_wildcards_asks_for_every_series(
    client: BIS, fake: FakeBis, caplog: pytest.LogCaptureFixture, key: str
) -> None:
    """This function checks that a key of dots only does not reach the address, where dots are a folder."""
    client.data("WS_LONG_CPI", key)
    assert fake.calls[-1][0] == "data/BIS,WS_LONG_CPI/all"
    assert "every series" in caplog.text
    client.availability(CBPOL, key)
    assert fake.calls[-1][0] == f"availableconstraint/{CBPOL}/all"


def test_an_empty_mapping_asks_for_every_series(client: BIS, fake: FakeBis) -> None:
    """This function checks that a mapping without dimension values is sent as 'all'."""
    client.data(CBPOL, {})
    assert fake.calls[-1][0] == f"data/{CBPOL}/all"
    client.data(CBPOL, {"freq": "M"})
    assert fake.calls[-1][0] == f"data/{CBPOL}/M."


@pytest.mark.parametrize("tidy", [False, True])
@pytest.mark.parametrize("labels", [False, True])
@pytest.mark.parametrize(
    "options",
    [
        {},
        {"dtype": str},
        {"keep_default_na": False},
        {"dtype": str, "keep_default_na": False},
    ],
)
def test_new_observations_takes_a_frame_read_by_pandas(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    options: dict[str, Any],
    *,
    labels: bool,
    tidy: bool,
) -> None:
    """This function checks that codes read as numbers, or values read as text, are not revisions."""
    rows = [f"{row},4" for row in _years("US", 2020, 2024, "368")]
    # No code for the decimals here: pandas reads the others as 4.0. Namibia's
    # code is a missing value to pandas, unless told otherwise.
    rows += [f"A,{'NA' if 'keep_default_na' in options else 'GB'},2024,1.5,368,0,"]
    flow = FakeFlow(f"{_COLUMNS},DECIMALS", rows, _NAMES)
    client = _flow_client(monkeypatch, flow)
    path = client.to_csv(tmp_path / "rates.csv", _INDEX, tidy=tidy, labels=labels)
    prior = pd.read_csv(path, **options)
    shape: dict[str, Any] = {"tidy": tidy, "labels": labels}
    assert client.new_observations(prior, _INDEX, **shape).empty
    flow.rows = [*rows[:4], "A,US,2024,9.5,368,0,4", rows[5]]
    new = client.new_observations(prior, _INDEX, **shape)
    assert new["value" if tidy else "obs_value"].tolist() == [9.5]

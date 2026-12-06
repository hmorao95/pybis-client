"""Unit tests for :mod:`pybis`.

The tests never touch the network: a small in-memory BIS service answers the
client with SDMX-JSON structure messages and SDMX-CSV answers trimmed from
the live service (``tests/fixtures``, see its ``NOTICE.md``). It is fed to
the client by monkeypatching :meth:`BIS._request` (the API's HTTP choke
point), or a fake ``requests.Session`` is put underneath it.
"""

from __future__ import annotations

import builtins
import datetime as dt
import io
import json
import logging
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import fire
import numpy as np
import pandas as pd
import polars as pl
import pytest
import requests

from pybis import (
    BASE_URL,
    BIS,
    BIS_LIMIT,
    BULK_URL,
    BISError,
    BlockedError,
    RateLimitError,
    build_key,
    core,
    parse_period,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

FIXTURES = Path(__file__).parent / "fixtures"

CBPOL = "BIS,WS_CBPOL"
KEY = "M.US+GB"
MIXED = "D+Q+A.US+XM+JP"
_DIMS = ["FREQ", "REF_AREA"]

# A tiny zip file (made here, not BIS data) standing in for a bulk file.
_ZIP = b"PK\x03\x04" + b"\x00" * 60


def _load(name: str) -> str:
    """Read one fixture as text."""
    return (FIXTURES / name).read_text("utf-8")


# --------------------------------------------------------------------------- #
# A fake BIS service
# --------------------------------------------------------------------------- #
class FakeBis:
    """An in-memory stand-in for the BIS statistics API."""

    def __init__(self) -> None:
        """Set up the fake."""
        self.data: dict[str, str] = {
            f"data/{CBPOL}/{KEY}": "cbpol_monthly.csv",
            f"data/{CBPOL}/{MIXED}": "cbpol_mixed.csv",
            "data/BIS,WS_EER/M.N.B.US+GB": "eer_attributes.csv",
        }
        self.revised = False
        self.calls: list[tuple[str, dict[str, str], str]] = []

    def data_calls(self) -> list[tuple[str, dict[str, str]]]:
        """The data requests so far."""
        return [(p, q) for p, q, _ in self.calls if p.startswith("data/")]

    def request(
        self,
        path: str,
        params: Any = (),
        *,
        accept: str = core._STRUCTURE_JSON,
        missing_ok: bool = False,
    ) -> str:
        """Answer one request like the service would."""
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
            if accept == core._CSV and name == "cbpol_monthly.csv":
                name = "cbpol_monthly_codes.csv"
            return _load(name)
        if path.startswith("data/") and missing_ok:
            return ""
        msg = f"BIS API error (HTTP 404) for {path}: No Dataflow exists"
        raise BISError(msg)


@pytest.fixture(autouse=True)
def _close_cli_log_handlers() -> Iterator[None]:
    """Remove the handlers a CLI run attached, so no log file stays open."""
    yield
    logger = logging.getLogger("pybis")
    for handler in list(logger.handlers):
        if getattr(handler, core._CLI_HANDLER_FLAG, False):
            logger.removeHandler(handler)
            handler.close()
    logger.setLevel(logging.NOTSET)


@pytest.fixture
def fake() -> FakeBis:
    """The fake service behind the ``client`` fixture."""
    return FakeBis()


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, fake: FakeBis) -> BIS:
    """A client answered by the fake service."""
    monkeypatch.setattr(
        BIS,
        "_request",
        lambda self, path, params=(), *, accept=core._STRUCTURE_JSON, missing_ok=False: (
            fake.request(path, params, accept=accept, missing_ok=missing_ok)
        ),
    )
    return BIS()


# --------------------------------------------------------------------------- #
# Periods
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("label", "expected"),
    [
        ("2025", "2025-01-01"),
        ("2025-A1", "2025-01-01"),
        ("2026-S1", "2026-01-01"),
        ("2026-s2", "2026-07-01"),
        ("2024-Q3", "2024-07-01"),
        ("2025-12", "2025-12-01"),
        ("2025-M03", "2025-03-01"),
        ("2026-W43", "2026-10-19"),
        ("2026-11-03", "2026-11-03"),
    ],
)
def test_parse_period(label: str, expected: str) -> None:
    """Each frequency's label maps to the first day of its period."""
    assert parse_period(label) == pd.Timestamp(expected)


@pytest.mark.parametrize("label", ["2024-13", "2024Q2", "2025-W53", "2024-02-30", "24"])
def test_parse_period_rejects(label: str) -> None:
    """Labels that are not periods are rejected."""
    with pytest.raises(ValueError, match="Cannot parse period"):
        parse_period(label)


def test_bounds() -> None:
    """Bounds keep their labels; dates become ISO days."""
    assert core._bound(None, "start") is None
    assert core._bound(" 2024-q2 ", "start") == "2024-Q2"
    assert core._bound(dt.date(2024, 6, 3), "start") == "2024-06-03"
    assert (
        core._bound(dt.datetime(2024, 6, 3, 15, 0, tzinfo=dt.UTC), "end")
        == "2024-06-03"
    )
    with pytest.raises(ValueError, match=r"end='June' is not a period"):
        core._bound("June", "end")
    assert core._period_after("2024-Q4") == pd.Timestamp("2025-01-01")


# --------------------------------------------------------------------------- #
# Dataflows and keys
# --------------------------------------------------------------------------- #
def test_flow_references() -> None:
    """Bare ids belong to BIS; AGENCY,ID and AGENCY,ID,VERSION; case is kept."""
    bare = core._flow("WS_CBPOL")
    assert bare == core._Flow("BIS", "WS_CBPOL", None)
    assert bare.text() == CBPOL
    assert bare.structure_path() == "BIS/WS_CBPOL/latest"
    assert core._flow(" BIS , WS_CBPOL ").text() == CBPOL
    pinned = core._flow("BIS,WS_TC,2.0")
    assert pinned.version == "2.0"
    assert pinned.text() == "BIS,WS_TC,2.0"
    assert pinned.structure_path() == "BIS/WS_TC/2.0"
    assert core._flow("BIS,WS_CBPOL,latest").version is None
    with pytest.raises(ValueError, match="is not a dataflow reference"):
        core._flow("BIS/WS_CBPOL")


def test_build_key() -> None:
    """Keys follow the dimension order; missing dimensions are wildcards."""
    assert build_key(_DIMS, {"ref_area": ["US", "GB"], "Freq": "M"}) == "M.US+GB"
    assert build_key(_DIMS, {"ref_area": "US", "freq": None}) == ".US"
    assert build_key(["A", "B"], {"a": 5, "b": np.int64(7)}) == "5.7"
    assert build_key(_DIMS, {}) == "."
    with pytest.raises(ValueError, match=r"Unknown dimension\(s\) COUNTRY"):
        build_key(_DIMS, {"country": "US"})


def test_key_text() -> None:
    """Key strings lose blanks; 'all' means every series; bad characters fail."""
    assert core._key_text(" M.US ") == "M.US"
    assert core._key_text("") == "all"
    assert core._key_text("ALL") == "all"
    with pytest.raises(ValueError, match="is not a series key"):
        core._key_text("M/../US")


def test_dataflows(client: BIS, fake: FakeBis) -> None:
    """The dataflow list, with search, fetched once."""
    flows = client.dataflows()
    assert list(flows.columns) == ["agency", "flow", "version", "name"]
    assert len(flows) == 6
    tc = flows[flows["flow"].eq("WS_TC").to_numpy()].iloc[0]
    assert tc["agency"] == "BIS"
    assert tc["version"] == "2.0"
    assert tc["name"] == "Total credit"
    assert client.dataflows("exchange")["flow"].tolist() == ["WS_EER", "WS_XRU"]
    assert fake.calls == [
        ("dataflow/BIS/all/latest", {"detail": "allstubs"}, core._STRUCTURE_JSON)
    ]


def test_dimensions(client: BIS, fake: FakeBis) -> None:
    """Dimensions in key order, with concept names and code counts."""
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
    """The DSD, its code lists and attributes."""
    spec = client._structure(CBPOL)
    assert spec.name == "Central bank policy rates"
    assert spec.dimensions[1].codelist == ("BIS", "CL_BIS_GL_REF_AREA", "1.0")
    assert [a.id for a in spec.attributes][:2] == ["TIME_FORMAT", "OBS_STATUS"]


def test_codes(client: BIS) -> None:
    """Codes with data by default; every code on request; attributes too."""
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
    """Codes are checked against the code lists, with a hint for case."""
    assert client.build_key(CBPOL, {"ref_area": ["US", "GB"], "freq": "M"}) == KEY
    with pytest.raises(ValueError, match=r"'m' is not a code.*Did you mean 'M'"):
        client.build_key(CBPOL, {"freq": "m"})
    with pytest.raises(ValueError, match="'ZZ' is not a code of WS_CBPOL's REF_AREA"):
        client.build_key(CBPOL, {"ref_area": "ZZ"})
    spec = client._structure(CBPOL)
    core._check_codes(spec._replace(codelists={}), "X.X")


def test_structure_errors() -> None:
    """Messages without the dataflow or a data structure are errors."""
    text = _load("structure_cbpol.json")
    with pytest.raises(BISError, match="sent no dataflow BIS,WS_TC"):
        core._parse_structure(text, core._flow("WS_TC"))
    message = json.loads(text)
    message["data"]["dataStructures"] = []
    with pytest.raises(BISError, match="no data structure"):
        core._parse_structure(json.dumps(message), core._flow("WS_CBPOL"))
    with pytest.raises(BISError, match="not JSON"):
        core._json("<xml/>")
    with pytest.raises(BISError, match="not an SDMX-JSON message"):
        core._json("[1, 2]")
    assert core._json('{"meta": {}}') == {}


def test_helpers_fallbacks() -> None:
    """URNs, names, concepts and constraints fall back sensibly."""
    assert core._urn("urn:x.Codelist=BIS:CL_FREQ(1.0)") == ("BIS", "CL_FREQ", "1.0", "")
    assert (
        core._urn("urn:x.Concept=BIS:STANDALONE_CONCEPT_SCHEME(1.0).FREQ")[3] == "FREQ"
    )
    assert core._urn(None) == ("", "", "", "")
    assert core._name({"name": "Plain"}) == "Plain"
    assert core._name({"id": "ID"}) == "ID"
    spec = core._parse_structure(_load("structure_cbpol.json"), core._flow("WS_CBPOL"))
    other = spec.dimensions[1]._replace(concept=("ELSEWHERE", "REF_AREA"))
    assert core._concept_name(spec, other) == "Reference area"
    unknown = spec.dimensions[0]._replace(id="ZZ", concept=("X", "ZZ"))
    assert core._concept_name(spec, unknown) == "ZZ"
    bare = core._component({"id": "X"})
    assert bare == core._Component("X", None, None, ("", "X"))
    assert (
        core._actual_constraint({"contentConstraints": [{"type": "Allowed"}]}) is None
    )
    role = {"dataConstraints": [{"role": "Actual", "id": "C"}]}
    assert core._actual_constraint(role) == {"role": "Actual", "id": "C"}
    assert core._availability({"id": "X"}) == core.Availability("", None, {})
    keyed = core._availability(
        {"annotations": [{"id": "series_count", "title": "n/a"}],
         "cubeRegions": [{"keyValues": [{"id": "FREQ", "values": [{"value": "M"}]},
                                        {"id": "X", "values": []}]}]}
    )  # fmt: skip
    assert keyed == core.Availability("", None, {"FREQ": ("M",)})


# --------------------------------------------------------------------------- #
# Availability and updates
# --------------------------------------------------------------------------- #
def test_availability(client: BIS, fake: FakeBis) -> None:
    """The whole dataflow: series count and codes with data."""
    avail = client.availability("WS_CBPOL")
    assert avail.flow == CBPOL
    assert avail.series is not None
    assert avail.series > 0
    assert "US" in avail.codes["REF_AREA"]
    assert avail.codes["FREQ"] == ("D", "M")
    assert fake.calls[-1][:2] == (f"availableconstraint/{CBPOL}/all", {})


def test_availability_of_a_key(client: BIS, fake: FakeBis) -> None:
    """A key's availability is computed by the service."""
    avail = client.availability(CBPOL, KEY)
    assert avail.series == 2
    assert avail.codes == {"REF_AREA": ("GB", "US"), "FREQ": ("M",)}
    assert fake.calls[-1][0] == f"availableconstraint/{CBPOL}/{KEY}"
    client.availability(CBPOL, {"freq": "M", "ref_area": "US"})
    assert fake.calls[-1][0] == f"availableconstraint/{CBPOL}/M.US"


def test_availability_missing(client: BIS, monkeypatch: pytest.MonkeyPatch) -> None:
    """No actual constraint is an error; without one, every code is listed."""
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
    """The long frame: key, codes and labels, period, date, value, attributes."""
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
    assert fake.calls[0][2] == core._CSV_LABELS
    assert len(fake.calls) == 1  # a key string: one request


def test_data_codes_only(client: BIS, fake: FakeBis) -> None:
    """labels=False asks for plain SDMX-CSV 2.0 and has no label columns."""
    frame = client.data("WS_CBPOL", KEY, labels=False)
    assert not any(c.endswith("_label") for c in frame.columns)
    assert list(frame.columns[:3]) == ["key", "freq", "ref_area"]
    assert len(frame) == 10
    assert fake.calls[-1][2] == core._CSV


def test_data_mapping_key(client: BIS, fake: FakeBis) -> None:
    """A mapping fetches the structure once, then the data."""
    values = {"freq": "M", "ref_area": ["US", "GB"]}
    assert len(client.data("WS_CBPOL", values)) == 10
    client.data("WS_CBPOL", values)
    assert [c[0] for c in fake.calls] == [
        "dataflow/BIS/WS_CBPOL/latest",
        f"data/{CBPOL}/{KEY}",
        f"data/{CBPOL}/{KEY}",
    ]


def test_data_pinned_version_and_counts(client: BIS, fake: FakeBis) -> None:
    """A pinned version goes into the path; counts become parameters."""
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
    """No key asks for 'all' with a warning; nothing matching is empty."""
    with caplog.at_level(logging.WARNING, logger="pybis"):
        assert client.data(CBPOL).empty
    assert "asking for every series" in caplog.text
    assert fake.data_calls()[-1][0] == f"data/{CBPOL}/all"
    assert client.data(CBPOL, "M.ZZ", tidy=True).empty
    assert client.data(CBPOL, "M.ZZ", wide=True).columns.tolist() == ["date"]


def test_data_argument_errors(client: BIS) -> None:
    """Bad bounds, counts and shapes are refused before any request."""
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
    """Days, quarters and years; a quoted label with a comma; a missing value."""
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
    """Attribute-only rows fill the observations they describe, then go."""
    frame = client.data("WS_EER", "M.N.B.US+GB")
    assert frame["key"].tolist() == ["M.N.B.GB", "M.N.B.US"]
    assert frame["unit_measure"].tolist() == ["882", "882"]
    assert frame["unit_measure_label"].tolist() == ["Index, 2020 = 100"] * 2
    tidy = client.data("WS_EER", "M.N.B.US+GB", tidy=True)
    assert set(tidy["unit"]) == {"Index, 2020 = 100"}


def test_spread_attributes_edge_cases() -> None:
    """Rows without dimensions fill everything; empty attribute rows do nothing."""
    frame = pd.DataFrame(
        {"freq": ["M", None, "M"], "time_period": ["2024-01", None, None],
         "obs_value": ["1", None, None], "unit": [None, "X", None],
         "note": [None, None, None]}
    )  # fmt: skip
    spread = core._spread_attributes(frame, ["freq"])
    assert spread["unit"].tolist() == ["X"]
    only = frame.iloc[[0]]
    assert core._spread_attributes(only, ["freq"]).equals(only)


def test_wide_and_tidy(client: BIS) -> None:
    """Wide: one column per key; tidy: the shared long shape."""
    wide = client.data(CBPOL, KEY, wide=True)
    assert wide.columns.tolist() == ["date", "M.GB", "M.US"]
    assert len(wide) == 5
    tidy = client.data(CBPOL, KEY, tidy=True)
    assert set(tidy["unit"]) == {"Per cent per year"}
    assert tidy["ref_area"].tolist()[:5] == ["GB"] * 5
    assert str(tidy["ref_area"].dtype) == "string"
    codes = client.data(CBPOL, KEY, tidy=True, labels=False)
    assert set(codes["unit"]) == {"368"}  # the code without labels


def test_unit_label() -> None:
    """The unit with UNIT_MULT folded in."""
    assert core._unit_label("US dollar", "0") == "US dollar"
    assert core._unit_label("US dollar", float("nan")) == "US dollar"
    assert core._unit_label("US dollar", "9") == "US dollar billions"
    assert core._unit_label(None, "6") is pd.NA
    assert core._unit_label(pd.NA, "6") is pd.NA


def test_tidy_without_unit_columns() -> None:
    """A frame without unit columns gets an empty unit."""
    frame = pd.DataFrame(
        {"key": ["A"], "ref_area": ["A"], "time_period": ["2024"],
         "date": [pd.Timestamp("2024-01-01")], "obs_value": [1.0]}
    )  # fmt: skip
    assert core._to_tidy(frame)["unit"].isna().all()
    assert core._dimension_columns(pd.DataFrame()) == []


def test_csv_header() -> None:
    """Label columns are told apart; a body that is not SDMX-CSV is an error."""
    names, dims, labels = core._columns(
        ["STRUCTURE", "STRUCTURE_ID", "STRUCTURE_NAME", "ACTION", "FREQ",
         "Frequency", "CATEGORY", "CATEGORY", "TIME_PERIOD", "OBS_VALUE",
         "COMMENTARY", "OBS_STATUS", "Observation Status"]
    )  # fmt: skip
    assert names == [
        "", "", "", "", "freq", "freq_label", "category", "category_label",
        "time_period", "obs_value", "commentary", "obs_status", "obs_status_label",
    ]  # fmt: skip
    assert dims == ["freq", "category"]
    assert labels
    with pytest.raises(BISError, match="not SDMX-CSV"):
        core._typed("FREQ,REF_AREA\nM,US\n")
    assert core._typed("")[0].empty
    header_only = _load("cbpol_monthly.csv").splitlines()[0] + "\n"
    frame, dims = core._typed(header_only)
    assert frame.empty
    assert dims == ["freq", "ref_area"]


def test_polars_output(client: BIS) -> None:
    """as_polars returns a polars frame."""
    frame = client.data(CBPOL, KEY, tidy=True, as_polars=True)
    assert isinstance(frame, pl.DataFrame)
    assert frame.height == 10


def test_polars_missing_gives_hint(
    client: BIS, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without polars, the error names the extra."""
    real_import = builtins.__import__

    def fake_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "polars":
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    with pytest.raises(ImportError, match=r"pybis-client\[polars\]"):
        client.data(CBPOL, KEY, as_polars=True)


# --------------------------------------------------------------------------- #
# HTTP layer
# --------------------------------------------------------------------------- #
class FakeResponse:
    """A minimal stand-in for :class:`requests.Response`."""

    def __init__(
        self,
        status: int,
        text: str | bytes = "",
        headers: dict[str, str] | None = None,
    ) -> None:
        """Set up the fake."""
        self.status_code = status
        self.content = text if isinstance(text, bytes) else text.encode("utf-8")
        self.text = self.content.decode("utf-8", errors="replace")
        self.reason = "Reason"
        self.headers: dict[str, str] = headers or {}
        self.closed = False

    def iter_content(self, chunk_size: int = 1) -> Iterator[bytes]:
        """Yield the body in chunks."""
        body = io.BytesIO(self.content)
        while chunk := body.read(min(chunk_size, 16)):
            yield chunk

    def close(self) -> None:
        """Mark the answer closed."""
        self.closed = True


class FakeSession:
    """Answers GETs and HEADs from a queue of responses and records the calls."""

    def __init__(self, *responses: FakeResponse) -> None:
        """Set up the fake."""
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []
        self.headers: dict[str, str] = {}

    def get(self, url: str, **kwargs: Any) -> FakeResponse:
        """Return the next queued response."""
        self.calls.append({"method": "GET", "url": url, **kwargs})
        return self.responses.pop(0)

    def head(self, url: str, **kwargs: Any) -> FakeResponse:
        """Return the next queued response."""
        self.calls.append({"method": "HEAD", "url": url, **kwargs})
        return self.responses.pop(0)


def _session_client(session: FakeSession, **kwargs: Any) -> BIS:
    """Build a client on a fake session (the throttle's sleeps are recorded)."""
    return BIS(session=cast("requests.Session", session), **kwargs)


def test_request_headers_decoding_and_no_cache() -> None:
    """User-Agent, gzip and the Accept header are sent; nothing is cached."""
    body = "﻿STRUCTURE,X\n"
    session = FakeSession(FakeResponse(200, body), FakeResponse(200, "{}"))
    bis = _session_client(session)
    params = [("startPeriod", "2024")]
    assert bis._request("data/X/all", params, accept=core._CSV) == body[1:]
    call = session.calls[0]
    assert call["url"] == f"{BASE_URL}/data/X/all"
    assert call["params"] == params
    assert call["timeout"] == pytest.approx(60.0)
    assert call["headers"]["Accept-Encoding"] == "gzip"
    assert call["headers"]["Accept"] == core._CSV
    assert "pybis-client" in call["headers"]["User-Agent"]  # the session had none
    bis._request("dataflow/BIS/all/latest")
    assert (
        session.calls[1]["headers"]["Accept"] == "application/vnd.sdmx.structure+json"
    )


def test_default_session() -> None:
    """The default client's session sends the package User-Agent."""
    bis = BIS()
    assert "pybis-client" in str(bis.session.headers["User-Agent"])
    assert repr(bis) == "BIS(timeout=60.0)"


def test_no_data_is_empty() -> None:
    """A 404 'No data' is empty with missing_ok, an error without."""
    nothing = _load("no_data.xml")
    session = FakeSession(FakeResponse(404, nothing), FakeResponse(404, nothing))
    bis = _session_client(session)
    assert not bis._request("data/X/Y", missing_ok=True)
    with pytest.raises(
        BISError, match=r"HTTP 404\) for data/X/Y: No data for data query"
    ):
        bis._request("data/X/Y")


def test_http_errors_are_short() -> None:
    """Error answers become one short line, with advice where it helps."""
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
    """A 403 HTML page is a block, raised at once; an XML 403 is not."""
    session = FakeSession(FakeResponse(403, "<html>Just a moment...</html>"))
    with pytest.raises(BlockedError, match="limiting this IP address"):
        _session_client(session)._request("data/X/Y")
    assert len(session.calls) == 1
    xml = FakeResponse(
        403, "<?xml version='1.0'?><Error><Text>Forbidden</Text></Error>"
    )
    assert not core._is_blocked(cast("requests.Response", xml))
    assert not core._is_blocked(cast("requests.Response", FakeResponse(200, "<x>")))


def test_server_errors_are_retried_but_429_is_not(sleeps: list[float]) -> None:
    """A 503 is retried (each attempt throttled); a 429 is raised at once."""
    session = FakeSession(FakeResponse(503, "busy"), FakeResponse(200, "ok"))
    assert _session_client(session)._request("data/X/Y") == "ok"
    assert len(session.calls) == 2
    limited = FakeSession(FakeResponse(429, "slow down"), FakeResponse(200, "ok"))
    with pytest.raises(BISError, match="HTTP 429"):
        _session_client(limited, max_retries=2)._request("data/X/Y")
    assert len(limited.calls) == 1


def test_rate_limit_default_and_ceiling() -> None:
    """One a second by default; slower is kept, faster raises."""
    assert BIS_LIMIT.requests_per_second == 1
    assert BIS_LIMIT.interval == pytest.approx(1.0)
    assert "no published limit" in BIS_LIMIT.source
    assert "data.bis.org/help/legal" in BIS_LIMIT.source
    assert "2026-12-05" in BIS_LIMIT.source
    assert BIS()._throttle.interval == pytest.approx(1.0)
    slow = BIS(requests_per_second=0.5)
    assert slow._throttle.interval == pytest.approx(2.0)
    assert slow._bulk_throttle.interval == pytest.approx(2.0)
    with pytest.raises(RateLimitError, match="exceeds the provider's limit"):
        BIS(requests_per_second=2.0)


@pytest.mark.parametrize("rate", [None, 0])
def test_rate_limit_cannot_be_disabled(rate: float | None) -> None:
    """``None`` and ``0`` mean the limit's rate, not "no throttle"."""
    assert BIS(requests_per_second=rate)._throttle.interval == pytest.approx(1.0)


def test_every_request_waits_on_shared_throttle(sleeps: list[float]) -> None:
    """Every API request waits; clients share one budget per host."""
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
    """The bulk host's first request does not wait behind the API's."""
    session = FakeSession(
        FakeResponse(200, "a"),
        FakeResponse(200, headers={"Last-Modified": "Wed, 02 Dec 2026 09:48:42 GMT"}),
    )
    bis = _session_client(session)
    bis._request("dataflow/BIS/all/latest")
    bis.last_updated("WS_CBPOL")
    assert not sleeps


# --------------------------------------------------------------------------- #
# Bulk files and update times
# --------------------------------------------------------------------------- #
def test_last_updated() -> None:
    """The bulk file's Last-Modified header, as UTC; HEAD, nothing downloaded."""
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
    """Without a path, the zip comes back as bytes."""
    session = FakeSession(FakeResponse(200, _ZIP))
    body = _session_client(session).bulk("WS_CBPOL", "csv_col")
    assert body == _ZIP
    assert session.calls[0]["url"] == f"{BULK_URL}/WS_CBPOL_csv_col.zip"
    assert session.calls[0]["stream"] is False


def test_bulk_to_path(tmp_path: Path) -> None:
    """With a path, the zip is streamed there; a folder gets the file's name."""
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
    """Bad formats, missing files and non-zip answers are errors; no partial file."""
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
    """CSV, Excel, Parquet and JSON."""
    assert client.to_csv(tmp_path / "a.csv", CBPOL, KEY).exists()
    assert client.to_excel(tmp_path / "a.xlsx", CBPOL, KEY, tidy=True).exists()
    assert client.to_parquet(tmp_path / "a.parquet", CBPOL, KEY, wide=True).exists()
    path = client.to_json(tmp_path / "a.json", CBPOL, KEY, as_polars=True)
    records = json.loads(path.read_text("utf-8"))
    assert records[0]["ref_area"] == "GB"


def test_new_observations(client: BIS, fake: FakeBis, tmp_path: Path) -> None:
    """Only new and revised rows come back."""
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
    """Create, then re-fetch a look-back window and upsert."""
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
    """Tidy extracts; shape mismatches; empty answers; bad look-backs."""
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


def test_lookback_start_without_dates(tmp_path: Path) -> None:
    """A stored file without dates gives no start."""
    path = tmp_path / "x.csv"
    path.write_text("date,ref_area,value,unit\n,US,1,X\n", "utf-8")
    assert core._lookback_start(path, 10, tidy=True) is None


# --------------------------------------------------------------------------- #
# Command line
# --------------------------------------------------------------------------- #
@pytest.fixture
def cli(client: BIS, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    """The CLI class, building the fake-backed client, run from ``tmp_path``."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(core, "BIS", lambda: client)
    return core._Cli


def test_cli_browsing(cli: Any) -> None:
    """Dataflows, dimensions, codes, keys and availability."""
    assert "Central bank policy rates" in fire.Fire(cli, command=["dataflows"])
    assert "WS_XRU" in fire.Fire(cli, command=["dataflows", "--search", "exchange"])
    assert "CL_BIS_GL_REF_AREA" in fire.Fire(cli, command=["dimensions", "WS_CBPOL"])
    assert "United States" in fire.Fire(
        cli, command=["codes", "WS_CBPOL", "ref_area", "--search", "united"]
    )
    assert "Quarterly" not in fire.Fire(cli, command=["codes", "WS_CBPOL", "freq"])
    assert "Quarterly" in fire.Fire(
        cli, command=["codes", "WS_CBPOL", "freq", "--all-codes"]
    )
    key = fire.Fire(
        cli, command=["build-key", "WS_CBPOL", "--dims", "freq=M;ref_area=US+GB"]
    )
    assert key == KEY
    text = fire.Fire(cli, command=["availability", "WS_CBPOL"])
    assert "flow          BIS,WS_CBPOL" in text
    assert "FREQ          2 codes: D M" in text
    assert text.splitlines()[2].endswith(" ...")  # 49 areas, cut to 12
    keyed = fire.Fire(cli, command=["availability", "WS_CBPOL", KEY])
    assert "series        2" in keyed
    by_dims = fire.Fire(cli, command=["availability", "WS_CBPOL", "--dims", "freq=M"])
    assert "REF_AREA      2 codes: GB US" in by_dims


def test_cli_availability_text_without_values() -> None:
    """A missing series count prints as a dash."""
    text = core._availability_text(core.Availability("A,B", None, {}))
    assert text.splitlines()[1] == "series        -"


def test_cli_last_updated_and_bulk(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """last-updated prints UTC or 'unknown'; bulk writes into outputs/."""
    monkeypatch.chdir(tmp_path)
    session = FakeSession(
        FakeResponse(200, headers={"Last-Modified": "Wed, 02 Dec 2026 09:48:42 GMT"}),
        FakeResponse(200),
        FakeResponse(200, _ZIP),
        FakeResponse(200, _ZIP),
    )
    monkeypatch.setattr(core, "BIS", lambda: _session_client(session))
    assert (
        fire.Fire(core._Cli, command=["last-updated", "WS_CBPOL"])
        == "2026-12-02T09:48:42+00:00"
    )
    assert fire.Fire(core._Cli, command=["last-updated", "WS_CBPOL"]) == "unknown"
    status = fire.Fire(core._Cli, command=["bulk", "WS_CBPOL", "--fmt", "csv_col"])
    assert status == f"Wrote 64 bytes -> {Path('outputs') / 'WS_CBPOL_csv_col.zip'}"
    status = fire.Fire(core._Cli, command=["bulk", "WS_CBPOL", "--out", "p.zip"])
    assert status.endswith(str(Path("outputs") / "p.zip"))


def test_cli_data(cli: Any, tmp_path: Path, fake: FakeBis) -> None:
    """Data in each shape, printed or written."""
    text = fire.Fire(cli, command=["data", CBPOL, KEY, "--start", "2026-07"])
    assert "obs_value" in text
    assert "ref_area_label" not in text  # only the main columns are printed
    assert fake.data_calls()[-1][1]["startPeriod"] == "2026-07"
    assert "Per cent per year" in fire.Fire(cli, command=["data", CBPOL, KEY, "--tidy"])
    assert "M.US" in fire.Fire(cli, command=["data", CBPOL, KEY, "--wide"])
    fire.Fire(
        cli,
        command=["data", "WS_CBPOL", "--dims", "freq=M;ref_area=US+GB",
                 "--last-n", "1", "--no-labels"],
    )  # fmt: skip
    assert fake.data_calls()[-1] == (f"data/{CBPOL}/{KEY}", {"lastNObservations": "1"})
    assert fake.calls[-1][2] == core._CSV
    status = fire.Fire(cli, command=["data", CBPOL, KEY, "--out", "policy.csv"])
    assert status.endswith(f"-> {Path('outputs') / 'policy.csv'}")
    assert len(pd.read_csv(tmp_path / "outputs" / "policy.csv")) == 10
    assert fire.Fire(cli, command=["data", CBPOL, "M.ZZ"]) == "No observations."


def test_cli_update_csv(cli: Any, fake: FakeBis) -> None:
    """update-csv creates, then reports nothing new."""
    command = ["update-csv", "policy.csv", CBPOL, KEY, "--start", "2026-07", "--tidy"]
    assert fire.Fire(cli, command=command) == (
        f"Wrote 10 new/revised rows -> {Path('outputs') / 'policy.csv'}"
    )
    again = ["update-csv", "policy.csv", CBPOL, KEY, "--lookback-days", "31", "--tidy"]
    assert fire.Fire(cli, command=again).startswith("Wrote 0 new/revised rows")
    assert fake.data_calls()[-1][1] == {"startPeriod": "2026-10-01"}


def test_dims_parsing() -> None:
    """The --dims argument."""
    assert core._dims(None) is None
    assert core._dims("REF_AREA=US+GB; freq = M;;") == {
        "REF_AREA": "US+GB",
        "freq": "M",
    }
    with pytest.raises(ValueError, match="DIMENSION=CODE pairs"):
        core._dims("REF_AREA")


def test_main_turns_errors_into_exit_code(
    cli: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An expected error prints one line and exits 1."""
    monkeypatch.setattr(
        sys, "argv", ["pybis-client", "data", CBPOL, KEY, "--start", "June"]
    )
    with pytest.raises(SystemExit) as excinfo:
        core.main()
    assert excinfo.value.code == 1
    assert "Error: start='June' is not a period" in capsys.readouterr().err


def test_main_runs_and_logs_to_file(
    cli: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The log file collects the fetch summary."""
    monkeypatch.setattr(
        sys,
        "argv",
        ["x", "data", CBPOL, KEY, "--log-file", "run.log", "--log-level", "info"],
    )
    core.main()
    log = (tmp_path / "outputs" / "run.log").read_text("utf-8")
    assert f"WS_CBPOL/{KEY}: fetched 10 rows" in log


def test_main_columns() -> None:
    """The printed columns of the long shape."""
    frame = pd.DataFrame(
        columns=["key", "ref_area", "time_period", "date", "obs_value", "unit_mult"]
    )
    assert core._main_columns(frame) == ["key", "time_period", "obs_value", "unit_mult"]


# --------------------------------------------------------------------------- #
# Packaging
# --------------------------------------------------------------------------- #
def test_version_matches_citation() -> None:
    """The version in pyproject.toml, CITATION.cff and the README agree."""
    root = Path(__file__).resolve().parents[1]
    pyproject = (root / "pyproject.toml").read_text("utf-8")
    citation = (root / "CITATION.cff").read_text("utf-8")
    readme = (root / "README.md").read_text("utf-8")
    version = pyproject.split('version = "', 1)[1].split('"', 1)[0]
    assert f'version: "{version}"' in citation
    assert f"(v{version})" in readme


# --------------------------------------------------------------------------- #
# Live smoke test (opt in with -m live)
# --------------------------------------------------------------------------- #
@pytest.mark.live
def test_live_policy_rate() -> None:
    """Live: the last three monthly US policy rates (1 request)."""
    frame = BIS().data(CBPOL, "M.US", last_n=3, tidy=True)
    assert len(frame) == 3
    assert frame["ref_area"].tolist() == ["US"] * 3
    assert frame["date"].is_monotonic_increasing
    assert set(frame["unit"]) == {"Per cent per year"}
    assert frame["value"].notna().all()

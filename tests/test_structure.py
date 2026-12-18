"""This module tests :mod:`pybis.structure`."""

from __future__ import annotations  # For postponed evaluation of annotations

import json  # For editing structure messages
from typing import TYPE_CHECKING  # For imports needed only by the type checker

import pytest  # For raises

from pybis import (
    BISError,  # For the malformed-message error
    keys,  # For parsing flow references
    structure,  # For the structure helpers under test
)
from tests.fakes import _load  # For reading a fixture

if TYPE_CHECKING:
    pass


def test_structure_errors() -> None:
    """This function checks that messages without the dataflow or a data structure are errors."""
    text = _load("structure_cbpol.json")
    with pytest.raises(BISError, match="sent no dataflow BIS,WS_TC"):
        structure._parse_structure(text, keys._flow("WS_TC"))
    message = json.loads(text)
    message["data"]["dataStructures"] = []
    with pytest.raises(BISError, match="no data structure"):
        structure._parse_structure(json.dumps(message), keys._flow("WS_CBPOL"))
    with pytest.raises(BISError, match="not JSON"):
        structure._json("<xml/>")
    with pytest.raises(BISError, match="not an SDMX-JSON message"):
        structure._json("[1, 2]")
    assert structure._json('{"meta": {}}') == {}


def test_helpers_fallbacks() -> None:
    """This function checks that URNs, names, concepts and constraints fall back sensibly."""
    assert structure._urn("urn:x.Codelist=BIS:CL_FREQ(1.0)") == (
        "BIS",
        "CL_FREQ",
        "1.0",
        "",
    )
    assert (
        structure._urn("urn:x.Concept=BIS:STANDALONE_CONCEPT_SCHEME(1.0).FREQ")[3]
        == "FREQ"
    )
    assert structure._urn(None) == ("", "", "", "")
    assert structure._name({"name": "Plain"}) == "Plain"
    assert structure._name({"id": "ID"}) == "ID"
    spec = structure._parse_structure(
        _load("structure_cbpol.json"), keys._flow("WS_CBPOL")
    )
    other = spec.dimensions[1]._replace(concept=("ELSEWHERE", "REF_AREA"))
    assert structure._concept_name(spec, other) == "Reference area"
    unknown = spec.dimensions[0]._replace(id="ZZ", concept=("X", "ZZ"))
    assert structure._concept_name(spec, unknown) == "ZZ"
    bare = structure._component({"id": "X"})
    assert bare == structure._Component("X", None, None, ("", "X"))
    assert (
        structure._actual_constraint({"contentConstraints": [{"type": "Allowed"}]})
        is None
    )
    role = {"dataConstraints": [{"role": "Actual", "id": "C"}]}
    assert structure._actual_constraint(role) == {"role": "Actual", "id": "C"}
    assert structure._availability({"id": "X"}) == structure.Availability("", None, {})
    keyed = structure._availability(
        {"annotations": [{"id": "series_count", "title": "n/a"}],
         "cubeRegions": [{"keyValues": [{"id": "FREQ", "values": [{"value": "M"}]},
                                        {"id": "X", "values": []}]}]}
    )  # fmt: skip
    assert keyed == structure.Availability("", None, {"FREQ": ("M",)})

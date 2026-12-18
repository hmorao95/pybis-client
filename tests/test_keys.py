"""This module tests :mod:`pybis.keys`."""

from __future__ import annotations  # For postponed evaluation of annotations

from typing import TYPE_CHECKING  # For imports needed only by the type checker

import numpy as np  # For a numpy integer code
import pytest  # For raises

from pybis import (
    build_key,  # For the key builder under test
    keys,  # For the flow and key helpers under test
)
from tests.fakes import _DIMS, CBPOL  # For the policy-rate dimensions and dataflow

if TYPE_CHECKING:
    pass


# --------------------------------------------------------------------------- #
# Dataflows and keys
# --------------------------------------------------------------------------- #
def test_flow_references() -> None:
    """This function checks that bare ids belong to BIS, that AGENCY,ID and AGENCY,ID,VERSION parse, and that case is kept."""
    bare = keys._flow("WS_CBPOL")
    assert bare == keys._Flow("BIS", "WS_CBPOL", None)
    assert bare.text() == CBPOL
    assert bare.structure_path() == "BIS/WS_CBPOL/latest"
    assert keys._flow(" BIS , WS_CBPOL ").text() == CBPOL
    pinned = keys._flow("BIS,WS_TC,2.0")
    assert pinned.version == "2.0"
    assert pinned.text() == "BIS,WS_TC,2.0"
    assert pinned.structure_path() == "BIS/WS_TC/2.0"
    assert keys._flow("BIS,WS_CBPOL,latest").version is None
    with pytest.raises(ValueError, match="is not a dataflow reference"):
        keys._flow("BIS/WS_CBPOL")


def test_build_key() -> None:
    """This function checks that keys follow the dimension order; missing dimensions are wildcards."""
    assert build_key(_DIMS, {"ref_area": ["US", "GB"], "Freq": "M"}) == "M.US+GB"
    assert build_key(_DIMS, {"ref_area": "US", "freq": None}) == ".US"
    assert build_key(["A", "B"], {"a": 5, "b": np.int64(7)}) == "5.7"
    assert build_key(_DIMS, {}) == "."
    with pytest.raises(ValueError, match=r"Unknown dimension\(s\) COUNTRY"):
        build_key(_DIMS, {"country": "US"})


def test_key_text() -> None:
    """This function checks that key strings lose blanks; 'all' means every series; bad characters fail."""
    assert keys._key_text(" M.US ") == "M.US"
    assert keys._key_text("") == "all"
    assert keys._key_text("ALL") == "all"
    with pytest.raises(ValueError, match="is not a series key"):
        keys._key_text("M/../US")

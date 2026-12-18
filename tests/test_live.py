"""This module holds one live smoke test (opt in with ``-m live``)."""

from __future__ import annotations  # For postponed evaluation of annotations

from typing import TYPE_CHECKING  # For imports needed only by the type checker

import pytest  # For the live marker

from pybis import (
    BIS,  # For the client
)
from tests.fakes import CBPOL  # For the policy-rate dataflow

if TYPE_CHECKING:
    pass


@pytest.mark.live
def test_live_policy_rate() -> None:
    """This function checks, live, the last three monthly US policy rates (1 request)."""
    frame = BIS().data(CBPOL, "M.US", last_n=3, tidy=True)
    assert len(frame) == 3
    assert frame["ref_area"].tolist() == ["US"] * 3
    assert frame["date"].is_monotonic_increasing
    assert set(frame["unit"]) == {"Per cent per year"}
    assert frame["value"].notna().all()

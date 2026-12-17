"""One live smoke test (opt in with ``-m live``)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from pybis import (
    BIS,
)
from tests.fakes import CBPOL

if TYPE_CHECKING:
    pass


@pytest.mark.live
def test_live_policy_rate() -> None:
    """Live: the last three monthly US policy rates (1 request)."""
    frame = BIS().data(CBPOL, "M.US", last_n=3, tidy=True)
    assert len(frame) == 3
    assert frame["ref_area"].tolist() == ["US"] * 3
    assert frame["date"].is_monotonic_increasing
    assert set(frame["unit"]) == {"Per cent per year"}
    assert frame["value"].notna().all()

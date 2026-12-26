"""This module tests :mod:`pybis.incremental`."""

from __future__ import annotations  # For postponed evaluation of annotations

from pathlib import Path  # For the stored CSV path
from typing import TYPE_CHECKING  # For imports needed only by the type checker

from pybis import (
    incremental,  # For the look-back helper under test
)

if TYPE_CHECKING:
    pass


def test_lookback_start_without_dates(tmp_path: Path) -> None:
    """This function checks that a stored file without dates gives no start."""
    path = tmp_path / "x.csv"
    path.write_text("date,ref_area,value,unit\n,US,1,X\n", "utf-8")
    assert incremental._lookback_start(path, 10, tidy=True) is None


def test_series_key() -> None:
    """This function checks the key that asks for several series at once."""
    assert incremental._series_key(["M.US", "Q.GB", "M.GB"]) == "M+Q.GB+US"
    # A missing code, or more codes than an address should hold: a wildcard.
    assert incremental._series_key(["M.", "M.GB"]) == "M."
    assert incremental._series_key([f"M.{i:03}" for i in range(31)]) == "M."


def test_names() -> None:
    """This function checks that a long list of series is cut short in a message."""
    assert incremental._names(["A", "B"]) == "A, B"
    assert incremental._names(list("ABCDEFG")) == "A, B, C, D, E and 2 more"

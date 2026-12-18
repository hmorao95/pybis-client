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

"""Tests for :mod:`pybis.incremental`."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from pybis import (
    incremental,
)

if TYPE_CHECKING:
    pass


def test_lookback_start_without_dates(tmp_path: Path) -> None:
    """A stored file without dates gives no start."""
    path = tmp_path / "x.csv"
    path.write_text("date,ref_area,value,unit\n,US,1,X\n", "utf-8")
    assert incremental._lookback_start(path, 10, tidy=True) is None

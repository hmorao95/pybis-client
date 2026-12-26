"""This module tests :mod:`pybis.incremental`."""

from __future__ import annotations  # For postponed evaluation of annotations

import datetime as dt  # For the expected start
from pathlib import Path  # For the stored CSV path
from typing import TYPE_CHECKING  # For imports needed only by the type checker

import pytest  # For parametrising tests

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


@pytest.mark.parametrize("tidy", [False, True])
@pytest.mark.parametrize(
    ("last", "days", "start"),
    [
        ("2025-01-01", 730, "2023-01-01"),  # 2024 was a leap year
        ("2026-01-01", 730, "2024-01-01"),
        ("2024-01-01", 730, "2022-01-01"),
        ("2025-10-01", 730, "2023-10-01"),
        ("2025-01-01", 3650, "2015-01-01"),
        ("2026-10-01", 30, "2026-09-01"),
        ("2025-03-01", 395, "2024-01-31"),
        ("2025-01-01", 0, "2025-01-01"),
        ("1661-01-01", 730, "1659-01-01"),
    ],
)
def test_lookback_counts_calendar_years(
    tmp_path: Path, last: str, days: int, start: str, *, tidy: bool
) -> None:
    """This function checks that every 365 days of the look-back go back one calendar year."""
    path = tmp_path / "x.csv"
    header = "date,ref_area,value,unit" if tidy else "date,key,obs_value,unit"
    path.write_text(f"{header}\n1600-01-01,US,1,X\n{last},US,1,X\n", "utf-8")
    found = incremental._lookback_start(path, days, tidy=tidy)
    assert found == dt.date.fromisoformat(start)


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

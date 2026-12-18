"""This module tests :mod:`pybis.frames`."""

from __future__ import annotations  # For postponed evaluation of annotations

from typing import TYPE_CHECKING  # For imports needed only by the type checker

import pandas as pd  # For frames, NA and timestamps
import pytest  # For raises

from pybis import (
    BISError,  # For the not-SDMX-CSV error
    frames,  # For the frame helpers under test
)
from tests.fakes import _load  # For reading a fixture

if TYPE_CHECKING:
    pass


def test_spread_attributes_edge_cases() -> None:
    """This function checks that rows without dimensions fill everything; empty attribute rows do nothing."""
    frame = pd.DataFrame(
        {"freq": ["M", None, "M"], "time_period": ["2024-01", None, None],
         "obs_value": ["1", None, None], "unit": [None, "X", None],
         "note": [None, None, None]}
    )  # fmt: skip
    spread = frames._spread_attributes(frame, ["freq"])
    assert spread["unit"].tolist() == ["X"]
    only = frame.iloc[[0]]
    assert frames._spread_attributes(only, ["freq"]).equals(only)


def test_unit_label() -> None:
    """This function checks the unit with UNIT_MULT folded in."""
    assert frames._unit_label("US dollar", "0") == "US dollar"
    assert frames._unit_label("US dollar", float("nan")) == "US dollar"
    assert frames._unit_label("US dollar", "9") == "US dollar billions"
    assert frames._unit_label(None, "6") is pd.NA
    assert frames._unit_label(pd.NA, "6") is pd.NA


def test_tidy_without_unit_columns() -> None:
    """This function checks that a frame without unit columns gets an empty unit."""
    frame = pd.DataFrame(
        {"key": ["A"], "ref_area": ["A"], "time_period": ["2024"],
         "date": [pd.Timestamp("2024-01-01")], "obs_value": [1.0]}
    )  # fmt: skip
    assert frames._to_tidy(frame)["unit"].isna().all()
    assert frames._dimension_columns(pd.DataFrame()) == []


def test_csv_header() -> None:
    """This function checks that label columns are told apart; a body that is not SDMX-CSV is an error."""
    names, dims, labels = frames._columns(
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
        frames._typed("FREQ,REF_AREA\nM,US\n")
    assert frames._typed("")[0].empty
    header_only = _load("cbpol_monthly.csv").splitlines()[0] + "\n"
    frame, dims = frames._typed(header_only)
    assert frame.empty
    assert dims == ["freq", "ref_area"]

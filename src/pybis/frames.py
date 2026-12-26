"""This module turns SDMX-CSV answers into DataFrames: the long, wide and tidy shapes (no HTTP)."""

from __future__ import annotations  # For postponed evaluation of annotations

import contextlib  # For keeping dates that nanoseconds cannot hold
import io  # For reading CSV answers from text
import math  # For telling NaN cells apart
import re  # For checking component ids
from itertools import starmap  # For pairing each unit with its multiplier
from typing import TYPE_CHECKING  # For imports needed only by the type checker

import pandas as pd  # For building and typing the frames

# Shared plumbing of the wrappers (logging, retries, frames, CLI).
from wrapkit.frames import empty_tidy, tidy_frame  # For the shared tidy shape

from pybis.exceptions import BISError  # For the not-SDMX-CSV error
from pybis.periods import _period_start  # For each period's first day

if TYPE_CHECKING:
    from collections.abc import Sequence  # For the header type


# The columns the long frame always has besides the dimensions and attributes.
_KEY = "key"
_PERIOD = "time_period"
_DATE = "date"
_VALUE = "obs_value"

# Suffix of the label column next to each code column.
_LABEL = "_label"

# The leading columns of an SDMX-CSV 2.0 answer, before the components.
_LEAD = ("STRUCTURE", "STRUCTURE_ID", "STRUCTURE_NAME", "ACTION")

# A component id in an SDMX-CSV header (label columns carry concept names).
_COMPONENT = re.compile(r"^[A-Z][A-Z0-9_]*$")


# The words for common UNIT_MULT powers of ten.
_MULTIPLIERS = {
    "1": "tens",
    "2": "hundreds",
    "3": "thousands",
    "6": "millions",
    "9": "billions",
    "12": "trillions",
    "-2": "hundredths",
    "-3": "thousandths",
}

# A tidy unit given as a code (``368``, ``USD billions``), as ``labels=False``
# writes it; the names of units are words or phrases in mixed case.
_CODED_UNIT = re.compile(
    rf"[A-Z0-9_]+(?: (?:{'|'.join(_MULTIPLIERS.values())}|x 10\^-?\d+))?"
)

# The tidy shape's own columns. A dimension called like one of them (``VALUE``,
# nominal or real, in the property prices WS_SPP) gets a prefix there.
_TIDY_COLUMNS = (_DATE, "value", "unit")
_CLASH = "dim_"


# --------------------------------------------------------------------------- #
# Frames
# --------------------------------------------------------------------------- #
def _read_csv(text: str) -> pd.DataFrame:
    """
    This function reads an SDMX-CSV answer as text, keeping its header as written.

    Only empty cells count as missing: ``NA`` is the code of Namibia.

    Args:
        text (str): The CSV body; empty for a query without observations.

    Returns:
        pd.DataFrame: Every column as text (missing cells as NaN); the header
        row is the first row, so repeated label names survive.
    """
    if not text.strip():
        return pd.DataFrame()
    return pd.read_csv(
        io.StringIO(text), dtype=str, keep_default_na=False, na_values=[""],
        header=None,
    )  # fmt: skip


def _columns(header: Sequence[str]) -> tuple[list[str], list[str], bool]:
    """
    This function names the columns of an SDMX-CSV 2.0 answer.

    After ``STRUCTURE``, ``STRUCTURE_ID``, ``STRUCTURE_NAME`` (with labels
    only) and ``ACTION`` come the components: the dimensions,
    ``TIME_PERIOD``, ``OBS_VALUE``, then the attributes. With
    ``labels=name``, each *coded* component is followed by a column of its
    labels headed by the concept's name; free-text components are not. A
    cell is a label column when it follows a component and either is not an
    upper-case identifier (``Reference area``) or repeats the component's id
    (``CATEGORY,CATEGORY``, where the concept is named after its id).

    Args:
        header (Sequence[str]): The header row.

    Returns:
        tuple[list[str], list[str], bool]: The new column names (lower-case
        ids, ``<id>_label`` for label columns, ``""`` for the leading
        columns), the dimension ids in key order, and whether labels are
        present.

    Raises:
        BISError: If the header is not SDMX-CSV 2.0.
    """
    cells = [str(c).strip() for c in header]
    if not cells or cells[0] != _LEAD[0] or "TIME_PERIOD" not in cells:
        msg = (
            f"Unexpected answer from the BIS (not SDMX-CSV): {','.join(cells)[:200]!r}"
        )
        raise BISError(msg)
    lead = 1
    while lead < len(cells) and cells[lead] in _LEAD[1:]:
        lead += 1
    names = [""] * lead
    dims: list[str] = []
    in_dims = True
    labels = False
    previous: str | None = None
    for cell in cells[lead:]:
        if previous is not None and (cell == previous or not _COMPONENT.match(cell)):
            names.append(f"{previous.lower()}{_LABEL}")
            labels = True
            previous = None
            continue
        if cell == "TIME_PERIOD":
            in_dims = False
        elif in_dims:
            dims.append(cell.lower())
        names.append(cell.lower())
        previous = cell
    return names, dims, labels


def _typed(text: str) -> tuple[pd.DataFrame, list[str]]:
    """
    This function builds the typed long frame from an SDMX-CSV 2.0 answer.

    One row per series and observation: ``key`` (the dimension codes joined
    by dots), each dimension's code and (with labels) its label, the raw
    ``time_period``, ``date`` (the period start), ``obs_value`` (float) and
    every attribute's code and label, as text. Rows are sorted by key, then
    date. Attribute rows without a period are spread over the observations
    they describe (see :func:`_spread_attributes`).

    Args:
        text (str): The CSV body.

    Returns:
        tuple[pd.DataFrame, list[str]]: The rows (empty, without columns, for
        no observations) and the dimension columns.
    """
    raw = _read_csv(text)
    if raw.empty:
        return raw, []
    names, dims, _ = _columns(raw.iloc[0].fillna("").tolist())
    frame = raw.iloc[1:].copy()
    frame.columns = pd.Index(names)
    frame = _spread_attributes(frame.loc[:, [n for n in names if n]], dims)
    if frame.empty:
        return pd.DataFrame(), dims
    key = frame[dims].fillna("").astype(str).agg(".".join, axis=1) if dims else ""
    frame.insert(0, _KEY, key)
    labels = frame[_PERIOD].astype(str)
    starts = {label: _period_start(label) for label in labels.unique()}
    first = [starts[label] or pd.NaT for label in labels]
    dates = _days(pd.Series(first, index=frame.index, dtype="datetime64[us]"))
    frame.insert(list(frame.columns).index(_PERIOD) + 1, _DATE, dates)
    frame[_VALUE] = pd.to_numeric(frame[_VALUE], errors="coerce").astype("float64")
    frame = frame.sort_values([_KEY, _DATE], kind="stable").reset_index(drop=True)
    return frame, dims


def _days(days: pd.Series) -> pd.Series:
    """
    This function puts a column of days in nanoseconds where they fit.

    Nanosecond dates begin in September 1677. The consumer prices of the
    United Kingdom (``A.GB.628`` in ``WS_LONG_CPI``) begin in 1661: a column
    with such a day is in microseconds.

    Args:
        days (pd.Series): The days in microseconds, without a time zone.

    Returns:
        pd.Series: ``datetime64[ns]`` values, or ``datetime64[us]`` when a day
        does not fit in nanoseconds.
    """
    with contextlib.suppress(pd.errors.OutOfBoundsDatetime):
        return days.astype("datetime64[ns]")
    return days


def _spread_attributes(frame: pd.DataFrame, dims: Sequence[str]) -> pd.DataFrame:
    """
    This function spreads attribute-only rows over the observations they describe.

    An attribute attached to some of the dimensions (``UNIT_MEASURE`` of the
    effective exchange rates, attached to every dimension but ``FREQ``)
    comes as a row of its own: the dimensions it is attached to, the
    attribute, and no period or value. Each such row fills that attribute
    (and its label) in the observation rows with the same codes in those
    dimensions; the row itself is dropped.

    Args:
        frame (pd.DataFrame): The answer's rows, columns named.
        dims (Sequence[str]): The dimension columns.

    Returns:
        pd.DataFrame: The observation rows only, attributes filled in.
    """
    has_period = frame[_PERIOD].notna()
    extra = frame[~has_period]
    rows = frame[has_period].copy()
    if extra.empty or rows.empty:
        return rows
    fixed = {_PERIOD, _VALUE, *dims, *(f"{d}{_LABEL}" for d in dims)}
    fill = [c for c in frame.columns if c not in fixed]
    pattern = extra[list(dims)].notna().astype(int).astype(str).agg("".join, axis=1)
    for mask, group in extra.groupby(pattern, sort=False):
        on = [d for d, bit in zip(dims, str(mask), strict=True) if bit == "1"]
        cols = [c for c in fill if group[c].notna().any()]
        if not cols:
            continue
        if on:
            table = group[[*on, *cols]].drop_duplicates(on, keep="last")
            found = rows[on].merge(table, on=on, how="left")[cols]
            found.index = rows.index
        else:
            last = group[cols].ffill().iloc[-1]
            found = pd.DataFrame({c: last[c] for c in cols}, index=rows.index)
        for c in cols:
            rows[c] = rows[c].fillna(found[c])
    return rows


def _cell(value: object) -> str:
    """
    This function returns a cell as trimmed text, with missing values as ``""``.

    Args:
        value (object): A cell (text, NaN, ``pd.NA`` or ``None``).

    Returns:
        str: The text.
    """
    if (
        value is None
        or value is pd.NA
        or (isinstance(value, float) and math.isnan(value))
    ):
        return ""
    return str(value).strip()


def _unit_label(unit: object, mult: object) -> object:
    """
    This function combines the unit of measure and ``UNIT_MULT`` into the tidy ``unit``.

    Args:
        unit (object): The unit's label (``Per cent per year``) or code
            (``368``), or NaN.
        mult (object): The ``UNIT_MULT`` power of ten (``6``) or NaN.

    Returns:
        object: ``US dollar`` for a multiplier of 0 or none, ``US dollar
        millions`` for 6, ``US dollar x 10^5`` for a power without a word; NA
        without a unit.
    """
    text, power = _cell(unit), _cell(mult)
    if not text:
        return pd.NA
    if power in {"", "0"}:
        return text
    word = _MULTIPLIERS.get(power, f"x 10^{power}")
    return f"{text} {word}"


def _is_code(unit: str) -> bool:
    """
    This function tells whether a tidy ``unit`` is a code rather than a name.

    Args:
        unit (str): Such as ``USD billions`` or ``US dollar billions``.

    Returns:
        bool: True for a code, with or without a multiplier.
    """
    return _CODED_UNIT.fullmatch(unit) is not None


def _dimension_columns(frame: pd.DataFrame) -> list[str]:
    """
    This function returns a long frame's dimension columns.

    They sit between ``key`` and ``time_period``, each code column possibly
    followed by its label column.

    Args:
        frame (pd.DataFrame): A long frame.

    Returns:
        list[str]: The dimension code columns in key order (empty without
        rows).
    """
    if frame.empty or _KEY not in frame.columns or _PERIOD not in frame.columns:
        return []
    cols = list(frame.columns)
    middle = cols[cols.index(_KEY) + 1 : cols.index(_PERIOD)]
    return [c for c in middle if not c.endswith(_LABEL)]


def _to_tidy(frame: pd.DataFrame) -> pd.DataFrame:
    """
    This function reshapes a long frame to the tidy shape.

    Columns ``date``, the key's dimensions (their codes), ``value`` and
    ``unit``: the unit of measure's label (its code when the frame has no
    labels) with ``UNIT_MULT`` folded in, see :func:`_unit_label`. A
    dimension called ``date``, ``value`` or ``unit`` becomes ``dim_date``,
    ``dim_value`` or ``dim_unit``. Rows are sorted by the dimensions, then
    date.

    Args:
        frame (pd.DataFrame): The typed long frame.

    Returns:
        pd.DataFrame: The tidy frame.
    """
    dims = _dimension_columns(frame)
    if frame.empty:
        return empty_tidy(dims)
    mult = (
        frame["unit_mult"]
        if "unit_mult" in frame.columns
        else pd.Series(pd.NA, index=frame.index)
    )
    unit_column = next(
        (c for c in ("unit_measure_label", "unit_measure") if c in frame.columns), None
    )
    units = (
        list(starmap(_unit_label, zip(frame[unit_column], mult, strict=True)))
        if unit_column
        else [pd.NA] * len(frame)
    )
    names = [f"{_CLASH}{d}" if d in _TIDY_COLUMNS else d for d in dims]
    long = pd.DataFrame(
        {
            _DATE: frame[_DATE].to_numpy(),
            **{n: frame[d].to_numpy() for n, d in zip(names, dims, strict=True)},
            "value": frame[_VALUE].to_numpy(),
            "unit": units,
        }
    )
    if long[_DATE].dtype == "datetime64[ns]":
        return tidy_frame(long, names)
    # wrapkit's tidy_frame holds nanosecond dates only. It keeps the order of
    # rows already sorted, so the dates are put back by position.
    long = long.sort_values([*names, _DATE], kind="stable")
    tidy = tidy_frame(long.assign(**{_DATE: None}), names)
    return tidy.assign(**{_DATE: long[_DATE].to_numpy()})


def _to_wide(frame: pd.DataFrame) -> pd.DataFrame:
    """
    This function pivots a long frame to one column per series key.

    Args:
        frame (pd.DataFrame): The typed long frame.

    Returns:
        pd.DataFrame: ``date`` and one float column per key, sorted by date.
    """
    if frame.empty:
        return pd.DataFrame({_DATE: pd.Series(dtype="datetime64[ns]")})
    wide = frame.pivot_table(
        index=_DATE, columns=_KEY, values=_VALUE, aggfunc="last", dropna=False
    )
    wide.columns.name = None
    return wide.reset_index()

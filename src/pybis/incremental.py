"""This module handles incremental CSV updates: the look-back window, shape checks and the update (no HTTP)."""

from __future__ import annotations  # For postponed evaluation of annotations

import datetime as dt  # For reading stored dates
import numbers  # For accepting numpy integers as days
from typing import TYPE_CHECKING, Any  # For type-only imports and loose cell values

import pandas as pd  # For reading stored CSVs and their dates

# Shared plumbing of the wrappers (logging, retries, frames, CLI).
from wrapkit.incremental import (
    SchemaChangeError,  # For refusing codes and names in one unit column
    key_strings,  # For spelling codes that pandas read as numbers
    update_frame,  # For the shared CSV update
)
from wrapkit.log import package_logger  # For the package logger

from pybis.frames import (
    _DATE,  # For the date column name
    _KEY,  # For the key column name
    _LABEL,  # For the label column suffix
    _PERIOD,  # For the period column name
    _VALUE,  # For the value column name
    _days,  # For dates in nanoseconds where they fit
    _dimension_columns,  # For a frame's dimension columns
    _is_code,  # For telling a unit's code from its name
)

if TYPE_CHECKING:
    from collections.abc import Sequence  # For the value columns type
    from pathlib import Path  # For the stored CSV path type


# The package logger (shared with the client).
_log = package_logger("pybis")

# The tidy shape's compared columns.
_TIDY_VALUES = ("value", "unit")

# The long shape's columns that say what the values are measured in. A change
# under the same key means that the BIS recalculated the whole series.
_UNITS = ("unit_measure", "unit_mult")

# In a key for several series, a dimension with more codes than this becomes a
# wildcard, which keeps the address short.
_MAX_CODES = 30

# The most series a log message names.
_MAX_NAMES = 5

# Days re-fetched before the earliest last stored date on an update. BIS
# quarterly statistics (credit, property prices, banking) are revised at
# later releases; two years covers most revisions. Every 365 days count as one
# calendar year (see :func:`_lookback_start`).
_LOOKBACK_DAYS = 730


def _lookback_start(path: Path, days: int, *, tidy: bool) -> dt.date | None:
    """
    This function returns where a look-back re-fetch of a stored extract starts.

    Each series' last stored date is found (by ``key`` in the long shape, by
    the dimensions in the tidy one); the earliest of them, less ``days``, is
    the start, so a series that lags the others is re-read too. Every 365
    days go back one calendar year: 730 days before 2025-01-01 are 2 January
    2023, as 2024 was a leap year, and a service that leaves out a period
    which began before the day asked for would leave out the year 2023.

    Args:
        path (Path): The stored CSV (it exists and is not empty).
        days (int): The look-back in days.
        tidy (bool): Whether the extract is in the tidy shape.

    Returns:
        dt.date | None: The start, or ``None`` when no dates are stored.

    Raises:
        TypeError: If ``days`` is not a whole number.
        ValueError: If ``days`` is negative.
    """
    if isinstance(days, bool) or not isinstance(days, numbers.Integral):
        msg = f"lookback_days must be a whole number of days, got {days!r}."
        raise TypeError(msg)
    if days < 0:
        msg = f"lookback_days must be zero or more, got {days!r}."
        raise ValueError(msg)
    stored = _checked(_stored_rows(path), path, tidy=tidy)
    names = _series(stored, _series_columns(stored, tidy=tidy))
    last = _dates(stored).groupby(names).max().dropna()
    if last.empty:
        return None
    years, rest = divmod(int(days), 365)
    return (last.min() - pd.DateOffset(years=years, days=rest)).date()


def _stored_rows(path: Path) -> pd.DataFrame:
    """
    This function reads a stored extract as text.

    Args:
        path (Path): The stored CSV (it exists and is not empty).

    Returns:
        pd.DataFrame: The rows; only empty cells are missing (``NA`` is a
        code, Namibia).
    """
    return pd.read_csv(path, dtype=str, keep_default_na=False, na_values=[""])


def _dates(frame: pd.DataFrame) -> pd.Series:
    """
    This function returns the dates of an extract, days before 1677 included.

    Args:
        frame (pd.DataFrame): Stored or fetched rows.

    Returns:
        pd.Series: The dates without a time zone, missing where a row has
        none; same index.
    """
    days: dict[Any, dt.datetime] = {
        value: (
            dt.datetime.fromisoformat(value)
            if isinstance(value, str)
            else pd.Timestamp(value)
        ).replace(tzinfo=None)
        for value in frame[_DATE].dropna().unique()
    }
    dates = [days.get(value, pd.NaT) for value in frame[_DATE]]
    return _days(pd.Series(dates, index=frame.index, dtype="datetime64[us]"))


def _series_columns(frame: pd.DataFrame, *, tidy: bool) -> list[str]:
    """
    This function lists the columns that name the series of an extract.

    Args:
        frame (pd.DataFrame): Stored or fetched rows.
        tidy (bool): Whether they are in the tidy shape.

    Returns:
        list[str]: ``key``, or the dimensions in the tidy shape.
    """
    if not tidy:
        return [_KEY]
    return [c for c in frame.columns if c not in {_DATE, *_TIDY_VALUES}]


def _series(frame: pd.DataFrame, columns: Sequence[str]) -> pd.Series:
    """
    This function names the series of each row by its key.

    Args:
        frame (pd.DataFrame): Stored or fetched rows.
        columns (Sequence[str]): The columns that name a series (see
            :func:`_series_columns`), in the key's order.

    Returns:
        pd.Series: The keys (a missing code is empty), same index.
    """
    names, *others = (frame[c].astype("string").fillna("") for c in columns)
    for codes in others:
        names = names + "." + codes
    return names


def _cut_short(
    prior: pd.DataFrame, fresh: pd.DataFrame, start: pd.Timestamp | None, *, tidy: bool
) -> tuple[list[str], list[str]]:
    """
    This function lists the series whose rows before ``start`` a stored extract lacks or has in another unit.

    Args:
        prior (pd.DataFrame): The stored rows.
        fresh (pd.DataFrame): The rows fetched from ``start`` on.
        start (pd.Timestamp | None): The first day asked for.
        tidy (bool): Whether both are in the tidy shape.

    Returns:
        tuple[list[str], list[str]]: The series new to the extract, and those
        with a stored row in a unit that the answer does not give for them.
        Both are empty when the answer covers every stored date.
    """
    if start is None:
        return [], []
    first = _dates(prior).min()
    if pd.isna(first) or start <= first:
        return [], []
    columns = _series_columns(fresh, tidy=tidy)
    units = [
        c
        for c in (("unit",) if tidy else _UNITS)
        if c in prior.columns and c in fresh.columns
    ]
    then, now = (
        set(zip(_series(f, columns), *(f[c].fillna("") for c in units), strict=True))
        for f in (prior, fresh)
    )
    held, served = {series for series, *_ in then}, {series for series, *_ in now}
    return (
        sorted(served - held),
        sorted({series for series, *_ in then - now if series in served}),
    )


def _check_units(
    path: Path, prior: pd.DataFrame, fresh: pd.DataFrame, *, labels: bool
) -> None:
    """
    This function refuses to mix unit codes and unit names in a tidy extract.

    The long shape has other columns with ``labels=False``; the tidy one only
    another text in ``unit``.

    Args:
        path (Path): The stored CSV, for the message.
        prior (pd.DataFrame): The stored tidy rows.
        fresh (pd.DataFrame): The fetched tidy rows, with the same columns.
        labels (bool): The run's ``labels`` setting.

    Raises:
        SchemaChangeError: If the stored rows of a series give its unit as a
            code and the fetched ones as a name, or the other way round.
    """
    columns = _series_columns(fresh, tidy=True)
    now = dict(zip(_series(fresh, columns), fresh["unit"].fillna(""), strict=True))
    stored = set(zip(_series(prior, columns), prior["unit"].fillna(""), strict=True))
    for series, unit in sorted(stored):
        given = now.get(series, "")
        if unit and given and _is_code(unit) != _is_code(given):
            msg = (
                f"{path} holds {series} with the unit {unit!r}, as labels="
                f"{not labels} writes it, and this run gives {given!r}. Use labels="
                f"{not labels} on every run (on the command line, "
                f"{'with' if labels else 'without'} --no-labels), or delete the "
                "file and fetch it again."
            )
            raise SchemaChangeError(msg)


def _joined(fresh: pd.DataFrame, more: pd.DataFrame, *, tidy: bool) -> pd.DataFrame:
    """
    This function joins the rows of two answers, the second one winning.

    Args:
        fresh (pd.DataFrame): The rows of the look-back window.
        more (pd.DataFrame): The rows of some series from an earlier start.
        tidy (bool): Whether both are in the tidy shape.

    Returns:
        pd.DataFrame: One row per series and date, sorted by them.
    """
    keys, _ = _key_value(fresh, tidy=tidy)
    # One unit for both: pandas would join them in nanoseconds, which days
    # before 1677 do not fit.
    parts = [part.astype({_DATE: "datetime64[us]"}) for part in (fresh, more)]
    rows = pd.concat(parts, ignore_index=True).drop_duplicates(keys, keep="last")
    rows = rows.sort_values(keys, kind="stable", ignore_index=True)
    return rows.assign(**{_DATE: _days(rows[_DATE])})


def _left_behind(
    prior: pd.DataFrame, fresh: pd.DataFrame, series: Sequence[str], *, tidy: bool
) -> list[str]:
    """
    This function lists the stored rows of some series that an answer does not hold.

    Args:
        prior (pd.DataFrame): The stored rows.
        fresh (pd.DataFrame): Every row fetched.
        series (Sequence[str]): The series.
        tidy (bool): Whether both are in the tidy shape.

    Returns:
        list[str]: One key per row.
    """
    columns = _series_columns(fresh, tidy=tidy)
    mine = prior[_series(prior, columns).isin(series)]
    served = set(zip(_series(fresh, columns), _dates(fresh), strict=True))
    return [
        name
        for name, day in zip(_series(mine, columns), _dates(mine), strict=True)
        if (name, day) not in served
    ]


def _series_key(series: Sequence[str]) -> str:
    """
    This function builds one key that asks for several series.

    Args:
        series (Sequence[str]): Their keys.

    Returns:
        str: The codes of each dimension joined by ``+``, or a wildcard for
        an empty code or more than ``_MAX_CODES`` codes. It may match other
        series too.
    """
    parts = [
        sorted(set(codes))
        for codes in zip(*(s.split(".") for s in series), strict=True)
    ]
    return ".".join(
        "" if "" in codes or len(codes) > _MAX_CODES else "+".join(codes)
        for codes in parts
    )


def _names(series: Sequence[str]) -> str:
    """
    This function lists series for a log message.

    Args:
        series (Sequence[str]): Their keys.

    Returns:
        str: The first few, and the number of the others.
    """
    named = ", ".join(series[:_MAX_NAMES])
    others = len(series) - _MAX_NAMES
    return f"{named} and {others} more" if others > 0 else named


def _warn_cut_short(
    source: str | Path, prior: pd.DataFrame, series: Sequence[str]
) -> None:
    """
    This function warns that some series lack their earlier rows, or have them in another unit.

    Args:
        source (str | Path): The stored file (or a description of it).
        prior (pd.DataFrame): The stored rows.
        series (Sequence[str]): The series that are new to it or have another
            unit; nothing is logged for none.
    """
    if series:
        _log.warning(
            "Series new to %s, or with another unit than there: %s. The rows "
            "fetched leave out their earlier ones; update once with start='%s' "
            "to read them.",
            source, _names(series), _dates(prior).min().date(),
        )  # fmt: skip


def _apply_update(path: Path, fresh: pd.DataFrame, *, tidy: bool) -> pd.DataFrame:
    """
    This function creates or upserts a CSV extract with wrapkit's ``update_frame``.

    Rows are keyed by the series key and date (in the tidy shape, the
    dimensions and date) and sorted by that key; a change in a compared
    column is a revision. The file is written with the same bytes on every
    run, and a stored file with other columns raises
    ``wrapkit.incremental.SchemaChangeError``.

    Args:
        path (Path): The CSV to create or update.
        fresh (pd.DataFrame): The fetched observations (not empty).
        tidy (bool): Whether the extract is in the tidy shape.

    Returns:
        pd.DataFrame: The rows added or revised (all of ``fresh`` when the
        file was created).
    """
    keys, values = _key_value(fresh, tidy=tidy)
    result = update_frame(
        path, fresh, keys, value_cols=values, number_cols=_numeric(values)
    )
    if result.created:
        _log.info("Created %s with %d rows", path, result.rows)
    elif not result.written:
        _log.info("%s is already up to date", path)
    else:
        _log.info(
            "Upserted %d new/revised rows into %s (%d rows total)",
            len(result.changes), path, result.rows,
        )  # fmt: skip
    return result.changes


def _key_value(fresh: pd.DataFrame, *, tidy: bool) -> tuple[list[str], list[str]]:
    """
    This function returns the key and compared columns of an extract.

    Args:
        fresh (pd.DataFrame): A freshly fetched frame.
        tidy (bool): Whether it is in the tidy shape.

    Returns:
        tuple[list[str], list[str]]: Key columns and value columns.
    """
    if tidy:
        dims = [c for c in fresh.columns if c not in {_DATE, *_TIDY_VALUES}]
        return [*dims, _DATE], list(_TIDY_VALUES)
    dims = _dimension_columns(fresh)
    fixed = {_KEY, _PERIOD, _DATE, *dims, *(f"{d}{_LABEL}" for d in dims)}
    return [_KEY, _DATE], [c for c in fresh.columns if c not in fixed]


def _numeric(values: Sequence[str]) -> list[str]:
    """
    This function returns the value columns to parse as numbers when reading a stored CSV.

    Args:
        values (Sequence[str]): The compared value columns.

    Returns:
        list[str]: ``obs_value`` or ``value``; attributes stay text.
    """
    return [c for c in values if c in {_VALUE, "value"}]


def _comparable(prior: pd.DataFrame, values: Sequence[str]) -> pd.DataFrame:
    """
    This function gives a stored extract the column types of a fetched one.

    ``pandas.read_csv`` turns the codes 368 and 4 into numbers (4.0 beside an
    empty cell), and with ``dtype=str`` the values into text; either would
    make every row look revised.

    Args:
        prior (pd.DataFrame): The stored rows.
        values (Sequence[str]): The compared value columns.

    Returns:
        pd.DataFrame: The rows with numbers in the value column and text in
        the attributes.
    """
    numeric = _numeric(values)
    columns: dict[str, pd.Series] = {}
    for column in (c for c in values if c in prior.columns):
        cells = prior[column]
        if column in numeric:
            columns[column] = pd.to_numeric(cells, errors="coerce")
        elif pd.api.types.is_numeric_dtype(cells):
            text = key_strings(prior, [column], date_cols=())[column]
            columns[column] = text.where(cells.notna())
        else:
            columns[column] = cells.mask(cells.eq("").fillna(value=False))
    return prior.assign(**columns)


def _checked(prior: pd.DataFrame, path: str | Path, *, tidy: bool) -> pd.DataFrame:
    """
    This function checks that a stored extract has the shape being updated.

    Args:
        prior (pd.DataFrame): The stored rows.
        path (str | Path): Their file (or a description of them).
        tidy (bool): Whether the update is in the tidy shape.

    Returns:
        pd.DataFrame: ``prior`` unchanged.

    Raises:
        ValueError: If the file is in the other shape.
    """
    column = "value" if tidy else _VALUE
    if column not in prior.columns:
        shape = "tidy" if tidy else "long"
        msg = f"{path} has no {column!r} column; is it a {shape} extract?"
        raise ValueError(msg)
    return prior

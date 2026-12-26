"""
This module provides the command-line interface: the ``pybis-client`` console script and ``python -m pybis``.

A small :class:`_Cli` facade over :class:`~pybis.client.BIS` that
`python-fire <https://github.com/google/python-fire>`_ turns into subcommands.
:func:`cli` is the console-script entry point: it sets UTF-8 on redirected
output and runs :func:`main`.

Command line:
    pybis-client dataflows --search "exchange"
    pybis-client data WS_CBPOL M.US+GB --start 2024-01 --out policy.csv
    pybis-client update-csv policy.csv WS_CBPOL M.US+GB --tidy
"""

from __future__ import annotations  # For postponed evaluation of annotations

import io  # For switching redirected output to UTF-8
import sys  # For the standard streams
from typing import TYPE_CHECKING  # For imports needed only by the type checker

import requests  # For the network errors the CLI reports

# Shared plumbing of the wrappers (logging, retries, frames, CLI).
from wrapkit.cli import (
    as_text,  # For passing periods on as text
    resolve_out,  # For routing bare filenames into outputs/
    run,  # For running a Fire command with error handling
    set_parse_fns,  # For keeping raw arguments as text
)
from wrapkit.io import write_frame  # For writing frames to files
from wrapkit.log import configure_logging  # For the CLI's log handlers

from pybis.client import BIS, _bulk_flow, _log  # For the client, bulk names and logger
from pybis.frames import _KEY, _PERIOD, _VALUE  # For the long frame's main columns
from pybis.incremental import _LOOKBACK_DAYS  # For the default look-back

if TYPE_CHECKING:
    import pandas as pd  # For the frame type

    from pybis.structure import Availability  # For the availability type


# Columns the CLI prints for the long shape, when present.
_MAIN_COLUMNS = (
    _KEY,
    _PERIOD,
    _VALUE,
    "obs_status",
    "unit_measure",
    "unit_measure_label",
    "unit_mult",
)


# Marks the handlers the CLI installs, so reconfiguring replaces them.
_CLI_HANDLER_FLAG = "_pybis_cli_handler"


def _main_columns(frame: pd.DataFrame) -> list[str]:
    """
    This function picks the columns the CLI prints for a long frame.

    Args:
        frame (pd.DataFrame): A long frame.

    Returns:
        list[str]: Key, period, value, status, unit and multiplier, when
        present.
    """
    return [c for c in _MAIN_COLUMNS if c in frame.columns]


# --------------------------------------------------------------------------- #
# Command line
# --------------------------------------------------------------------------- #
# Bare boolean flags pinned to True by main(), so ``--tidy`` works anywhere.
_BOOL_FLAGS = ("tidy", "wide", "no_labels", "all_codes")

# CLI arguments kept as typed: python-fire would read ``2024-06`` as a
# subtraction, ``1.0`` as a float and ``US,GB`` as a tuple.
_RAW_TEXT_ARGS = (
    "flow",
    "key",
    "dims",
    "dimension",
    "search",
    "start",
    "end",
    "path",
    "out",
    "fmt",
)


def _dims(value: str | None) -> dict[str, str] | None:
    """
    This function parses the CLI's ``--dims`` argument.

    Args:
        value (str | None): ``FREQ=M;REF_AREA=US+GB``.

    Returns:
        dict[str, str] | None: Dimension id to its key part, or ``None``.

    Raises:
        ValueError: If a pair has no ``=``, or a dimension is named twice.
    """
    if value is None:
        return None
    pairs: dict[str, str] = {}
    for part in str(value).split(";"):
        if not part.strip():
            continue
        name, sep, codes = part.partition("=")
        if not sep:
            msg = f"--dims takes DIMENSION=CODE pairs separated by ';', got {part!r}."
            raise ValueError(msg)
        name, codes = name.strip(), codes.strip()
        given = {known.upper(): value for known, value in pairs.items()}
        if (first := given.get(name.upper())) is not None:
            msg = (
                f"--dims names {name.upper()} twice; join several codes with '+': "
                f"{name.upper()}={first}+{codes}."
            )
            raise ValueError(msg)
        pairs[name] = codes
    return pairs


def _asked_key(key: str | None, dims: str | None) -> str | dict[str, str] | None:
    """
    This function returns the key a command asks for, given as a string or by ``--dims``.

    Args:
        key (str | None): The key string.
        dims (str | None): ``DIMENSION=CODE`` pairs separated by ``;``.

    Returns:
        str | dict[str, str] | None: The key, or ``None`` for every series.

    Raises:
        ValueError: If both are given.
    """
    if not dims:
        return key
    if key is not None:
        msg = (
            f"Give a key or --dims, not both: got the key {key!r} and --dims {dims!r}."
        )
        raise ValueError(msg)
    return _dims(dims)


def _availability_text(avail: Availability) -> str:
    """
    This function renders an :class:`Availability` for the CLI.

    Args:
        avail (Availability): The availability.

    Returns:
        str: One line per field, then one per dimension.
    """
    lines = [
        f"flow          {avail.flow}",
        f"series        {avail.series if avail.series is not None else '-'}",
    ]
    lines.extend(
        f"{dim:<13} {len(codes)} codes: {' '.join(codes[:12])}{' ...' if len(codes) > 12 else ''}"  # ruff: ignore[magic-value-comparison] - codes shown per line
        for dim, codes in avail.codes.items()
    )
    return "\n".join(lines)


class _Cli:
    """
    This class is a command-line facade over :class:`BIS`, exposed through python-fire.

    Each method becomes a subcommand. Tables are returned as text; with
    ``--out`` the result is written instead (the suffix picks CSV, Excel,
    Parquet or JSON) and a bare filename goes into ``outputs/``. A series is
    chosen by a key string or by ``--dims "FREQ=M;REF_AREA=US+GB"``.

    The constructor's parameters become global flags, accepted with any
    command: ``--log-level`` and ``--log-file``.
    """

    def __init__(self, log_level: str = "WARNING", log_file: str | None = None) -> None:
        """
        This method sets up CLI logging and a default :class:`BIS` client.

        Tests replace ``BIS`` with a client fed by a fake service.

        Args:
            log_level (str): Console log threshold: ``DEBUG``, ``INFO``,
                ``WARNING`` (default, quiet) or ``ERROR``. Log lines go to
                stderr, so command output on stdout stays clean.
            log_file (str | None): Append a full DEBUG log with timestamps to
                this file. A bare filename is written into ``outputs/``.
        """
        configure_logging(
            _log,
            log_level,
            resolve_out(log_file) if log_file else None,
            flag=_CLI_HANDLER_FLAG,
        )
        self._bis = BIS()

    @staticmethod
    def _show(frame: pd.DataFrame, out: str | None, *, long: bool = False) -> str:
        """
        This method renders a frame as text, or writes it to ``out``.

        Args:
            frame (pd.DataFrame): The result.
            out (str | None): Destination; the suffix picks the format.
            long (bool): A long frame: print only its main columns.

        Returns:
            str: The table, or a status line naming the file written.
        """
        if out:
            written = write_frame(frame, resolve_out(out))
            _log.info("Wrote %d rows to %s", len(frame), written)
            return f"Wrote {len(frame):,} rows -> {written}"
        if frame.empty:
            return "No observations."
        if long:
            frame = frame[_main_columns(frame)]
        return frame.to_string(index=False)

    def dataflows(self, search: str | None = None, out: str | None = None) -> str:
        """
        This method lists the BIS's dataflows.

        Args:
            search (str | None): Text to look for in the agency, id or name.
            out (str | None): Write here instead of printing.

        Returns:
            str: The listing, or a status line when ``out`` is used.
        """
        return self._show(self._bis.dataflows(search), out)

    def dimensions(self, flow: str) -> str:
        """
        This method describes a dataflow's key dimensions.

        Args:
            flow (str): The dataflow.

        Returns:
            str: The table rendered as text.
        """
        return self._bis.dimensions(flow).to_string(index=False)

    def codes(
        self,
        flow: str,
        dimension: str,
        search: str | None = None,
        out: str | None = None,
        *,
        all_codes: bool = False,
    ) -> str:
        """
        This method lists the codes of a dimension or coded attribute.

        Args:
            flow (str): The dataflow.
            dimension (str): The dimension or attribute id.
            search (str | None): Text to look for in the code or name.
            out (str | None): Write here instead of printing.
            all_codes (bool): List the whole code list, not only the codes
                with data.

        Returns:
            str: The listing, or a status line when ``out`` is used.
        """
        frame = self._bis.codes(flow, dimension, search, with_data=not all_codes)
        return self._show(frame, out)

    def build_key(self, flow: str, dims: str | None = None) -> str:
        """
        This method builds a series key from dimension values.

        Args:
            flow (str): The dataflow.
            dims (str | None): ``DIMENSION=CODE`` pairs separated by ``;``.

        Returns:
            str: The key.
        """
        return self._bis.build_key(flow, _dims(dims))

    def availability(
        self, flow: str, key: str | None = None, dims: str | None = None
    ) -> str:
        """
        This method shows what a dataflow, or a key of it, holds.

        Args:
            flow (str): The dataflow.
            key (str | None): A key string; or use ``--dims``, not both.
            dims (str | None): ``DIMENSION=CODE`` pairs separated by ``;``.

        Returns:
            str: Series count and codes with data.
        """
        return _availability_text(self._bis.availability(flow, _asked_key(key, dims)))

    def last_updated(self, flow: str) -> str:
        """
        This method shows when the Data Portal last rebuilt a dataflow's bulk file.

        Args:
            flow (str): The dataflow.

        Returns:
            str: The UTC timestamp, or ``unknown``.
        """
        stamp = self._bis.last_updated(flow)
        return stamp.isoformat() if stamp is not None else "unknown"

    def bulk(self, flow: str, fmt: str = "csv_flat", out: str | None = None) -> str:
        """
        This method downloads a dataflow's bulk zip file.

        Args:
            flow (str): The dataflow.
            fmt (str): The format: csv_flat, csv_col, csv_row,
                sdmx-compact-2.1, sdmx-generic-2.1 or sdmx_edi.
            out (str | None): Where to write the zip; a bare name goes into
                ``outputs/``; by default the file's own name in ``outputs/``.

        Returns:
            str: A status line naming the file written.
        """
        _, name = _bulk_flow(flow, fmt)
        written = self._bis.bulk(flow, fmt, path=resolve_out(out or name))
        return f"Wrote {written.stat().st_size:,} bytes -> {written}"

    def data(
        self,
        flow: str,
        key: str | None = None,
        start: str | None = None,
        end: str | None = None,
        dims: str | None = None,
        first_n: int | None = None,
        last_n: int | None = None,
        out: str | None = None,
        *,
        tidy: bool = False,
        wide: bool = False,
        no_labels: bool = False,
    ) -> str:
        """
        This method fetches data and prints them or writes them to ``out``.

        Args:
            flow (str): The dataflow.
            key (str | None): The key string; or use ``--dims``, not both.
            start (str | None): Inclusive first period.
            end (str | None): Inclusive last period.
            dims (str | None): ``DIMENSION=CODE`` pairs separated by ``;``.
            first_n (int | None): Observations per series from the first.
            last_n (int | None): Observations per series from the latest.
            out (str | None): Write here instead of printing.
            tidy (bool): Return the tidy long shape.
            wide (bool): Return one column per series.
            no_labels (bool): Leave the label columns out.

        Returns:
            str: The rendered table (main columns of the long shape), or a
            status line when ``out`` is used.
        """
        frame = self._bis.data(
            flow, _asked_key(key, dims), as_text(start), as_text(end),
            first_n=first_n, last_n=last_n, labels=not no_labels, wide=wide,
            tidy=tidy,
        )  # fmt: skip
        return self._show(frame, out, long=not (tidy or wide))

    def update_csv(
        self,
        path: str,
        flow: str,
        key: str | None = None,
        start: str | None = None,
        end: str | None = None,
        dims: str | None = None,
        lookback_days: int = _LOOKBACK_DAYS,
        *,
        tidy: bool = False,
        no_labels: bool = False,
    ) -> str:
        """
        This method incrementally updates a CSV and reports the row count.

        Args:
            path (str): CSV to create or update; a bare name goes to ``outputs/``.
            flow (str): The dataflow.
            key (str | None): The key string; or use ``--dims``, not both.
            start (str | None): Inclusive first period.
            end (str | None): Inclusive last period.
            dims (str | None): ``DIMENSION=CODE`` pairs separated by ``;``.
            lookback_days (int): Days re-fetched before the earliest of the
                series' last stored dates; every 365 are one calendar year.
            tidy (bool): Keep the CSV in the tidy long shape.
            no_labels (bool): Leave the label columns out of a long CSV.

        Returns:
            str: A status line with the number of rows added or revised.
        """
        path = resolve_out(path)
        changed = self._bis.update_csv(
            path, flow, _asked_key(key, dims), start=as_text(start),
            end=as_text(end), lookback_days=lookback_days, tidy=tidy,
            labels=not no_labels,
        )  # fmt: skip
        return f"Wrote {len(changed):,} new/revised rows -> {path}"


# Fire stores parse functions on the methods themselves; registering them here
# means fire.Fire(_Cli, ...) behaves the same in tests as through main().
set_parse_fns(_Cli, dict.fromkeys(_RAW_TEXT_ARGS, str))


def main() -> None:
    """
    This function runs the Fire-generated command-line interface.

    An expected error (bad key, period or argument type, unknown dimension,
    missing output folder, HTTP failure) prints a concise ``Error: ...``
    message on stderr and exits with code 1 (a :class:`SystemExit`); the
    traceback goes to the log.
    """
    run(
        _Cli,
        name="pybis-client",
        logger=_log,
        expected=(
            ValueError,
            TypeError,
            RuntimeError,
            OSError,
            requests.RequestException,
        ),
        bool_flags=_BOOL_FLAGS,
    )


def _utf8_pipes() -> None:
    """
    This function writes UTF-8 to stdout and stderr when they are pipes or files.

    On Windows, Python writes to a pipe or a file in the ANSI code page
    (cp1252), so text outside it piped to another program or redirected to a
    file arrives garbled. An interactive console is left alone: Python already
    writes Unicode to it. The original streams are changed, as colorama
    (imported with colorlog) wraps ``sys.stdout`` on Windows and writes
    through to them.
    """
    for stream in (sys.__stdout__, sys.__stderr__):
        if isinstance(stream, io.TextIOWrapper) and not stream.isatty():
            stream.reconfigure(encoding="utf-8")


def cli() -> None:
    """
    This function runs the ``pybis-client`` console script (and ``python -m pybis``).

    The console-script wrapper passes the entry point's return value to
    ``sys.exit``; this returns ``None``, so a successful command exits 0
    after Fire has printed its output. Piped output is UTF-8.
    """
    _utf8_pipes()
    main()

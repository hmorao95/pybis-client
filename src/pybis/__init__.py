"""
This module defines the public package interface for :mod:`pybis`.

This package wraps the Bank for International Settlements (BIS) statistics
API, an SDMX 2.1 REST web service behind the BIS Data Portal: central bank
policy rates, exchange rates, credit, property prices, consumer prices,
banking, debt securities and derivatives statistics, each dataflow's series
addressed by a dot-separated key, plus the Data Portal's bulk files. The
implementation lives in :mod:`pybis.client` (the client),
:mod:`pybis.exceptions`, :mod:`pybis.keys`, :mod:`pybis.periods`,
:mod:`pybis.structure`, :mod:`pybis.frames`, :mod:`pybis.incremental` and
:mod:`pybis.cli` (the command line); the names most callers need are
re-exported here, so ``from pybis import BIS`` is enough.

Exports:
    BIS: The client for dataflows, dimensions, codes, availability, data and
        bulk files.
    Availability: What a dataflow or a key holds (series count and codes).
    KeySpec: What a series key argument accepts (a key string or a mapping
        of dimension values).
    build_key: Build a key from dimension values in key order.
    parse_period: Turn a period label into the first day of the period.
    BASE_URL: Root of the BIS statistics API.
    BULK_URL: Folder of the Data Portal's bulk files.
    BULK_FORMATS: The bulk file formats.
    BIS_LIMIT: The request limit every client keeps to, per host (one a
        second).
    BISError: Raised when the service answers with an error.
    BlockedError: Raised when a host refuses a request with an HTML page.
    RateLimitError: Raised when a client is asked to go faster than
        ``BIS_LIMIT``.
    main: Entry point for the ``python-fire`` command-line interface.
"""

from __future__ import annotations  # For postponed evaluation of annotations

from pybis.cli import main  # For re-exporting the CLI entry point
from pybis.client import (
    BASE_URL,  # For re-exporting the API root
    BIS,  # For re-exporting the client
    BIS_LIMIT,  # For re-exporting the request limit
    BULK_FORMATS,  # For re-exporting the bulk file formats
    BULK_URL,  # For re-exporting the bulk files folder
)
from pybis.exceptions import (
    BISError,  # For re-exporting the service error
    BlockedError,  # For re-exporting the blocked-request error
    RateLimitError,  # For re-exporting the rate-limit error
)
from pybis.keys import KeySpec, build_key  # For re-exporting the key helpers
from pybis.periods import parse_period  # For re-exporting the period parser
from pybis.structure import Availability  # For re-exporting the availability type

#: The package version (also in pyproject.toml and CITATION.cff).
__version__ = "0.1.0"

__all__ = [
    "BASE_URL",
    "BIS",
    "BIS_LIMIT",
    "BULK_FORMATS",
    "BULK_URL",
    "Availability",
    "BISError",
    "BlockedError",
    "KeySpec",
    "RateLimitError",
    "build_key",
    "main",
    "parse_period",
]

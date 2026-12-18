"""This module tests :mod:`pybis.exceptions`."""

from __future__ import annotations  # For postponed evaluation of annotations

from wrapkit import http  # For wrapkit's rate-limit error

from pybis import (
    BISError,  # For the service error
    BlockedError,  # For the blocked-request error
    RateLimitError,  # For the re-exported rate-limit error
    exceptions,  # For the exceptions module
)


def test_exception_hierarchy() -> None:
    """This function checks that service errors are RuntimeErrors; RateLimitError is wrapkit's."""
    assert issubclass(BISError, RuntimeError)
    assert issubclass(BlockedError, BISError)
    assert RateLimitError is http.RateLimitError is exceptions.RateLimitError
    assert exceptions.BISError is BISError

"""Tests for :mod:`pybis.exceptions`."""

from __future__ import annotations

from wrapkit import http

from pybis import BISError, BlockedError, RateLimitError, exceptions


def test_exception_hierarchy() -> None:
    """Service errors are RuntimeErrors; RateLimitError is wrapkit's."""
    assert issubclass(BISError, RuntimeError)
    assert issubclass(BlockedError, BISError)
    assert RateLimitError is http.RateLimitError is exceptions.RateLimitError
    assert exceptions.BISError is BISError

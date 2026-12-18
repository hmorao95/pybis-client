"""
This module defines the exceptions raised by :mod:`pybis`.

:class:`BISError` is an error answer from a BIS service; :class:`BlockedError`
an HTML refusal (HTTP 403). :class:`~wrapkit.http.RateLimitError` (from
wrapkit, re-exported here) is raised for a request rate above
:data:`~pybis.client.BIS_LIMIT`.
"""

from __future__ import annotations  # For postponed evaluation of annotations

# Raised by wrapkit's throttle for a rate above the limit.
from wrapkit.http import RateLimitError  # For re-exporting wrapkit's rate-limit error


class BISError(RuntimeError):
    """This class signals that the BIS service answered with an error."""


class BlockedError(BISError):
    """
    This class signals that a BIS host refused the request with an HTML page (HTTP 403).

    The Data Portal sits behind a content-delivery network that can
    challenge automated clients, and the BIS reserves the right to limit or
    suspend an IP address's access to its APIs without notice.
    """


__all__ = ["BISError", "BlockedError", "RateLimitError"]

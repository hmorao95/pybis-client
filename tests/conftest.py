"""Shared pytest fixtures."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from wrapkit import http

from pybis import BIS
from pybis import cli as cli_module
from pybis import client as client_module
from tests.fakes import FakeBis

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture(autouse=True)
def sleeps(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> list[float]:
    """
    Record wrapkit's sleeps instead of sleeping, on a fresh request budget.

    Every client shares one throttle state per key, so the state is cleared
    for each test; the throttle then spaces requests by recorded sleeps, and
    the suite runs no slower. Tests marked ``live`` really sleep, so they keep
    to the BIS limit.

    Args:
        request (pytest.FixtureRequest): The test, to spot the ``live`` mark.
        monkeypatch (pytest.MonkeyPatch): Patches ``time.sleep`` in wrapkit.

    Returns:
        list[float]: The sleeps requested, in seconds.
    """
    slept: list[float] = []
    if request.node.get_closest_marker("live") is None:
        http._SHARED.clear()
        monkeypatch.setattr("wrapkit.http.time.sleep", slept.append)
    return slept


@pytest.fixture(autouse=True)
def _close_cli_log_handlers() -> Iterator[None]:
    """Remove the handlers a CLI run attached, so no log file stays open."""
    yield
    logger = logging.getLogger("pybis")
    for handler in list(logger.handlers):
        if getattr(handler, cli_module._CLI_HANDLER_FLAG, False):
            logger.removeHandler(handler)
            handler.close()
    logger.setLevel(logging.NOTSET)


@pytest.fixture
def fake() -> FakeBis:
    """The fake service behind the ``client`` fixture."""
    return FakeBis()


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, fake: FakeBis) -> BIS:
    """A client answered by the fake service."""
    monkeypatch.setattr(
        BIS,
        "_request",
        lambda self, path, params=(), *, accept=client_module._STRUCTURE_JSON, missing_ok=False: (
            fake.request(path, params, accept=accept, missing_ok=missing_ok)
        ),
    )
    return BIS()


@pytest.fixture
def cli(client: BIS, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    """The CLI class, building the fake-backed client, run from ``tmp_path``."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli_module, "BIS", lambda: client)
    return cli_module._Cli

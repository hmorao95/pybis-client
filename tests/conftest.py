"""Shared pytest fixtures."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from wrapkit.testing import cli_logger_fixture

from pybis import BIS
from pybis import cli as cli_module
from pybis import client as client_module
from tests.fakes import FakeBis

if TYPE_CHECKING:
    from pathlib import Path

# wrapkit's fixtures: fresh throttles, recorded sleeps, CLI logger reset.
pytest_plugins = ["wrapkit.testing"]


@pytest.fixture(autouse=True)
def sleeps(wrapkit_fresh_throttles: None, wrapkit_sleeps: list[float]) -> list[float]:
    """
    Record wrapkit's sleeps instead of sleeping, on a fresh request budget.

    Every client shares one throttle state per key, so the state is cleared
    for each test; the throttle then spaces requests by recorded sleeps (the
    clock moves only by them), and the suite runs no slower. Tests marked
    ``live`` really sleep, so they keep to the BIS limit.

    Args:
        wrapkit_fresh_throttles (None): Clears the shared throttle state.
        wrapkit_sleeps (list[float]): The recorded sleeps.

    Returns:
        list[float]: The sleeps requested, in seconds.
    """
    return wrapkit_sleeps


# Remove the handlers a CLI run attached, so no log file stays open.
_close_cli_log_handlers = cli_logger_fixture("pybis", cli_module._CLI_HANDLER_FLAG)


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

"""Tests for :mod:`pybis.cli`: the Fire commands and the entry point."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import fire
import pandas as pd
import pytest

from pybis import cli as cli_module
from pybis import client as client_module
from pybis import structure
from tests.fakes import (
    _ZIP,
    CBPOL,
    KEY,
    FakeBis,
    FakeResponse,
    FakeSession,
    _session_client,
)

if TYPE_CHECKING:
    pass


def test_cli_browsing(cli: Any) -> None:
    """Dataflows, dimensions, codes, keys and availability."""
    assert "Central bank policy rates" in fire.Fire(cli, command=["dataflows"])
    assert "WS_XRU" in fire.Fire(cli, command=["dataflows", "--search", "exchange"])
    assert "CL_BIS_GL_REF_AREA" in fire.Fire(cli, command=["dimensions", "WS_CBPOL"])
    assert "United States" in fire.Fire(
        cli, command=["codes", "WS_CBPOL", "ref_area", "--search", "united"]
    )
    assert "Quarterly" not in fire.Fire(cli, command=["codes", "WS_CBPOL", "freq"])
    assert "Quarterly" in fire.Fire(
        cli, command=["codes", "WS_CBPOL", "freq", "--all-codes"]
    )
    key = fire.Fire(
        cli, command=["build-key", "WS_CBPOL", "--dims", "freq=M;ref_area=US+GB"]
    )
    assert key == KEY
    text = fire.Fire(cli, command=["availability", "WS_CBPOL"])
    assert "flow          BIS,WS_CBPOL" in text
    assert "FREQ          2 codes: D M" in text
    assert text.splitlines()[2].endswith(" ...")  # 49 areas, cut to 12
    keyed = fire.Fire(cli, command=["availability", "WS_CBPOL", KEY])
    assert "series        2" in keyed
    by_dims = fire.Fire(cli, command=["availability", "WS_CBPOL", "--dims", "freq=M"])
    assert "REF_AREA      2 codes: GB US" in by_dims


def test_cli_availability_text_without_values() -> None:
    """A missing series count prints as a dash."""
    text = cli_module._availability_text(structure.Availability("A,B", None, {}))
    assert text.splitlines()[1] == "series        -"


def test_cli_last_updated_and_bulk(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """last-updated prints UTC or 'unknown'; bulk writes into outputs/."""
    monkeypatch.chdir(tmp_path)
    session = FakeSession(
        FakeResponse(200, headers={"Last-Modified": "Wed, 02 Dec 2026 09:48:42 GMT"}),
        FakeResponse(200),
        FakeResponse(200, _ZIP),
        FakeResponse(200, _ZIP),
    )
    monkeypatch.setattr(cli_module, "BIS", lambda: _session_client(session))
    assert (
        fire.Fire(cli_module._Cli, command=["last-updated", "WS_CBPOL"])
        == "2026-12-02T09:48:42+00:00"
    )
    assert fire.Fire(cli_module._Cli, command=["last-updated", "WS_CBPOL"]) == "unknown"
    status = fire.Fire(
        cli_module._Cli, command=["bulk", "WS_CBPOL", "--fmt", "csv_col"]
    )
    assert status == f"Wrote 64 bytes -> {Path('outputs') / 'WS_CBPOL_csv_col.zip'}"
    status = fire.Fire(cli_module._Cli, command=["bulk", "WS_CBPOL", "--out", "p.zip"])
    assert status.endswith(str(Path("outputs") / "p.zip"))


def test_cli_data(cli: Any, tmp_path: Path, fake: FakeBis) -> None:
    """Data in each shape, printed or written."""
    text = fire.Fire(cli, command=["data", CBPOL, KEY, "--start", "2026-07"])
    assert "obs_value" in text
    assert "ref_area_label" not in text  # only the main columns are printed
    assert fake.data_calls()[-1][1]["startPeriod"] == "2026-07"
    assert "Per cent per year" in fire.Fire(cli, command=["data", CBPOL, KEY, "--tidy"])
    assert "M.US" in fire.Fire(cli, command=["data", CBPOL, KEY, "--wide"])
    fire.Fire(
        cli,
        command=["data", "WS_CBPOL", "--dims", "freq=M;ref_area=US+GB",
                 "--last-n", "1", "--no-labels"],
    )  # fmt: skip
    assert fake.data_calls()[-1] == (f"data/{CBPOL}/{KEY}", {"lastNObservations": "1"})
    assert fake.calls[-1][2] == client_module._CSV
    status = fire.Fire(cli, command=["data", CBPOL, KEY, "--out", "policy.csv"])
    assert status.endswith(f"-> {Path('outputs') / 'policy.csv'}")
    assert len(pd.read_csv(tmp_path / "outputs" / "policy.csv")) == 10
    assert fire.Fire(cli, command=["data", CBPOL, "M.ZZ"]) == "No observations."


def test_cli_update_csv(cli: Any, fake: FakeBis) -> None:
    """update-csv creates, then reports nothing new."""
    command = ["update-csv", "policy.csv", CBPOL, KEY, "--start", "2026-07", "--tidy"]
    assert fire.Fire(cli, command=command) == (
        f"Wrote 10 new/revised rows -> {Path('outputs') / 'policy.csv'}"
    )
    again = ["update-csv", "policy.csv", CBPOL, KEY, "--lookback-days", "31", "--tidy"]
    assert fire.Fire(cli, command=again).startswith("Wrote 0 new/revised rows")
    assert fake.data_calls()[-1][1] == {"startPeriod": "2026-10-01"}


def test_dims_parsing() -> None:
    """The --dims argument."""
    assert cli_module._dims(None) is None
    assert cli_module._dims("REF_AREA=US+GB; freq = M;;") == {
        "REF_AREA": "US+GB",
        "freq": "M",
    }
    with pytest.raises(ValueError, match="DIMENSION=CODE pairs"):
        cli_module._dims("REF_AREA")


def test_main_turns_errors_into_exit_code(
    cli: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An expected error prints one line and exits 1."""
    monkeypatch.setattr(
        sys, "argv", ["pybis-client", "data", CBPOL, KEY, "--start", "June"]
    )
    with pytest.raises(SystemExit) as excinfo:
        cli_module.main()
    assert excinfo.value.code == 1
    assert "Error: start='June' is not a period" in capsys.readouterr().err


def test_main_runs_and_logs_to_file(
    cli: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The log file collects the fetch summary."""
    monkeypatch.setattr(
        sys,
        "argv",
        ["x", "data", CBPOL, KEY, "--log-file", "run.log", "--log-level", "info"],
    )
    cli_module.main()
    log = (tmp_path / "outputs" / "run.log").read_text("utf-8")
    assert f"WS_CBPOL/{KEY}: fetched 10 rows" in log


def test_main_columns() -> None:
    """The printed columns of the long shape."""
    frame = pd.DataFrame(
        columns=["key", "ref_area", "time_period", "date", "obs_value", "unit_mult"]
    )
    assert cli_module._main_columns(frame) == [
        "key",
        "time_period",
        "obs_value",
        "unit_mult",
    ]


def test_cli_entry_point_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    """``cli()`` sets UTF-8 pipes, runs ``main()`` and returns None (exit 0)."""
    calls: list[str] = []
    monkeypatch.setattr(cli_module, "_utf8_pipes", lambda: calls.append("pipes"))
    monkeypatch.setattr(cli_module, "main", lambda: calls.append("main"))
    assert cli_module.cli() is None  # type: ignore[func-returns-value]
    assert calls == ["pipes", "main"]


def test_utf8_pipes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Redirected streams are switched to UTF-8; a console is left alone."""

    class Stream:
        """A stand-in for a text stream."""

        def __init__(self, *, tty: bool) -> None:
            self.tty = tty
            self.encoding = "cp1252"

        def isatty(self) -> bool:
            return self.tty

        def reconfigure(self, encoding: str) -> None:
            self.encoding = encoding

    piped, console = Stream(tty=False), Stream(tty=True)
    monkeypatch.setattr("pybis.cli.io.TextIOWrapper", Stream)
    monkeypatch.setattr(sys, "__stdout__", piped)
    monkeypatch.setattr(sys, "__stderr__", console)
    cli_module._utf8_pipes()
    assert piped.encoding == "utf-8"
    assert console.encoding == "cp1252"

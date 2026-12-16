import re
import subprocess
import sys

import pytest
from typer.testing import CliRunner

from hartography import __version__
from hartography.browser import BrowserUnavailableError
from hartography.cli import app

runner = CliRunner()


@pytest.mark.behaviour
def test_version_flag_prints_the_package_version() -> None:
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert result.stdout == f"hartography {__version__}\n"


@pytest.mark.behaviour
def test_no_arguments_shows_help() -> None:
    result = runner.invoke(app, [])
    assert result.exit_code == 2
    assert "doctor" in result.stdout


@pytest.mark.behaviour
def test_doctor_launches_chromium() -> None:
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    assert lines[0] == f"hartography {__version__}"
    assert re.fullmatch(r"chromium \d+\.\d+\.\d+\.\d+", lines[1])
    assert lines[2]


@pytest.mark.behaviour
def test_doctor_exits_1_when_chromium_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing() -> None:
        raise BrowserUnavailableError("Chromium for Playwright is not installed.")

    monkeypatch.setattr("hartography.cli.inspect_chromium", missing)
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 1
    assert "not installed" in result.stderr


@pytest.mark.behaviour
def test_module_entry_point_prints_the_version() -> None:
    completed = subprocess.run(
        [sys.executable, "-m", "hartography", "--version"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert completed.stdout == f"hartography {__version__}\n"

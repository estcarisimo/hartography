import re
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hartography import __version__
from hartography.browser import BrowserInfo, BrowserUnavailableError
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
    assert Path(lines[2]).is_file()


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


def _fake_chromium() -> BrowserInfo:
    return BrowserInfo(name="chromium", version="1.2.3.4", executable="/opt/chrome")


@pytest.mark.behaviour
def test_verbose_flag_logs_debug_messages(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("hartography.cli.inspect_chromium", _fake_chromium)
    result = runner.invoke(app, ["-v", "doctor"])
    assert result.exit_code == 0, result.output
    assert "DEBUG hartography.cli: launching headless Chromium" in result.stderr


@pytest.mark.behaviour
def test_without_verbose_no_debug_messages(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("hartography.cli.inspect_chromium", _fake_chromium)
    assert runner.invoke(app, ["-v", "doctor"]).exit_code == 0
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 0, result.output
    assert "DEBUG" not in result.stderr
    assert result.stdout.splitlines()[1:] == ["chromium 1.2.3.4", "/opt/chrome"]

import re
import sys
from pathlib import Path

import pytest
from playwright.sync_api import BrowserType, Error, sync_playwright

from hartography import browser
from hartography.browser import BrowserUnavailableError, inspect_chromium, launch_chromium


@pytest.mark.behaviour
def test_inspect_chromium_reports_a_real_executable() -> None:
    info = inspect_chromium()
    executable = Path(info.executable)
    assert info.name == "chromium"
    assert info.version.split(".")[0].isdigit()
    assert executable.is_file()
    assert "headless_shell" not in executable.as_posix()


@pytest.mark.behaviour
def test_inspect_chromium_launches_the_full_chromium_channel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, object] = {}

    def record(self: BrowserType, **kwargs: object) -> None:
        seen.update(kwargs)
        raise Error("stop after recording the launch arguments")

    monkeypatch.setattr(BrowserType, "launch", record)
    with pytest.raises(BrowserUnavailableError):
        inspect_chromium()
    assert seen == {"channel": "chromium", "headless": True, "chromium_sandbox": True}


@pytest.mark.behaviour
def test_missing_executable_raises_with_install_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(self: BrowserType, **kwargs: object) -> None:
        raise Error("Executable doesn't exist at /ms-playwright/chromium-1/chrome")

    monkeypatch.setattr(BrowserType, "launch", fail)
    with pytest.raises(BrowserUnavailableError) as raised:
        inspect_chromium()
    assert str(raised.value).startswith(browser.INSTALL_HINT)
    assert "Executable doesn't exist" in str(raised.value)


@pytest.mark.behaviour
def test_other_launch_failure_raises_with_launch_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(self: BrowserType, **kwargs: object) -> None:
        raise Error("error while loading shared libraries: libnss3.so")

    monkeypatch.setattr(BrowserType, "launch", fail)
    with pytest.raises(BrowserUnavailableError) as raised:
        inspect_chromium()
    assert str(raised.value).startswith(browser.LAUNCH_HINT)
    assert browser.INSTALL_HINT not in str(raised.value)
    assert "libnss3.so" in str(raised.value)


@pytest.mark.behaviour
@pytest.mark.skipif(sys.platform != "linux", reason="chrome://sandbox reports this on Linux only")
def test_pages_run_inside_the_chromium_sandbox() -> None:
    with sync_playwright() as playwright:
        chromium = launch_chromium(playwright)
        page = chromium.new_page()
        page.goto("chrome://sandbox")
        report = page.inner_text("body")
        chromium.close()
    assert "You are adequately sandboxed." in report


@pytest.mark.behaviour
def test_a_sandbox_failure_raises_with_the_sandbox_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    launches: list[object] = []

    def fail(self: BrowserType, **kwargs: object) -> None:
        launches.append(kwargs)
        raise Error("Chromium sandboxing failed!\nNo usable sandbox!")

    monkeypatch.setattr(BrowserType, "launch", fail)
    with pytest.raises(BrowserUnavailableError) as raised:
        inspect_chromium()
    assert str(raised.value).startswith(browser.SANDBOX_HINT)
    assert "No usable sandbox!" in str(raised.value)
    assert len(launches) == 1


@pytest.mark.behaviour
def test_the_sandbox_hint_names_files_that_exist() -> None:
    root = Path(__file__).parent.parent
    named = re.findall(r"security/[\w.-]*\w", browser.SANDBOX_HINT)
    assert len(named) == 2
    assert all((root / name).is_file() for name in named)

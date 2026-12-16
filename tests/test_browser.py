from pathlib import Path

import pytest
from playwright.sync_api import BrowserType, Error

from hartography import browser
from hartography.browser import BrowserUnavailableError, inspect_chromium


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
    assert seen == {"channel": "chromium", "headless": True}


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

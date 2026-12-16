import pytest
from playwright.sync_api import Error

from hartography import browser
from hartography.browser import BrowserUnavailableError, inspect_chromium


@pytest.mark.behaviour
def test_inspect_chromium_reports_a_real_executable() -> None:
    info = inspect_chromium()
    assert info.name == "chromium"
    assert info.version.split(".")[0].isdigit()
    assert info.executable


@pytest.mark.behaviour
def test_launch_failure_raises_with_install_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(self: object, **kwargs: object) -> None:
        raise Error("Executable doesn't exist")

    monkeypatch.setattr("playwright.sync_api._generated.BrowserType.launch", fail)
    with pytest.raises(BrowserUnavailableError) as raised:
        inspect_chromium()
    assert browser.INSTALL_HINT in str(raised.value)
    assert "Executable doesn't exist" in str(raised.value)

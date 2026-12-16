"""Launch the bundled Chromium and report what is installed."""

from dataclasses import dataclass

from playwright.sync_api import Error, sync_playwright


class BrowserUnavailableError(RuntimeError):
    """Raised when Playwright cannot launch Chromium."""


@dataclass(frozen=True)
class BrowserInfo:
    """Description of the browser that Playwright launched.

    Attributes
    ----------
    name : str
        Browser engine name reported by Playwright, such as ``"chromium"``.
    version : str
        Browser version string, such as ``"150.0.7811.0"``.
    executable : str
        Path of the browser executable that was launched.
    """

    name: str
    version: str
    executable: str


INSTALL_HINT = (
    "Chromium for Playwright is not installed. Run `uv run playwright install chromium` "
    "(add `--with-deps` on a fresh Linux host), or use the container image."
)


def inspect_chromium() -> BrowserInfo:
    """Launch headless Chromium once and return its name, version and executable.

    Returns
    -------
    BrowserInfo
        What Playwright launched.

    Raises
    ------
    BrowserUnavailableError
        If Chromium is not installed or fails to start.
    """
    with sync_playwright() as playwright:
        browser_type = playwright.chromium
        try:
            browser = browser_type.launch(headless=True)
        except Error as error:
            raise BrowserUnavailableError(f"{INSTALL_HINT}\n\n{error.message}") from error
        try:
            return BrowserInfo(
                name=browser_type.name,
                version=browser.version,
                executable=browser_type.executable_path,
            )
        finally:
            browser.close()

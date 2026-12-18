"""Launch the bundled Chromium and report what is installed."""

from dataclasses import dataclass

from playwright.sync_api import Browser, Error, Playwright, sync_playwright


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


CHANNEL = "chromium"

INSTALL_HINT = (
    "Chromium for Playwright is not installed. Install it with the Playwright that came with "
    "hartography: `playwright install chromium` after `uv tool install`, "
    "`pipx run --spec hartography playwright install chromium` after `pipx install`, or "
    "`uv run playwright install chromium` in a clone. Add `--with-deps` on a fresh Linux host, "
    "or use the container image."
)

LAUNCH_HINT = (
    "Chromium is installed but could not be launched. On a fresh Linux host, missing system "
    "libraries are the usual cause: run `playwright install-deps chromium`, or "
    "`uv run playwright install-deps chromium` in a clone."
)

SANDBOX_HINT = (
    "Chromium could not start its sandbox, and hartography does not run Chromium without it. "
    "Run as a non-root user that may create user namespaces. In a container, add "
    "`--security-opt seccomp=security/seccomp-chromium.json`. On Ubuntu 23.10 or later, "
    "install the AppArmor profile `security/apparmor-chromium`. Both files are in the "
    "hartography repository; its `docs/chromium-sandbox.md` explains them."
)

_MISSING_EXECUTABLE = "Executable doesn't exist"
_SANDBOX_FAILURE = "Chromium sandboxing failed"


def _explain(error: Error) -> str:
    """Return the hint that matches a Playwright launch error.

    Parameters
    ----------
    error : playwright.sync_api.Error
        The error raised by ``BrowserType.launch``.

    Returns
    -------
    str
        ``INSTALL_HINT`` when the executable is missing, ``SANDBOX_HINT`` when Chromium could
        not start its sandbox, ``LAUNCH_HINT`` otherwise.
    """
    if _MISSING_EXECUTABLE in error.message:
        return INSTALL_HINT
    if _SANDBOX_FAILURE in error.message:
        return SANDBOX_HINT
    return LAUNCH_HINT


def launch_chromium(playwright: Playwright) -> Browser:
    """Launch the full Chromium build in headless mode with its sandbox on.

    The full Chromium build is launched (Playwright's ``chromium`` channel), not the
    stripped-down headless shell, so pages load the way they do in Chrome. Playwright turns
    Chromium's sandbox off unless asked; here it is on, and there is no unsandboxed fallback.

    Parameters
    ----------
    playwright : playwright.sync_api.Playwright
        A started Playwright instance.

    Returns
    -------
    playwright.sync_api.Browser
        The running browser. The caller closes it.

    Raises
    ------
    BrowserUnavailableError
        If Chromium is not installed, cannot start its sandbox or fails to start.
    """
    try:
        return playwright.chromium.launch(channel=CHANNEL, headless=True, chromium_sandbox=True)
    except Error as error:
        raise BrowserUnavailableError(f"{_explain(error)}\n\n{error.message}") from error


def inspect_chromium() -> BrowserInfo:
    """Launch Chromium once in headless mode and return its name, version and executable.

    Returns
    -------
    BrowserInfo
        What Playwright launched.

    Raises
    ------
    BrowserUnavailableError
        If Chromium is not installed, cannot start its sandbox or fails to start.
    """
    with sync_playwright() as playwright:
        browser_type = playwright.chromium
        browser = launch_chromium(playwright)
        try:
            return BrowserInfo(
                name=browser_type.name,
                version=browser.version,
                executable=browser_type.executable_path,
            )
        finally:
            browser.close()

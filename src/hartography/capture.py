"""Load a page in Chromium and record its HAR."""

import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from playwright.sync_api import Browser, BrowserContext, Error, sync_playwright

from hartography.browser import launch_chromium

logger = logging.getLogger(__name__)

SCHEMES = frozenset({"http", "https"})
SCHEME_PREFIX = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://")


class CaptureError(RuntimeError):
    """Raised when the page cannot be loaded."""


@dataclass(frozen=True)
class CaptureResult:
    """What one capture produced.

    Attributes
    ----------
    url : str
        URL that was requested, after normalization.
    final_url : str
        URL of the page after redirects.
    browser_version : str
        Version of the Chromium build that loaded the page.
    started_at : datetime
        When the capture started, in UTC.
    har_path : pathlib.Path
        Where the HAR was written.
    """

    url: str
    final_url: str
    browser_version: str
    started_at: datetime
    har_path: Path


def normalize_url(raw: str) -> str:
    """Return an absolute HTTP(S) URL for what the user typed.

    A bare host name such as ``example.com`` becomes ``https://example.com/``.

    Parameters
    ----------
    raw : str
        A URL or a host name.

    Returns
    -------
    str
        The URL with a scheme and at least ``/`` as its path.

    Raises
    ------
    ValueError
        If the URL has a scheme other than ``http`` or ``https``, no host, an invalid port, or a
        user name or password (which would end up in the HAR and the summary).
    """
    text = raw.strip()
    if not SCHEME_PREFIX.match(text):
        text = f"https://{text}"
    parts = urlsplit(text)
    if parts.scheme.lower() not in SCHEMES:
        raise ValueError(f"only http and https URLs can be captured, not {raw!r}")
    if not parts.hostname:
        raise ValueError(f"no host name in {raw!r}")
    if parts.username is not None or parts.password is not None:
        raise ValueError(f"remove the user name and password from {raw!r}")
    try:
        port = parts.port
    except ValueError as error:
        raise ValueError(f"invalid port in {raw!r}: {error}") from error
    if port == 0:
        raise ValueError(f"invalid port in {raw!r}: 0")
    return urlunsplit(
        (parts.scheme.lower(), parts.netloc, parts.path or "/", parts.query, parts.fragment)
    )


def capture(
    url: str,
    har_path: Path,
    *,
    timeout: float = 30.0,
    settle: float = 2.0,
    ignore_https_errors: bool = False,
) -> CaptureResult:
    """Load ``url`` in headless Chromium and write its HAR to ``har_path``.

    The HAR records every request with its server IP address and, for HTTPS, the TLS details
    Chromium reported. Response bodies are left out; their sizes are kept.

    Parameters
    ----------
    url : str
        Absolute HTTP(S) URL to load.
    har_path : pathlib.Path
        Where to write the HAR. Its directory must exist.
    timeout : float, default 30.0
        Seconds to wait for the page's ``load`` event.
    settle : float, default 2.0
        Seconds to keep recording after ``load``, for requests the page makes late.
    ignore_https_errors : bool, default False
        Load pages whose certificate Chromium rejects, such as an expired or self-signed one.

    Returns
    -------
    CaptureResult
        The final URL, the browser version and where the HAR is.

    Raises
    ------
    hartography.browser.BrowserUnavailableError
        If Chromium cannot be launched.
    CaptureError
        If the page does not load within ``timeout`` or the HAR cannot be written. The HAR is
        recorded to ``<name>.partial`` next to ``har_path`` and moved onto ``har_path`` only
        when the capture succeeds, so a failed capture leaves any earlier file untouched.
    """
    started_at = datetime.now(tz=UTC)
    partial = har_path.with_name(f"{har_path.name}.partial")
    with sync_playwright() as playwright:
        browser = launch_chromium(playwright)
        browser_version = browser.version
        try:
            try:
                context = browser.new_context(
                    record_har_path=partial,
                    record_har_mode="full",
                    record_har_content="omit",
                    ignore_https_errors=ignore_https_errors,
                )
            except Error as error:
                raise CaptureError(
                    f"could not open a browser for {url}: {error.message}"
                ) from error
            final_url = _record(context, url, timeout=timeout, settle=settle)
        except CaptureError:
            partial.unlink(missing_ok=True)
            raise
        finally:
            _close_browser(browser)
    try:
        partial.replace(har_path)
    except OSError as error:
        partial.unlink(missing_ok=True)
        raise CaptureError(f"could not write the HAR to {har_path}: {error}") from error
    return CaptureResult(
        url=url,
        final_url=final_url,
        browser_version=browser_version,
        started_at=started_at,
        har_path=har_path,
    )


def _close_browser(browser: Browser) -> None:
    """Close ``browser``, logging instead of raising if that fails.

    The HAR is complete once its context is closed, so a failure here does not change the
    outcome of the capture.

    Parameters
    ----------
    browser : playwright.sync_api.Browser
        The browser to close.
    """
    try:
        browser.close()
    except Error as error:
        logger.warning("could not close the browser: %s", error.message)


def _record(context: BrowserContext, url: str, *, timeout: float, settle: float) -> str:
    """Load ``url`` in ``context``, keep recording for ``settle`` seconds, then close it.

    Closing the context writes the HAR.

    Parameters
    ----------
    context : playwright.sync_api.BrowserContext
        A context created with ``record_har_path``.
    url : str
        Absolute HTTP(S) URL to load.
    timeout : float
        Seconds to wait for the page's ``load`` event.
    settle : float
        Seconds to keep recording after ``load``.

    Returns
    -------
    str
        URL of the page after redirects.

    Raises
    ------
    CaptureError
        If the page does not load or the HAR cannot be written.
    """
    try:
        final_url = _load(context, url, timeout=timeout, settle=settle)
    except CaptureError:
        _discard(context, url)
        raise
    try:
        context.close()
    except Error as error:
        raise CaptureError(f"could not write the HAR for {url}: {error.message}") from error
    return final_url


def _load(context: BrowserContext, url: str, *, timeout: float, settle: float) -> str:
    """Open a page in ``context``, load ``url`` and wait ``settle`` seconds.

    Parameters
    ----------
    context : playwright.sync_api.BrowserContext
        The recording context.
    url : str
        Absolute HTTP(S) URL to load.
    timeout : float
        Seconds to wait for the page's ``load`` event.
    settle : float
        Seconds to keep recording after ``load``.

    Returns
    -------
    str
        URL of the page after redirects.

    Raises
    ------
    CaptureError
        If the page does not load or the browser fails while recording.
    """
    try:
        page = context.new_page()
        logger.debug("loading %s", url)
        try:
            page.goto(url, wait_until="load", timeout=timeout * 1000)
        except Error as error:
            raise CaptureError(f"could not load {url}: {error.message}") from error
        page.wait_for_timeout(settle * 1000)
        return page.url
    except Error as error:
        raise CaptureError(f"capture of {url} failed: {error.message}") from error


def _discard(context: BrowserContext, url: str) -> None:
    """Close ``context`` after a failed capture without hiding why the capture failed.

    Parameters
    ----------
    context : playwright.sync_api.BrowserContext
        The recording context.
    url : str
        URL whose capture failed, for the log message.
    """
    try:
        context.close()
    except Error as error:
        logger.warning(
            "could not close the browser after the failed capture of %s: %s", url, error.message
        )

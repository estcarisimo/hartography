"""Load a page in Chromium and record its HAR."""

import json
import logging
import re
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from playwright.sync_api import (
    Browser,
    BrowserContext,
    Error,
    Frame,
    Page,
    Response,
    sync_playwright,
)

from hartography.browser import launch_chromium
from hartography.har import load_har, sanitize

logger = logging.getLogger(__name__)

SCHEMES = frozenset({"http", "https"})
SCHEME_PREFIX = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://")
STATUSES_WITHOUT_DOCUMENT = frozenset({204, 205})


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
    page_status : int or None
        HTTP status of the document at ``final_url``, or ``None`` if Chromium reported none.
    browser_version : str
        Version of the Chromium build that loaded the page.
    started_at : datetime
        When the capture started, in UTC.
    har_path : pathlib.Path
        Where the HAR was written.
    """

    url: str
    final_url: str
    page_status: int | None
    browser_version: str
    started_at: datetime
    har_path: Path


class _PageStatus:
    """Follows the HTTP status of the document that a page shows.

    The response that ``page.goto`` returns is not enough: a page can move to another one by
    itself while it is recorded, and the status has to belong to the page it ended on. Responses
    to subresources and iframes are ignored.

    Attributes
    ----------
    current : int or None
        Status of the document in the main frame, or ``None`` if Chromium reported none.
    """

    def __init__(self, page: Page) -> None:
        """Start following ``page``, which must not have loaded anything yet.

        Parameters
        ----------
        page : playwright.sync_api.Page
            The page to follow.
        """
        self.current: int | None = None
        self._received: int | None = None
        self._page = page
        page.on("response", self._on_response)
        page.on("framenavigated", self._on_navigated)

    def _on_response(self, response: Response) -> None:
        """Remember the status of a response that may become the page's document.

        Parameters
        ----------
        response : playwright.sync_api.Response
            Any response the page received. The browser stays on the old document after a 204 or
            a 205, so those do not count.
        """
        if (
            response.request.is_navigation_request()
            and response.frame == self._page.main_frame
            and response.status not in STATUSES_WITHOUT_DOCUMENT
        ):
            self._received = response.status

    def _on_navigated(self, frame: Frame) -> None:
        """Take the remembered status when the main frame shows a new document.

        Parameters
        ----------
        frame : playwright.sync_api.Frame
            The frame that navigated. An HTTP URL without a new response is the same document
            under another URL, as after ``history.pushState``, and keeps its status. Any other
            URL, such as ``about:blank``, has none.
        """
        if frame != self._page.main_frame:
            return
        if self._received is not None or urlsplit(frame.url).scheme not in SCHEMES:
            self.current = self._received
        self._received = None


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
    """Load ``url`` in headless Chromium and write its sanitized HAR to ``har_path``.

    The HAR records every request with its server IP address and, for HTTPS, the TLS details
    Chromium reported. Bodies are left out and their sizes are kept; cookies and credentials are
    removed by :func:`hartography.har.sanitize`. Chromium's own recording stays in a temporary
    directory that only the current user can read and that is deleted before this function
    returns or raises.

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
        The final URL and its HTTP status, the browser version and where the HAR is.

    Raises
    ------
    hartography.browser.BrowserUnavailableError
        If Chromium cannot be launched.
    CaptureError
        If the page does not load within ``timeout`` or the HAR cannot be written. The
        sanitized HAR is written to ``<name>.partial`` next to ``har_path`` and then moved onto
        ``har_path``, so a failed capture leaves any earlier file untouched.
    """
    started_at = datetime.now(tz=UTC)
    with tempfile.TemporaryDirectory(prefix="hartography-") as directory:
        recording = Path(directory) / "recording.har"
        with sync_playwright() as playwright:
            browser = launch_chromium(playwright)
            browser_version = browser.version
            try:
                try:
                    context = browser.new_context(
                        record_har_path=recording,
                        record_har_mode="full",
                        record_har_content="omit",
                        ignore_https_errors=ignore_https_errors,
                    )
                except Error as error:
                    raise CaptureError(
                        f"could not open a browser for {url}: {error.message}"
                    ) from error
                final_url, page_status = _record(context, url, timeout=timeout, settle=settle)
            finally:
                _close_browser(browser)
        _save_sanitized(recording, har_path)
    return CaptureResult(
        url=url,
        final_url=final_url,
        page_status=page_status,
        browser_version=browser_version,
        started_at=started_at,
        har_path=har_path,
    )


def _save_sanitized(recording: Path, har_path: Path) -> None:
    """Sanitize the HAR in ``recording`` and move the result onto ``har_path``.

    Parameters
    ----------
    recording : pathlib.Path
        The HAR as Chromium recorded it, with cookies and credentials.
    har_path : pathlib.Path
        Where the sanitized HAR goes. An earlier file there is replaced.

    Raises
    ------
    CaptureError
        If the recording is not a HAR or the sanitized HAR cannot be written. ``har_path`` is
        left as it was and no ``.partial`` file stays behind.
    """
    partial = har_path.with_name(f"{har_path.name}.partial")
    try:
        document = load_har(recording)
        sanitize(document)
        try:
            partial.write_text(json.dumps(document, indent=2), encoding="utf-8")
            partial.replace(har_path)
        finally:
            partial.unlink(missing_ok=True)
    except (OSError, ValueError) as error:
        raise CaptureError(f"could not write the HAR to {har_path}: {error}") from error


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


def _record(
    context: BrowserContext, url: str, *, timeout: float, settle: float
) -> tuple[str, int | None]:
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
    tuple of str and int or None
        URL of the page after redirects, and its HTTP status if Chromium reported one.

    Raises
    ------
    CaptureError
        If the page does not load or the HAR cannot be written.
    """
    try:
        loaded = _load(context, url, timeout=timeout, settle=settle)
    except CaptureError:
        _discard(context, url)
        raise
    try:
        context.close()
    except Error as error:
        raise CaptureError(f"could not write the HAR for {url}: {error.message}") from error
    return loaded


def _load(
    context: BrowserContext, url: str, *, timeout: float, settle: float
) -> tuple[str, int | None]:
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
    tuple of str and int or None
        URL of the page after redirects, and its HTTP status if Chromium reported one.

    Raises
    ------
    CaptureError
        If the page does not load or the browser fails while recording.
    """
    try:
        page = context.new_page()
        status = _PageStatus(page)
        logger.debug("loading %s", url)
        try:
            page.goto(url, wait_until="load", timeout=timeout * 1000)
        except Error as error:
            raise CaptureError(f"could not load {url}: {error.message}") from error
        page.wait_for_timeout(settle * 1000)
        return page.url, status.current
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

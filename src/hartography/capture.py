"""Load a page in Chromium and record its HAR."""

import json
import logging
import re
import tempfile
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from time import sleep
from typing import Any, NamedTuple
from urllib.parse import urlsplit, urlunsplit

from playwright.sync_api import (
    Browser,
    BrowserContext,
    Error,
    Frame,
    Page,
    Request,
    Response,
    sync_playwright,
)

from hartography.browser import launch_chromium
from hartography.har import load_har, sanitize, server_ip, strip_userinfo
from hartography.walk import (
    FIRST_ERROR_STATUS,
    TOO_MANY_REQUESTS,
    Frontier,
    Link,
    NotVisited,
    PageVisit,
    Robots,
    RobotsOutcome,
    StopReason,
    Walk,
    display_url,
    origin,
    parse_robots,
    visit_traffic,
)

logger = logging.getLogger(__name__)

SCHEMES = frozenset({"http", "https"})
SCHEME_PREFIX = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://")
STATUSES_WITHOUT_DOCUMENT = frozenset({204, 205})
DEFAULT_MAX_PAGES = 10
DEFAULT_PAUSE = 5.0
ROBOTS_REDIRECTS = 5
NET_ERROR = re.compile(r"net::(ERR_[A-Z0-9_]+)")
ERRORS_AFTER_AN_ANSWER = frozenset(
    {"ERR_HTTP_RESPONSE_CODE_FAILURE", "ERR_INVALID_AUTH_CREDENTIALS"}
)
LINKS = "a[href], area[href]"
READ_LINKS = """elements => elements.map(element => {
    const href = element.getAttribute("href");
    let url = href;
    try { url = new URL(href, element.baseURI).href; } catch (error) {}
    return [href, url, element.hasAttribute("download")];
})"""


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
        URL of the page after redirects, without a user name or a password.
    page_status : int or None
        HTTP status of the document at ``final_url``, or ``None`` if Chromium reported none.
    browser_version : str
        Version of the Chromium build that loaded the page.
    started_at : datetime
        When the capture started, in UTC.
    har_path : pathlib.Path
        Where the HAR was written.
    walk : Walk or None, default None
        The pages visited after the entry page, or ``None`` if links were not followed.
    """

    url: str
    final_url: str
    page_status: int | None
    browser_version: str
    started_at: datetime
    har_path: Path
    walk: Walk | None = None


class _Peer(NamedTuple):
    """Who sent one response, as Chromium reported it with the response headers.

    Attributes
    ----------
    status : int
        HTTP status of the response.
    address : str or None
        Server IP address, or ``None`` if Chromium reported none.
    tls : dict or None
        TLS details, with the keys of the HAR's ``_securityDetails``, or ``None``.
    """

    status: int
    address: str | None
    tls: dict[str, Any] | None


class _Recording:
    """The HAR of one browser context, completed with the peers that Playwright leaves out.

    Playwright writes the server address and the TLS details of a response only when the request
    finishes. A response that was cut, aborted or still open when the capture ended has neither
    in the HAR, although Chromium reported both for it.

    Attributes
    ----------
    path : pathlib.Path
        Where Playwright writes the HAR when the context closes.
    """

    def __init__(self, path: Path) -> None:
        """Describe a recording that has not started.

        Parameters
        ----------
        path : pathlib.Path
            Where Playwright writes the HAR when the context closes.
        """
        self.path = path
        self._requests: list[Request] = []
        self._unfinished: dict[Request, Response] = {}
        self._peers: dict[tuple[str, str], list[_Peer | None]] = {}

    def follow(self, context: BrowserContext) -> None:
        """Start following ``context``, which must not have loaded anything yet.

        Parameters
        ----------
        context : playwright.sync_api.BrowserContext
            The context that records to ``path``.
        """
        context.on("request", self._requests.append)
        context.on("response", self._on_response)
        context.on("requestfinished", self._on_finished)

    def _on_response(self, response: Response) -> None:
        """Remember a response until its request finishes.

        Parameters
        ----------
        response : playwright.sync_api.Response
            Any response in the context.
        """
        self._unfinished[response.request] = response

    def _on_finished(self, request: Request) -> None:
        """Forget a response that Playwright records whole.

        Parameters
        ----------
        request : playwright.sync_api.Request
            A request that finished.
        """
        self._unfinished.pop(request, None)

    def read_peers(self) -> None:
        """Ask for the peer of every response that did not finish, while the context is open."""
        peers: dict[tuple[str, str], list[_Peer | None]] = {}
        for request in tuple(self._requests):
            response = self._unfinished.get(request)
            peers.setdefault((request.method, request.url), []).append(
                self._read_peer(response) if response is not None else None
            )
        self._peers = {key: found for key, found in peers.items() if any(found)}

    def _read_peer(self, response: Response) -> _Peer | None:
        """Ask for the peer of one response.

        Parameters
        ----------
        response : playwright.sync_api.Response
            A response whose request did not finish.

        Returns
        -------
        _Peer or None
            The peer, or ``None`` if the browser no longer has it.
        """
        try:
            server = response.server_addr()
            details = response.security_details()
        except Error as error:
            logger.warning(
                "could not read the server address of %s: %s",
                display_url(response.url)[0],
                error.message,
            )
            return None
        return _Peer(
            response.status,
            server["ipAddress"] if server else None,
            dict(details) if details else None,
        )

    def load(self) -> dict[str, Any]:
        """Read the HAR and add the peers that :meth:`read_peers` found.

        A peer goes to the entry of its own request: the requests with one method and URL are in
        the same order in the HAR, which can also have later ones. If the HAR has fewer, or an
        entry has another status, it stays without an address.

        Returns
        -------
        dict
            The HAR document, not sanitized.

        Raises
        ------
        OSError
            If the file cannot be read.
        ValueError
            If it is not a HAR.
        """
        document = load_har(self.path)
        for (method, url), peers in self._peers.items():
            entries = [
                entry
                for entry in document["log"]["entries"]
                if (entry["request"]["method"], entry["request"]["url"]) == (method, url)
            ]
            if len(entries) < len(peers):
                logger.warning(
                    "could not tell which response of %s an address belongs to",
                    display_url(url)[0],
                )
                continue
            for entry, peer in zip(entries, peers, strict=False):
                if peer is None or entry["response"]["status"] != peer.status:
                    continue
                if peer.address is not None and server_ip(entry) is None:
                    entry["serverIPAddress"] = peer.address
                if peer.tls is not None:
                    entry.setdefault("_securityDetails", peer.tls)
        return document


@dataclass(frozen=True)
class _Loaded:
    """What one page load gave.

    Attributes
    ----------
    final_url : str
        URL of the page after redirects, without a user name or a password.
    status : int or None
        HTTP status of its document, or ``None`` if Chromium reported none.
    links : tuple of Link or None
        Links of the rendered page, or ``None`` if they were not read or could not be.
    """

    final_url: str
    status: int | None
    links: tuple[Link, ...] | None


@dataclass(frozen=True)
class _Visit:
    """A page load of a walk whose HAR has not been read yet.

    Attributes
    ----------
    url : str
        URL that was loaded.
    final_url : str
        URL of the page it ended on.
    depth : int
        Links followed from the entry page.
    status : int or None
        HTTP status of its document.
    error : str or None
        Short code of why it did not load, or ``None``.
    links : int or None
        Links read on the page, or ``None`` if they could not be read.
    recording : _Recording
        Its HAR.
    """

    url: str
    final_url: str
    depth: int
    status: int | None
    error: str | None
    links: int | None
    recording: _Recording


@dataclass(frozen=True)
class _Walked:
    """What a walk did, before its HARs are read.

    Attributes
    ----------
    visits : list of _Visit
        Every page load in order, the entry page first.
    frontier : Frontier or None
        The pages it found, with its counts, or ``None`` if the entry page ended on no HTTP(S)
        URL.
    robots : Robots or None
        The site's ``robots.txt``, or ``None`` if it was not asked for.
    stopped_by : StopReason or None
        Why it ended before it ran out of pages, or ``None``.
    """

    visits: list[_Visit]
    frontier: Frontier | None
    robots: Robots | None
    stopped_by: StopReason | None


class _PageStatus:
    """Follows the HTTP status of the document that a page shows.

    The response that ``page.goto`` returns is not enough: a page can move to another one by
    itself while it is recorded, and the status has to belong to the page it ended on. Responses
    to subresources and iframes are ignored.

    Attributes
    ----------
    current : int or None
        Status of the document in the main frame, or ``None`` if Chromium reported none.
    answer : tuple of str and int, or None
        URL and status of the last response to a navigation of the main frame, or ``None``.
    """

    def __init__(self, page: Page) -> None:
        """Start following ``page``, which must not have loaded anything yet.

        Parameters
        ----------
        page : playwright.sync_api.Page
            The page to follow.
        """
        self.current: int | None = None
        self.answer: tuple[str, int] | None = None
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
            self.answer = (response.url, response.status)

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
    depth: int = 0,
    max_pages: int = DEFAULT_MAX_PAGES,
    pause: float = DEFAULT_PAUSE,
) -> CaptureResult:
    """Load ``url`` in headless Chromium and write its sanitized HAR to ``har_path``.

    The HAR records every request with its server IP address and, for HTTPS, the TLS details
    Chromium reported. Bodies are left out and their sizes are kept; cookies and credentials are
    removed by :func:`hartography.har.sanitize`. Chromium's own recording stays in a temporary
    directory that only the current user can read and that is deleted before this function
    returns or raises.

    With ``depth`` above 0, the links of the rendered page are followed breadth first, see
    :func:`_walk`. Each page is loaded in a new browser context, without the cookies or the cache
    of the others, and the HAR holds the requests of every page.

    Parameters
    ----------
    url : str
        Absolute HTTP(S) URL to load.
    har_path : pathlib.Path
        Where to write the HAR. Its directory must exist.
    timeout : float, default 30.0
        Seconds to wait for each page's ``load`` event.
    settle : float, default 2.0
        Seconds to keep recording after ``load``, for requests the page makes late.
    ignore_https_errors : bool, default False
        Load pages whose certificate Chromium rejects, such as an expired or self-signed one.
    depth : int, default 0
        Deepest level of links to follow; 0 loads the entry page alone.
    max_pages : int, default 10
        Most page loads, the entry page included.
    pause : float, default 5.0
        Seconds to wait before each page load after the first.

    Returns
    -------
    CaptureResult
        The final URL and its HTTP status, the browser version, where the HAR is, and the walk.

    Raises
    ------
    ValueError
        If ``depth`` or ``pause`` is negative or ``max_pages`` is below 1.
    hartography.browser.BrowserUnavailableError
        If Chromium cannot be launched.
    CaptureError
        If the entry page does not load within ``timeout``, a browser context cannot be opened or
        the HAR cannot be written. Other pages that fail are recorded in the walk. The sanitized
        HAR is written to ``<name>.partial`` next to ``har_path`` and then moved onto
        ``har_path``, so a failed capture leaves any earlier file untouched.
    """
    if depth < 0 or pause < 0 or max_pages < 1:
        raise ValueError(f"invalid walk: depth {depth}, max_pages {max_pages}, pause {pause}")
    started_at = datetime.now(tz=UTC)
    with tempfile.TemporaryDirectory(prefix="hartography-") as directory:
        recording = _Recording(Path(directory) / "recording.har")
        with sync_playwright() as playwright:
            browser = launch_chromium(playwright)
            browser_version = browser.version
            try:
                context = _open(browser, url, recording, ignore_https_errors=ignore_https_errors)
                entry = _record(
                    context, recording, url, timeout=timeout, settle=settle, links=depth > 0
                )
                walked = None
                if depth > 0:
                    first = _Visit(
                        url, entry.final_url, 0, entry.status, None, _count_links(entry), recording
                    )
                    walked = _walk(
                        browser,
                        Path(directory),
                        first,
                        entry,
                        depth=depth,
                        pause=pause,
                        max_pages=max_pages,
                        timeout=timeout,
                        settle=settle,
                        ignore_https_errors=ignore_https_errors,
                    )
            finally:
                _close_browser(browser)
        visits = walked.visits if walked else []
        traffic = _save_sanitized([visit.recording for visit in visits] or [recording], har_path)
    walk = None
    if walked:
        walk = Walk(
            max_depth=depth,
            max_pages=max_pages,
            pause=pause,
            origin=walked.frontier.site if walked.frontier else None,
            robots=walked.robots,
            pages=tuple(
                PageVisit(
                    url=visit.url,
                    final_url=visit.final_url,
                    depth=visit.depth,
                    status=visit.status,
                    error=visit.error,
                    links=visit.links,
                    requests=requests,
                    failed_requests=failed,
                    transfer_bytes=received,
                )
                for visit, (requests, failed, received) in zip(visits, traffic, strict=True)
            ),
            stopped_by=walked.stopped_by,
            not_visited=walked.frontier.not_visited if walked.frontier else Counter(),
            skipped=walked.frontier.skipped if walked.frontier else Counter(),
        )
    return CaptureResult(
        url=url,
        final_url=entry.final_url,
        page_status=entry.status,
        browser_version=browser_version,
        started_at=started_at,
        har_path=har_path,
        walk=walk,
    )


def _open(
    browser: Browser, url: str, recording: _Recording, *, ignore_https_errors: bool
) -> BrowserContext:
    """Open a browser context that records its HAR to ``recording``.

    Parameters
    ----------
    browser : playwright.sync_api.Browser
        The browser.
    url : str
        URL that the context is for, for the error message.
    recording : _Recording
        Where the HAR goes when the context closes.
    ignore_https_errors : bool
        Load pages whose certificate Chromium rejects.

    Returns
    -------
    playwright.sync_api.BrowserContext
        A context without cookies, cache or downloads.

    Raises
    ------
    CaptureError
        If the context cannot be opened.
    """
    try:
        context = browser.new_context(
            record_har_path=recording.path,
            record_har_mode="full",
            record_har_content="omit",
            ignore_https_errors=ignore_https_errors,
            accept_downloads=False,
        )
    except Error as error:
        raise CaptureError(f"could not open a browser for {url}: {error.message}") from error
    recording.follow(context)
    return context


def _walk(
    browser: Browser,
    directory: Path,
    first: _Visit,
    entry: _Loaded,
    *,
    depth: int,
    max_pages: int,
    pause: float,
    timeout: float,
    settle: float,
    ignore_https_errors: bool,
) -> _Walked:
    """Visit the pages of the entry page's origin that its links lead to, breadth first.

    Only the links of a page that ended on the origin, on a URL that ``robots.txt`` allows, with
    a status below 400 are read, so an error page, a block page or a redirect out of bounds leads
    nowhere. The site's ``robots.txt`` is asked for once,
    outside the recording, and its rules apply to every page but the entry page. A page that
    answers 429 stops the walk.

    Parameters
    ----------
    browser : playwright.sync_api.Browser
        The browser.
    directory : pathlib.Path
        Private temporary directory for the recordings.
    first : _Visit
        The entry page's load.
    entry : _Loaded
        What it gave.
    depth : int
        Deepest level to visit.
    max_pages : int
        Most page loads, the entry page included.
    pause : float
        Seconds to wait before each load.
    timeout : float
        Seconds to wait for each page's ``load`` event.
    settle : float
        Seconds to keep recording after it.
    ignore_https_errors : bool
        Load pages whose certificate Chromium rejects.

    Returns
    -------
    _Walked
        Every load, the pages found, ``robots.txt`` and why the walk stopped.

    Raises
    ------
    CaptureError
        If a browser context cannot be opened.
    """
    visits = [first]
    site = origin(entry.final_url)
    if site is None:
        return _Walked(visits, None, None, None)
    robots = _fetch_robots(browser, site, timeout=timeout, ignore_https_errors=ignore_https_errors)
    frontier = Frontier(site, robots, depth)
    frontier.mark_visited(first.url, first.final_url)
    if entry.status == TOO_MANY_REQUESTS:
        return _Walked(visits, frontier, robots, StopReason.TOO_MANY_REQUESTS)
    _follow(frontier, entry, 0)
    while frontier.pending:
        if len(visits) >= max_pages:
            frontier.give_up(NotVisited.MAX_PAGES)
            return _Walked(visits, frontier, robots, StopReason.MAX_PAGES)
        url, level = frontier.pop()
        sleep(pause)
        visit, loaded = _visit(
            browser,
            url,
            level,
            _Recording(directory / f"page-{len(visits)}.har"),
            timeout=timeout,
            settle=settle,
            ignore_https_errors=ignore_https_errors,
        )
        visits.append(visit)
        frontier.mark_visited(visit.final_url)
        if visit.status == TOO_MANY_REQUESTS:
            frontier.give_up(NotVisited.STOPPED)
            return _Walked(visits, frontier, robots, StopReason.TOO_MANY_REQUESTS)
        if loaded is not None:
            _follow(frontier, loaded, level)
    stopped = StopReason.DEPTH if frontier.not_visited[NotVisited.DEPTH] else None
    return _Walked(visits, frontier, robots, stopped)


def _follow(frontier: Frontier, loaded: _Loaded, depth: int) -> None:
    """Give the frontier the links of a page, if they can lead to more of the site.

    Parameters
    ----------
    frontier : Frontier
        Pages still to visit.
    loaded : _Loaded
        The page.
    depth : int
        Its depth. The entry page's links are read even where ``robots.txt`` disallows it, since
        it was asked for by name; their targets are checked one by one.
    """
    if (
        loaded.links is not None
        and loaded.status is not None
        and loaded.status < FIRST_ERROR_STATUS
        and origin(loaded.final_url) == frontier.site
        and (depth == 0 or frontier.robots.allows(loaded.final_url))
    ):
        frontier.add(loaded.links, depth)


def _count_links(loaded: _Loaded) -> int | None:
    """Count the links read on a page.

    Parameters
    ----------
    loaded : _Loaded
        The page.

    Returns
    -------
    int or None
        How many, or ``None`` if they could not be read.
    """
    return None if loaded.links is None else len(loaded.links)


def _visit(
    browser: Browser,
    url: str,
    depth: int,
    recording: _Recording,
    *,
    timeout: float,
    settle: float,
    ignore_https_errors: bool,
) -> tuple[_Visit, _Loaded | None]:
    """Load one page of a walk in a new context, and record a failure instead of raising it.

    Parameters
    ----------
    browser : playwright.sync_api.Browser
        The browser.
    url : str
        The page.
    depth : int
        Its depth.
    recording : _Recording
        Where its HAR goes.
    timeout : float
        Seconds to wait for its ``load`` event.
    settle : float
        Seconds to keep recording after it.
    ignore_https_errors : bool
        Load it even if Chromium rejects its certificate.

    Returns
    -------
    tuple of _Visit and _Loaded or None
        The load, and what it gave, or ``None`` if it failed. The requests of a failed load
        stay in the HAR.

    Raises
    ------
    CaptureError
        If the browser context cannot be opened.
    """
    context = _open(browser, url, recording, ignore_https_errors=ignore_https_errors)
    try:
        loaded = _record(context, recording, url, timeout=timeout, settle=settle, links=True)
    except CaptureError as error:
        code = error_code(str(error))
        logger.warning("%s did not load: %s", display_url(url)[0], code)
        return _Visit(url, url, depth, None, code, None, recording), None
    visit = _Visit(
        url, loaded.final_url, depth, loaded.status, None, _count_links(loaded), recording
    )
    return visit, loaded


def error_code(message: str) -> str:
    """Return a short code for why a page did not load, without the URL.

    Parameters
    ----------
    message : str
        Playwright's error message, which names the URL with its query string.

    Returns
    -------
    str
        Chromium's network error, such as ``ERR_CONNECTION_REFUSED``, or ``timeout``,
        ``download`` or ``browser_error``.
    """
    found = NET_ERROR.search(message)
    if found:
        return found.group(1)
    if "Timeout" in message:
        return "timeout"
    if "Download is starting" in message:
        return "download"
    return "browser_error"


def _fetch_robots(
    browser: Browser, site: str, *, timeout: float, ignore_https_errors: bool
) -> Robots:
    """Ask for the ``robots.txt`` of an origin, outside the recording.

    The outcome follows RFC 9309: a 4xx answer allows everything, and a 5xx answer, a network
    error or too many redirects allow nothing.

    Parameters
    ----------
    browser : playwright.sync_api.Browser
        The browser, whose request client fetches the file without rendering it.
    site : str
        The origin.
    timeout : float
        Seconds to wait for the answer.
    ignore_https_errors : bool
        Accept a certificate that Chromium rejects.

    Returns
    -------
    Robots
        The rules that apply to Hartography.

    Raises
    ------
    CaptureError
        If the browser context cannot be opened.
    """
    url = f"{site}/robots.txt"
    try:
        context = browser.new_context(ignore_https_errors=ignore_https_errors)
    except Error as error:
        raise CaptureError(f"could not open a browser for {url}: {error.message}") from error
    try:
        response = context.request.get(
            url, timeout=timeout * 1000, max_redirects=ROBOTS_REDIRECTS, fail_on_status_code=False
        )
        status = response.status
        body = response.body() if 200 <= status < 300 else b""
    except Error as error:
        logger.warning("could not read %s: %s", url, error_code(error.message))
        return Robots(url, RobotsOutcome.UNREACHABLE, None, error_code(error.message))
    finally:
        _discard(context, url)
    if 200 <= status < 300:
        rules = parse_robots(body.decode("utf-8", errors="replace"))
        return Robots(url, RobotsOutcome.PARSED, status, None, rules)
    if 400 <= status < 500:
        return Robots(url, RobotsOutcome.UNAVAILABLE, status, None)
    return Robots(url, RobotsOutcome.UNREACHABLE, status, None)


def _save_sanitized(recordings: Sequence[_Recording], har_path: Path) -> list[tuple[int, int, int]]:
    """Join and sanitize the HARs in ``recordings`` and move the result onto ``har_path``.

    Parameters
    ----------
    recordings : Sequence of _Recording
        The HARs as Chromium recorded them, with cookies and credentials, one per page load. The
        first one must exist; a later one is missing if its context could not be closed.
    har_path : pathlib.Path
        Where the sanitized HAR goes. An earlier file there is replaced.

    Returns
    -------
    list of tuple of int
        For each recording, the requests with a response, those without one, and the bytes, as
        :func:`hartography.walk.visit_traffic` counts them.

    Raises
    ------
    CaptureError
        If a recording is not a HAR or the sanitized HAR cannot be written. ``har_path`` is
        left as it was and no ``.partial`` file stays behind.
    """
    partial = har_path.with_name(f"{har_path.name}.partial")
    try:
        documents = [
            recording.load() if index == 0 or recording.path.exists() else None
            for index, recording in enumerate(recordings)
        ]
        traffic = [
            visit_traffic(document["log"]["entries"]) if document else (0, 0, 0)
            for document in documents
        ]
        document = _join([document for document in documents if document is not None])
        sanitize(document)
        try:
            partial.write_text(json.dumps(document, indent=2), encoding="utf-8")
            partial.replace(har_path)
        finally:
            partial.unlink(missing_ok=True)
    except (OSError, ValueError) as error:
        raise CaptureError(f"could not write the HAR to {har_path}: {error}") from error
    return traffic


def _join(documents: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Put the pages and entries of several HAR documents into the first one.

    Parameters
    ----------
    documents : Sequence of dict
        HAR documents, at least one. A single one is returned as it is.

    Returns
    -------
    dict
        The first document, with every ``log.pages`` and ``log.entries`` in order.

    Raises
    ------
    ValueError
        If a document's ``log.pages`` is not a list.
    """
    first = documents[0]
    if len(documents) == 1:
        return first
    pages = []
    for document in documents:
        listed = document["log"].get("pages", [])
        if not isinstance(listed, list):
            raise ValueError("log.pages is not a list")
        pages.extend(listed)
    first["log"]["pages"] = pages
    first["log"]["entries"] = [
        entry for document in documents for entry in document["log"]["entries"]
    ]
    return first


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
    context: BrowserContext,
    recording: _Recording,
    url: str,
    *,
    timeout: float,
    settle: float,
    links: bool = False,
) -> _Loaded:
    """Load ``url`` in ``context``, keep recording for ``settle`` seconds, then close it.

    Closing the context writes the HAR.

    Parameters
    ----------
    context : playwright.sync_api.BrowserContext
        A context created with ``record_har_path``.
    recording : _Recording
        The recording of ``context``.
    url : str
        Absolute HTTP(S) URL to load.
    timeout : float
        Seconds to wait for the page's ``load`` event.
    settle : float
        Seconds to keep recording after ``load``.
    links : bool, default False
        Read the links of the rendered page.

    Returns
    -------
    _Loaded
        URL of the page after redirects, its HTTP status if Chromium reported one, and its links.

    Raises
    ------
    CaptureError
        If the page does not load or the HAR cannot be written.
    """
    try:
        loaded = _load(context, url, timeout=timeout, settle=settle, links=links)
    except CaptureError:
        recording.read_peers()
        _discard(context, url)
        raise
    recording.read_peers()
    try:
        context.close()
    except Error as error:
        raise CaptureError(f"could not write the HAR for {url}: {error.message}") from error
    return loaded


def _load(
    context: BrowserContext, url: str, *, timeout: float, settle: float, links: bool
) -> _Loaded:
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
    links : bool
        Read the links of the rendered page.

    Returns
    -------
    _Loaded
        URL of the page after redirects, its HTTP status if Chromium reported one, and its links.
        Chromium does not load an HTTP error without a body or a 401 that asks for a password.
        The URL and the status are then those of the server's answer, and there are no links.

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
            if error_code(error.message) in ERRORS_AFTER_AN_ANSWER and status.answer is not None:
                answered_url, answered_status = status.answer
                return _Loaded(strip_userinfo(answered_url), answered_status, None)
            raise CaptureError(f"could not load {url}: {error.message}") from error
        page.wait_for_timeout(settle * 1000)
        return _Loaded(
            strip_userinfo(page.url), status.current, _read_links(page) if links else None
        )
    except Error as error:
        raise CaptureError(f"capture of {url} failed: {error.message}") from error


def _read_links(page: Page) -> tuple[Link, ...] | None:
    """Return the links of the main frame of a rendered page.

    Only ``<a href>`` and ``<area href>`` count: they are what a visitor follows to another
    page. Forms, scripts, frames and resources do not. Each ``href`` is resolved against the
    element's base URL, which also works for an ``<a>`` inside an SVG image; one that does not
    parse is kept as written.

    Parameters
    ----------
    page : playwright.sync_api.Page
        The page.

    Returns
    -------
    tuple of Link or None
        The links in document order, or ``None`` if the page did not let them be read, for
        example because it moved to another document meanwhile or replaced the browser's
        functions.
    """
    try:
        found = page.eval_on_selector_all(LINKS, READ_LINKS)
    except Error as error:
        logger.warning(
            "could not read the links of %s: %s", display_url(page.url)[0], error.message
        )
        return None
    if not isinstance(found, list) or not all(
        isinstance(item, list)
        and len(item) == 3
        and isinstance(item[0], str)
        and isinstance(item[1], str)
        and isinstance(item[2], bool)
        for item in found
    ):
        logger.warning("the links of %s are not what the browser returns", display_url(page.url)[0])
        return None
    return tuple(Link(href, url, download) for href, url, download in found)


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

"""Choose which internal pages of a site to visit, and record the walk."""

import re
from collections import Counter, deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from hartography.har import HTTP_SCHEMES, answered, entry_bytes, is_failed, request_host

SCHEMES = HTTP_SCHEMES
DEFAULT_PORTS = {"http": 80, "https": 443}
CDN_CGI = "/cdn-cgi/"
ROBOTS_AGENT = "hartography"
ROBOTS_LIMIT = 500 * 1024
LINE_BREAK = re.compile(r"\r\n|\r|\n")
TOO_MANY_REQUESTS = 429
FIRST_ERROR_STATUS = 400


class LinkSkip(StrEnum):
    """Why a link was not a candidate page."""

    FRAGMENT = "fragment"
    NOT_HTTP = "not_http"
    MALFORMED = "malformed"
    DOWNLOAD = "download"
    OTHER_ORIGIN = "other_origin"
    CDN_CGI = "cdn_cgi"
    ROBOTS_TXT = "robots_txt"


class NotVisited(StrEnum):
    """Why a page of the site that a link pointed to was not visited."""

    DEPTH = "depth"
    MAX_PAGES = "max_pages"
    STOPPED = "stopped"


class StopReason(StrEnum):
    """Why the walk ended before it ran out of pages."""

    DEPTH = "depth"
    MAX_PAGES = "max_pages"
    TOO_MANY_REQUESTS = "too_many_requests"


class RobotsOutcome(StrEnum):
    """How the site's ``robots.txt`` was obtained, after RFC 9309, section 2.3.1."""

    PARSED = "parsed"
    UNAVAILABLE = "unavailable"
    UNREACHABLE = "unreachable"


@dataclass(frozen=True)
class Link:
    """A link read from a rendered page.

    Attributes
    ----------
    href : str
        The ``href`` attribute as written in the page.
    url : str
        The URL the browser resolved it to.
    download : bool
        Whether the link has a ``download`` attribute.
    """

    href: str
    url: str
    download: bool


@dataclass(frozen=True)
class Rule:
    """One ``Allow`` or ``Disallow`` line of a ``robots.txt`` group.

    Attributes
    ----------
    allow : bool
        Whether the line allows the paths it matches.
    pattern : str
        The path pattern, with ``*`` for any characters and a final ``$`` for the end.
    """

    allow: bool
    pattern: str

    def matches(self, path: str) -> bool:
        """Tell whether the rule applies to ``path``.

        Parameters
        ----------
        path : str
            Path and query of a URL, as the browser encoded them.

        Returns
        -------
        bool
            True when the pattern matches the start of ``path``, or all of it with ``$``.
        """
        anchored = self.pattern.endswith("$")
        body = self.pattern[:-1] if anchored else self.pattern
        expression = ".*".join(re.escape(piece) for piece in body.split("*"))
        return re.match(expression + (r"\Z" if anchored else ""), path, re.DOTALL) is not None


@dataclass(frozen=True)
class Robots:
    """What the site's ``robots.txt`` lets Hartography visit.

    Attributes
    ----------
    url : str
        Where it was asked for.
    outcome : RobotsOutcome
        Whether it was parsed, missing (everything allowed) or unreachable (nothing allowed).
    status : int or None
        HTTP status of the answer, or ``None`` if none arrived.
    error : str or None
        Short code of the network error, or ``None``.
    rules : tuple of Rule
        The rules of the groups that apply to Hartography.
    """

    url: str
    outcome: RobotsOutcome
    status: int | None
    error: str | None
    rules: tuple[Rule, ...] = ()

    def allows(self, url: str) -> bool:
        """Tell whether a URL of the site may be visited.

        Parameters
        ----------
        url : str
            An HTTP(S) URL of the site.

        Returns
        -------
        bool
            False when ``robots.txt`` was unreachable, or when the longest rule that matches the
            URL's path and query disallows it. A tie between an ``Allow`` and a ``Disallow`` of the
            same length allows it, and ``/robots.txt`` itself is always allowed.
        """
        if self.outcome is RobotsOutcome.UNREACHABLE:
            return False
        parts = urlsplit(url)
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        if path == "/robots.txt":
            return True
        matching = [rule for rule in self.rules if rule.matches(path)]
        if not matching:
            return True
        longest = max(len(rule.pattern) for rule in matching)
        return any(rule.allow for rule in matching if len(rule.pattern) == longest)

    def to_record(self) -> dict[str, Any]:
        """Return how ``robots.txt`` was obtained, as a JSON-ready dict.

        Returns
        -------
        dict
            ``url``, ``outcome``, ``status``, ``error`` and the number of ``rules`` that apply.
        """
        return {
            "url": self.url,
            "outcome": self.outcome.value,
            "status": self.status,
            "error": self.error,
            "rules": len(self.rules),
        }


def parse_robots(text: str, agent: str = ROBOTS_AGENT) -> tuple[Rule, ...]:
    """Return the rules of a ``robots.txt`` that apply to ``agent``, after RFC 9309.

    Parameters
    ----------
    text : str
        The file. Only its first 500 KiB are read, without a leading byte order mark. Lines end
        in CR, LF or CRLF.
    agent : str, default "hartography"
        Product token to look for in ``User-agent`` lines, in any case.

    Returns
    -------
    tuple of Rule
        The ``Allow`` and ``Disallow`` lines of every group for ``agent``, or of every group for
        ``*`` if no group names it. Empty values and other lines are left out.
    """
    groups: list[tuple[set[str], list[Rule]]] = []
    in_agents = False
    start = text.encode()[:ROBOTS_LIMIT].decode(errors="ignore").removeprefix("\ufeff")
    for line in LINE_BREAK.split(start):
        key, _, value = line.split("#", 1)[0].partition(":")
        key, value = key.strip().lower(), value.strip()
        if key == "user-agent":
            if not in_agents:
                groups.append((set(), []))
            groups[-1][0].add(value.lower())
            in_agents = True
        elif key in {"allow", "disallow", "crawl-delay"}:
            in_agents = False
            if key != "crawl-delay" and groups and value:
                groups[-1][1].append(Rule(allow=key == "allow", pattern=value))
    for token in (agent.lower(), "*"):
        chosen = [rule for agents, rules in groups if token in agents for rule in rules]
        if chosen or any(token in agents for agents, _ in groups):
            return tuple(chosen)
    return ()


def normalize_link(url: str) -> str | None:
    """Return the form of a URL that identifies a page, or ``None`` if it has none.

    Parameters
    ----------
    url : str
        An absolute URL.

    Returns
    -------
    str or None
        The URL with its scheme and host in lower case, without a default port, a user name or a
        fragment, and with ``/`` for an empty path. The query string stays, since it can name
        another page. ``None`` if the URL is not HTTP(S), has no host or has an invalid port.
    """
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    if scheme not in SCHEMES or not parts.hostname:
        return None
    try:
        port = parts.port
    except ValueError:
        return None
    host = parts.hostname
    if ":" in host:
        host = f"[{host}]"
    netloc = host if port in (None, DEFAULT_PORTS[scheme]) else f"{host}:{port}"
    return urlunsplit((scheme, netloc, parts.path or "/", parts.query, ""))


def origin(url: str) -> str | None:
    """Return the origin of an HTTP(S) URL.

    Parameters
    ----------
    url : str
        Any URL.

    Returns
    -------
    str or None
        Scheme, host and port, such as ``https://example.com`` or ``http://127.0.0.1:8080``, or
        ``None`` for a URL that :func:`normalize_link` rejects.
    """
    normalized = normalize_link(url)
    if normalized is None:
        return None
    parts = urlsplit(normalized)
    return f"{parts.scheme}://{parts.netloc}"


def display_url(url: str) -> tuple[str, bool]:
    """Return a URL without the parts that can hold a secret.

    Parameters
    ----------
    url : str
        Any URL.

    Returns
    -------
    tuple of str and bool
        The scheme, the host, the port and the path of an HTTP(S) URL, or only the scheme of any
        other one, and whether a query string, a fragment or more was left out.
    """
    parts = urlsplit(url)
    if parts.scheme not in SCHEMES:
        return f"{parts.scheme}:", True
    address = parts.netloc.rpartition("@")[2]
    return f"{parts.scheme}://{address}{parts.path}", bool(parts.query or parts.fragment)


@dataclass(frozen=True)
class PageVisit:
    """One page load of a walk.

    Attributes
    ----------
    url : str
        URL that was loaded.
    final_url : str
        URL of the page it ended on, or ``url`` if it failed.
    depth : int
        Links followed from the entry page, which has depth 0.
    status : int or None
        HTTP status of the page's document, or ``None`` if Chromium reported none.
    error : str or None
        Short code of why the page did not load, such as ``ERR_CONNECTION_REFUSED`` or
        ``timeout``, or ``None`` if it loaded.
    links : int or None
        Links read on the rendered page, or ``None`` if it did not load or did not let them be
        read.
    requests : int
        HTTP(S) requests of the page that got a response.
    failed_requests : int
        HTTP(S) requests of the page that got none.
    transfer_bytes : int
        Bytes the page received.
    """

    url: str
    final_url: str
    depth: int
    status: int | None
    error: str | None
    links: int | None
    requests: int
    failed_requests: int
    transfer_bytes: int

    def to_record(self) -> dict[str, Any]:
        """Return the visit as a JSON-ready dict.

        Returns
        -------
        dict
            The visit's fields. ``url`` and ``final_url`` have no query string or fragment;
            ``query_removed`` says whether one of them had either.
        """
        url, url_cut = display_url(self.url)
        final_url, final_cut = display_url(self.final_url)
        return {
            "url": url,
            "final_url": final_url,
            "query_removed": url_cut or final_cut,
            "depth": self.depth,
            "status": self.status,
            "error": self.error,
            "links": self.links,
            "requests": self.requests,
            "failed_requests": self.failed_requests,
            "transfer_bytes": self.transfer_bytes,
        }


def visit_traffic(entries: Iterable[Mapping[str, Any]]) -> tuple[int, int, int]:
    """Count the requests and bytes of one page load.

    Parameters
    ----------
    entries : Iterable of Mapping
        The HAR entries of the page.

    Returns
    -------
    tuple of int
        Requests that got a response, requests that got none, and bytes received, as
        :func:`hartography.har.summarize` counts them.
    """
    http = [entry for entry in entries if request_host(entry) is not None]
    good = answered(http)
    return len(good), sum(is_failed(entry) for entry in http), sum(map(entry_bytes, good))


@dataclass(frozen=True)
class Walk:
    """The pages that a capture visited, and the ones it did not.

    Attributes
    ----------
    max_depth : int
        Deepest level that could be visited.
    max_pages : int
        Most page loads allowed, the entry page included.
    pause : float
        Seconds between page loads.
    origin : str or None
        Origin whose pages were followed, or ``None`` if the entry page ended on no HTTP(S) URL.
    robots : Robots or None
        The site's ``robots.txt``, or ``None`` if it was not asked for.
    pages : tuple of PageVisit
        Every page load, in order, starting with the entry page.
    stopped_by : StopReason or None
        Why pages of the site were left, or ``None`` if every one found was visited.
    not_visited : Counter of NotVisited
        Distinct pages of the site that links pointed to and that were not loaded, per reason.
    skipped : Counter of LinkSkip
        Distinct link targets that were not candidates, per reason.
    """

    max_depth: int
    max_pages: int
    pause: float
    origin: str | None
    robots: Robots | None
    pages: tuple[PageVisit, ...]
    stopped_by: StopReason | None
    not_visited: Counter[NotVisited]
    skipped: Counter[LinkSkip]

    def to_record(self) -> dict[str, Any]:
        """Return the walk as a JSON-ready dict.

        Returns
        -------
        dict
            The limits, the origin, ``robots_txt``, one record per page, ``stopped_by``, and
            ``not_visited`` and ``links_skipped`` with a count for every reason, zeros included.
        """
        return {
            "max_depth": self.max_depth,
            "max_pages": self.max_pages,
            "pause": self.pause,
            "origin": self.origin,
            "robots_txt": self.robots.to_record() if self.robots else None,
            "pages": [page.to_record() for page in self.pages],
            "stopped_by": self.stopped_by.value if self.stopped_by else None,
            "not_visited": {reason.value: self.not_visited[reason] for reason in NotVisited},
            "links_skipped": {reason.value: self.skipped[reason] for reason in LinkSkip},
        }


class Frontier:
    """Pages of one origin still to visit, breadth first, each once.

    Parameters
    ----------
    site : str
        Origin whose pages are followed, as :func:`origin` gives it.
    robots : Robots
        What ``robots.txt`` allows.
    max_depth : int
        Deepest level to visit.
    """

    def __init__(self, site: str, robots: Robots, max_depth: int) -> None:
        self.site = site
        self.robots = robots
        self.max_depth = max_depth
        self.skipped: Counter[LinkSkip] = Counter()
        self.not_visited: Counter[NotVisited] = Counter()
        self._seen: set[str] = set()
        self._queue: deque[tuple[str, int]] = deque()

    def mark_visited(self, *urls: str) -> None:
        """Remember URLs that were loaded or ended on, so no link leads to them again.

        Parameters
        ----------
        *urls : str
            Absolute URLs.
        """
        for url in urls:
            normalized = normalize_link(url)
            if normalized is not None:
                self._seen.add(normalized)

    def add(self, links: Sequence[Link], depth: int) -> None:
        """Take the links of a page at ``depth`` and queue the new pages of the site.

        Parameters
        ----------
        links : Sequence of Link
            The page's links, in document order.
        depth : int
            Depth of the page they were read on. Their targets have ``depth + 1``.
        """
        for link in links:
            skip = self._skip(link)
            if skip is not None:
                reason, key = skip
                if key not in self._seen:
                    self._seen.add(key)
                    self.skipped[reason] += 1
                continue
            normalized = normalize_link(link.url)
            if normalized is None or normalized in self._seen:
                continue
            self._seen.add(normalized)
            if not self.robots.allows(normalized):
                self.skipped[LinkSkip.ROBOTS_TXT] += 1
            elif depth + 1 > self.max_depth:
                self.not_visited[NotVisited.DEPTH] += 1
            else:
                self._queue.append((normalized, depth + 1))

    @property
    def pending(self) -> int:
        """Return how many pages are queued.

        Returns
        -------
        int
            The pages found and not visited yet.
        """
        return len(self._queue)

    def pop(self) -> tuple[str, int]:
        """Return the next page to visit and its depth.

        Returns
        -------
        tuple of str and int
            The shallowest page found first.

        Raises
        ------
        IndexError
            If no page is queued.
        """
        return self._queue.popleft()

    def give_up(self, reason: NotVisited) -> int:
        """Count every queued page as not visited, and empty the queue.

        Parameters
        ----------
        reason : NotVisited
            Why they are left.

        Returns
        -------
        int
            How many pages were left.
        """
        left = len(self._queue)
        self.not_visited[reason] += left
        self._queue.clear()
        return left

    def _skip(self, link: Link) -> tuple[LinkSkip, str] | None:
        """Tell why a link cannot lead to a page of the site, if it cannot.

        Parameters
        ----------
        link : Link
            The link.

        Returns
        -------
        tuple of LinkSkip and str or None
            The reason and what identifies the target, so that each one is counted once, or
            ``None`` for a candidate. A path under ``/cdn-cgi/`` belongs to Cloudflare, which
            serves it on every site it proxies, not to the site.
        """
        if link.href.strip().startswith("#"):
            return LinkSkip.FRAGMENT, f"#{link.url}"
        if urlsplit(link.url).scheme.lower() not in SCHEMES:
            return LinkSkip.NOT_HTTP, link.url
        normalized = normalize_link(link.url)
        if normalized is None:
            return LinkSkip.MALFORMED, link.url
        if link.download:
            return LinkSkip.DOWNLOAD, f"download {normalized}"
        if origin(normalized) != self.site:
            return LinkSkip.OTHER_ORIGIN, normalized
        if urlsplit(normalized).path.startswith(CDN_CGI):
            return LinkSkip.CDN_CGI, normalized
        return None

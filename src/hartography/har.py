"""Read a HAR file and summarize it per host."""

import ipaddress
import json
import re
from collections.abc import Hashable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

HTTP_SCHEMES = frozenset({"http", "https"})

SENSITIVE_HEADERS = frozenset({"authorization", "cookie", "proxy-authorization", "set-cookie"})

URL_HEADERS = frozenset({"content-location", "location", "referer"})

URL_USERINFO = re.compile(
    r"\A((?:https?|wss?|ftp):[/\\]*|(?:[a-z][a-z0-9+.-]*:)?[/\\]{2,})[^/\\?#]+@", re.IGNORECASE
)

IGNORED_BEFORE_A_URL = "".join(map(chr, range(0x21)))

IGNORED_IN_A_URL = str.maketrans("", "", "\t\n\r")

USERINFO_IN_TEXT = re.compile(
    r"((?:https?|wss?|ftp):[/\\]+|(?:\A|(?<=[\s\"'<>=:,;(\[{|]))[/\\]{2,})[^/\\?#\s\"<>]+@",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class TlsDetails:
    """TLS details that Chromium reported for a host's first HTTPS response.

    Attributes
    ----------
    protocol : str
        Protocol Chromium reported: a TLS version such as ``"TLS 1.3"``, or ``"QUIC"`` for
        HTTP/3.
    subject : str or None
        Subject name of the server certificate, or ``None`` if the HAR does not have it.
    issuer : str or None
        Issuer name of the server certificate, or ``None`` if the HAR does not have it.
    valid_from : datetime or None
        Start of the certificate's validity, in UTC, or ``None`` if the HAR does not have it.
    valid_to : datetime or None
        End of the certificate's validity, in UTC, or ``None`` if the HAR does not have it.
    """

    protocol: str
    subject: str | None
    issuer: str | None
    valid_from: datetime | None
    valid_to: datetime | None


@dataclass(frozen=True)
class HostSummary:
    """What one host served while the page loaded.

    Attributes
    ----------
    host : str
        Lower-case host name from the request URLs.
    requests : int
        Number of HTTP(S) requests to the host that got a response.
    failed_requests : int
        Number of HTTP(S) requests to the host that got no response: blocked, refused,
        unresolved, or still in flight when the capture ended.
    transfer_bytes : int
        Bytes received from the host: the transfer size when Chromium reported one, otherwise
        the body size, otherwise zero.
    server_ips : tuple of str
        Distinct server IP addresses that answered, sorted.
    tls : TlsDetails or None
        TLS details of the first HTTPS response that carried them, or ``None``.
    """

    host: str
    requests: int
    failed_requests: int
    transfer_bytes: int
    server_ips: tuple[str, ...]
    tls: TlsDetails | None


@dataclass(frozen=True)
class Traffic:
    """Part of the requests and bytes of a page.

    Attributes
    ----------
    requests : int
        Requests that got a response.
    transfer_bytes : int
        Bytes received, as :func:`entry_bytes` counts them.
    request_share : float or None
        Fraction of all the requests, or ``None`` when there are none.
    byte_share : float or None
        Fraction of all the bytes, or ``None`` when no bytes were received.
    """

    requests: int
    transfer_bytes: int
    request_share: float | None
    byte_share: float | None


def load_har(path: Path) -> dict[str, Any]:
    """Read a HAR file.

    Parameters
    ----------
    path : pathlib.Path
        Path of the HAR file.

    Returns
    -------
    dict
        The parsed HAR document.

    Raises
    ------
    ValueError
        If the file is not a HAR document with a ``log.entries`` list.
    """
    document = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(document, dict) or not isinstance(
        document.get("log", {}).get("entries"), list
    ):
        raise ValueError(f"{path} is not a HAR file: no log.entries list")
    return document


def strip_userinfo(url: str) -> str:
    """Return a URL without its user name and password.

    Parameters
    ----------
    url : str
        A URL, absolute or relative, as a browser or a server wrote it. Browsers read a backslash
        as a slash, need no slashes after ``http:``, and ignore tabs, line breaks, and the spaces
        and control characters before a URL.

    Returns
    -------
    str
        The URL without what is before the ``@`` of its host and without the characters that
        browsers ignore. The rest stays as it was, also a URL inside its query string. A URL
        without a user name or a password is returned unchanged.
    """
    read = url.lstrip(IGNORED_BEFORE_A_URL).translate(IGNORED_IN_A_URL)
    stripped, found = URL_USERINFO.subn(r"\1", read)
    return stripped if found else url


def _strip_userinfo_in_text(text: str) -> str:
    """Return a text without the user name and password of any URL in it.

    Parameters
    ----------
    text : str
        A page title or a header value.

    Returns
    -------
    str
        The text without what is between ``//`` and the ``@`` of a host. A ``//`` inside a path
        does not start a host.
    """
    return USERINFO_IN_TEXT.sub(r"\1", text)


def _sanitize_header(header: Mapping[str, Any]) -> dict[str, Any]:
    """Return a header without the user name and password of the URLs in its value.

    Parameters
    ----------
    header : Mapping
        One element of a message's ``headers``.

    Returns
    -------
    dict
        The header. The value of one named in ``URL_HEADERS`` is a URL, and any other is text.
    """
    strip = strip_userinfo if header["name"].lower() in URL_HEADERS else _strip_userinfo_in_text
    return {**header, "value": strip(header["value"])}


def sanitize(document: dict[str, Any]) -> None:
    """Remove cookies, credentials and request bodies from a HAR document, in place.

    In every entry, the headers named in ``SENSITIVE_HEADERS`` are dropped whatever their case,
    the ``cookies`` lists are emptied, and the request's ``postData`` is dropped: Playwright
    records the fields of a submitted form there even when it is told to omit bodies. The user
    name and the password of a URL are removed from ``request.url``, ``response.redirectURL``,
    the other headers and the titles in ``log.pages``. Everything else is kept, including query
    strings, sizes, server addresses and TLS details.

    Parameters
    ----------
    document : dict
        A HAR document, as returned by :func:`load_har`.

    Raises
    ------
    ValueError
        If a page, an entry or a header does not have the shape the HAR format gives it. The
        document may then be partly sanitized and must not be saved.
    """
    try:
        for page in document["log"].get("pages", []):
            page["title"] = _strip_userinfo_in_text(page["title"])
        for entry in document["log"]["entries"]:
            entry["request"]["url"] = strip_userinfo(entry["request"]["url"])
            if "redirectURL" in entry["response"]:
                entry["response"]["redirectURL"] = strip_userinfo(entry["response"]["redirectURL"])
            for message in (entry["request"], entry["response"]):
                message["cookies"] = []
                message["headers"] = [
                    _sanitize_header(header)
                    for header in message.get("headers", [])
                    if header["name"].lower() not in SENSITIVE_HEADERS
                ]
            entry["request"].pop("postData", None)
    except (AttributeError, KeyError, TypeError) as error:
        raise ValueError(f"malformed HAR entry: {error!r}") from error


def entry_bytes(entry: Mapping[str, Any]) -> int:
    """Return the bytes received for one HAR entry.

    Parameters
    ----------
    entry : Mapping
        One element of ``log.entries``.

    Returns
    -------
    int
        ``response._transferSize`` when positive, else ``response.bodySize`` when positive,
        else zero.
    """
    response = entry.get("response", {})
    for key in ("_transferSize", "bodySize"):
        size = response.get(key)
        if isinstance(size, int) and size > 0:
            return size
    return 0


def server_ip(entry: Mapping[str, Any]) -> str | None:
    """Return the server IP address of one HAR entry in canonical form.

    Parameters
    ----------
    entry : Mapping
        One element of ``log.entries``.

    Returns
    -------
    str or None
        The address from ``serverIPAddress`` without brackets, or ``None`` when it is missing
        or not an IP address.
    """
    raw = entry.get("serverIPAddress")
    if not isinstance(raw, str) or not raw:
        return None
    try:
        return str(ipaddress.ip_address(raw.strip("[]")))
    except ValueError:
        return None


def tls_details(entry: Mapping[str, Any]) -> TlsDetails | None:
    """Return the TLS details Playwright recorded for one HAR entry.

    Parameters
    ----------
    entry : Mapping
        One element of ``log.entries``.

    Returns
    -------
    TlsDetails or None
        Parsed ``_securityDetails``, or ``None`` when the entry has none.
    """
    details = entry.get("_securityDetails")
    if not isinstance(details, Mapping) or not details.get("protocol"):
        return None
    return TlsDetails(
        protocol=str(details["protocol"]),
        subject=_text(details.get("subjectName")),
        issuer=_text(details.get("issuer")),
        valid_from=_timestamp(details.get("validFrom")),
        valid_to=_timestamp(details.get("validTo")),
    )


def _text(value: object) -> str | None:
    """Return a non-empty string as is, anything else as ``None``.

    Parameters
    ----------
    value : object
        A field of ``_securityDetails``.

    Returns
    -------
    str or None
        The string, or ``None`` when the field is missing, empty or not a string.
    """
    return value if isinstance(value, str) and value else None


def _timestamp(value: object) -> datetime | None:
    """Return a Unix timestamp in seconds as a UTC datetime.

    Parameters
    ----------
    value : object
        A field of ``_securityDetails``.

    Returns
    -------
    datetime or None
        The time, or ``None`` when the field is missing or not a positive number.
    """
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        return None
    return datetime.fromtimestamp(value, tz=UTC)


def request_host(entry: Mapping[str, Any]) -> str | None:
    """Return the host one HAR entry was sent to.

    Parameters
    ----------
    entry : Mapping
        One element of ``log.entries``.

    Returns
    -------
    str or None
        Lower-case host name, or ``None`` when the URL is not HTTP(S), such as ``data:``.
    """
    parts = urlsplit(entry.get("request", {}).get("url", ""))
    return parts.hostname or None if parts.scheme in HTTP_SCHEMES else None


def is_failed(entry: Mapping[str, Any]) -> bool:
    """Tell whether a HAR entry got no response.

    Playwright starts every entry with status ``-1`` and sets the real status when the response
    headers arrive, so a status of zero or less means no response arrived. A request that got
    its response and was aborted later keeps its status and only gains ``_failureText``; it is
    not counted as failed, since its server address and TLS details are known.

    Parameters
    ----------
    entry : Mapping
        One element of ``log.entries``.

    Returns
    -------
    bool
        True when no response arrived.
    """
    status = entry.get("response", {}).get("status")
    return isinstance(status, bool) or not isinstance(status, int) or status <= 0


def answered(entries: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """Return the HTTP(S) entries that got a response.

    Parameters
    ----------
    entries : Iterable of Mapping
        The ``log.entries`` of a HAR document.

    Returns
    -------
    list of Mapping
        The entries that count in every share of requests and bytes.
    """
    return [entry for entry in entries if request_host(entry) is not None and not is_failed(entry)]


def share_traffic[Key: Hashable](
    keyed: Iterable[tuple[Key, Mapping[str, Any]]],
) -> dict[Key, Traffic]:
    """Add up the requests and bytes of each group of HAR entries.

    Parameters
    ----------
    keyed : Iterable of tuple
        The group of each entry, and the entry.

    Returns
    -------
    dict
        Traffic per group, the most bytes first, then the most requests, then as they appeared.
    """
    requests: dict[Key, int] = {}
    sizes: dict[Key, int] = {}
    for key, entry in keyed:
        requests[key] = requests.get(key, 0) + 1
        sizes[key] = sizes.get(key, 0) + entry_bytes(entry)
    total_requests = sum(requests.values())
    total_bytes = sum(sizes.values())
    return {
        key: Traffic(
            requests=requests[key],
            transfer_bytes=sizes[key],
            request_share=requests[key] / total_requests,
            byte_share=sizes[key] / total_bytes if total_bytes else None,
        )
        for key in sorted(requests, key=lambda key: (-sizes[key], -requests[key]))
    }


def _address_order(address: str) -> tuple[int, int]:
    """Sort key that puts IPv4 before IPv6 and orders addresses numerically.

    Parameters
    ----------
    address : str
        An IP address in canonical form.

    Returns
    -------
    tuple of int
        The IP version and the address as an integer.
    """
    parsed = ipaddress.ip_address(address)
    return parsed.version, int(parsed)


def summarize(entries: Iterable[Mapping[str, Any]]) -> list[HostSummary]:
    """Group HAR entries by host.

    Entries whose URL is not HTTP(S) are skipped. Entries without a response (see
    :func:`is_failed`) count only as failed requests: no bytes, addresses or TLS details.

    Parameters
    ----------
    entries : Iterable of Mapping
        The ``log.entries`` of a HAR document.

    Returns
    -------
    list of HostSummary
        One summary per host, the most bytes first, then by host name.
    """
    requests: dict[str, int] = {}
    failed: dict[str, int] = {}
    sizes: dict[str, int] = {}
    ips: dict[str, set[str]] = {}
    tls: dict[str, TlsDetails] = {}
    for entry in entries:
        host = request_host(entry)
        if host is None:
            continue
        requests.setdefault(host, 0)
        failed.setdefault(host, 0)
        sizes.setdefault(host, 0)
        ips.setdefault(host, set())
        if is_failed(entry):
            failed[host] += 1
            continue
        requests[host] += 1
        sizes[host] += entry_bytes(entry)
        address = server_ip(entry)
        if address is not None:
            ips[host].add(address)
        details = tls_details(entry)
        if details is not None:
            tls.setdefault(host, details)
    summaries = [
        HostSummary(
            host=host,
            requests=count,
            failed_requests=failed[host],
            transfer_bytes=sizes[host],
            server_ips=tuple(sorted(ips[host], key=_address_order)),
            tls=tls.get(host),
        )
        for host, count in requests.items()
    ]
    return sorted(summaries, key=lambda summary: (-summary.transfer_bytes, summary.host))

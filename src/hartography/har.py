"""Read a HAR file and summarize it per host."""

import ipaddress
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

HTTP_SCHEMES = frozenset({"http", "https"})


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
class AddressSummary:
    """What one server IP address served while the page loaded.

    Attributes
    ----------
    ip : str or None
        Server IP address in canonical form, or ``None`` for responses whose HAR entry has no
        server address, such as responses served from the browser cache.
    hosts : tuple of str
        Host names the address answered for, sorted.
    requests : int
        Number of HTTP(S) requests answered from the address.
    transfer_bytes : int
        Bytes received from the address, counted as in :func:`entry_bytes`.
    """

    ip: str | None
    hosts: tuple[str, ...]
    requests: int
    transfer_bytes: int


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
        parts = urlsplit(entry.get("request", {}).get("url", ""))
        if parts.scheme not in HTTP_SCHEMES or not parts.hostname:
            continue
        host = parts.hostname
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


def summarize_addresses(entries: Iterable[Mapping[str, Any]]) -> list[AddressSummary]:
    """Group the answered HAR entries by server IP address.

    Entries whose URL is not HTTP(S) and entries without a response (see :func:`is_failed`) are
    skipped, so the requests and bytes here add up to those of :func:`summarize`. Answered
    entries without a server address are grouped under ``ip=None``.

    Parameters
    ----------
    entries : Iterable of Mapping
        The ``log.entries`` of a HAR document.

    Returns
    -------
    list of AddressSummary
        One summary per address, the most bytes first, then IPv4 before IPv6 in numeric order,
        with the ``None`` group last among equals.
    """
    requests: dict[str | None, int] = {}
    sizes: dict[str | None, int] = {}
    hosts: dict[str | None, set[str]] = {}
    for entry in entries:
        parts = urlsplit(entry.get("request", {}).get("url", ""))
        if parts.scheme not in HTTP_SCHEMES or not parts.hostname or is_failed(entry):
            continue
        address = server_ip(entry)
        requests[address] = requests.get(address, 0) + 1
        sizes[address] = sizes.get(address, 0) + entry_bytes(entry)
        hosts.setdefault(address, set()).add(parts.hostname)
    summaries = [
        AddressSummary(
            ip=address,
            hosts=tuple(sorted(hosts[address])),
            requests=count,
            transfer_bytes=sizes[address],
        )
        for address, count in requests.items()
    ]
    return sorted(summaries, key=_address_summary_order)


def _address_summary_order(summary: AddressSummary) -> tuple[int, int, int]:
    """Sort key for :func:`summarize_addresses`.

    Parameters
    ----------
    summary : AddressSummary
        One address.

    Returns
    -------
    tuple of int
        Negative bytes, then the IP version and the address as an integer, with ``None`` after
        every address.
    """
    if summary.ip is None:
        return -summary.transfer_bytes, 7, 0
    version, number = _address_order(summary.ip)
    return -summary.transfer_bytes, version, number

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
        Negotiated protocol, such as ``"TLS 1.3"``.
    subject : str
        Subject name of the server certificate.
    issuer : str
        Issuer name of the server certificate.
    valid_from : datetime
        Start of the certificate's validity, in UTC.
    valid_to : datetime
        End of the certificate's validity, in UTC.
    """

    protocol: str
    subject: str
    issuer: str
    valid_from: datetime
    valid_to: datetime


@dataclass(frozen=True)
class HostSummary:
    """What one host served while the page loaded.

    Attributes
    ----------
    host : str
        Lower-case host name from the request URLs.
    requests : int
        Number of HTTP(S) requests to the host that got a response.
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
    transfer_bytes: int
    server_ips: tuple[str, ...]
    tls: TlsDetails | None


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
        subject=str(details.get("subjectName", "")),
        issuer=str(details.get("issuer", "")),
        valid_from=datetime.fromtimestamp(float(details.get("validFrom", 0)), tz=UTC),
        valid_to=datetime.fromtimestamp(float(details.get("validTo", 0)), tz=UTC),
    )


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

    Entries whose URL is not HTTP(S) or whose response has status 0 (no response) are skipped.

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
    sizes: dict[str, int] = {}
    ips: dict[str, set[str]] = {}
    tls: dict[str, TlsDetails] = {}
    for entry in entries:
        parts = urlsplit(entry.get("request", {}).get("url", ""))
        if parts.scheme not in HTTP_SCHEMES or not parts.hostname:
            continue
        if not entry.get("response", {}).get("status"):
            continue
        host = parts.hostname
        requests[host] = requests.get(host, 0) + 1
        sizes[host] = sizes.get(host, 0) + entry_bytes(entry)
        address = server_ip(entry)
        ips.setdefault(host, set())
        if address is not None:
            ips[host].add(address)
        details = tls_details(entry)
        if details is not None:
            tls.setdefault(host, details)
    summaries = [
        HostSummary(
            host=host,
            requests=count,
            transfer_bytes=sizes[host],
            server_ips=tuple(sorted(ips[host], key=_address_order)),
            tls=tls.get(host),
        )
        for host, count in requests.items()
    ]
    return sorted(summaries, key=lambda summary: (-summary.transfer_bytes, summary.host))

"""Turn a capture into a JSON summary and terminal tables."""

import json
from collections.abc import Mapping
from dataclasses import asdict
from pathlib import Path
from typing import Any

from hartography import __version__
from hartography.capture import CaptureResult
from hartography.har import AddressSummary, HostSummary
from hartography.routing import AddressOrigin, OrganizationShare, RoutingResult

SCHEMA_VERSION = 2


def build_summary(
    result: CaptureResult,
    hosts: list[HostSummary],
    addresses: list[AddressSummary],
    routing: RoutingResult | str | None,
) -> dict[str, Any]:
    """Return the JSON-ready summary of one capture.

    Parameters
    ----------
    result : CaptureResult
        What the capture produced.
    hosts : list of HostSummary
        Per-host summary of the HAR.
    addresses : list of AddressSummary
        Per-address summary of the HAR.
    routing : RoutingResult or str or None
        Origins and organization shares, the error message when the routing data could not be
        loaded, or ``None`` when the lookup was turned off.

    Returns
    -------
    dict
        ``schema``, tool and browser versions, the URLs, the capture time, the HAR file name,
        one record per host, one per server address, one per organization, and ``routing``:
        ``null`` when the lookup was off, ``{"error": ...}`` when it failed, otherwise the
        dataset snapshots used. Times are ISO 8601 in UTC.
    """
    if isinstance(routing, RoutingResult):
        routing_record: dict[str, Any] | None = {
            "snapshots": [asdict(snapshot) for snapshot in routing.snapshots]
        }
        origins: Mapping[str, AddressOrigin] = routing.origins
        organizations = routing.organizations
    else:
        routing_record = {"error": routing} if routing is not None else None
        origins = {}
        organizations = []
    total = sum(address.transfer_bytes for address in addresses)
    return {
        "schema": SCHEMA_VERSION,
        "hartography": __version__,
        "browser": f"chromium {result.browser_version}",
        "url": result.url,
        "final_url": result.final_url,
        "captured_at": result.started_at.isoformat(),
        "har": result.har_path.name,
        "routing": routing_record,
        "hosts": [_host_record(host) for host in hosts],
        "addresses": [_address_record(address, origins) for address in addresses],
        "organizations": [_organization_record(share, total) for share in organizations],
    }


def _host_record(host: HostSummary) -> dict[str, Any]:
    """Return one host as a JSON-ready dict.

    Parameters
    ----------
    host : HostSummary
        The host to convert.

    Returns
    -------
    dict
        The host's fields, with TLS validity dates as ISO 8601 strings.
    """
    record = asdict(host)
    record["server_ips"] = list(host.server_ips)
    if host.tls is not None:
        for key in ("valid_from", "valid_to"):
            moment = getattr(host.tls, key)
            record["tls"][key] = moment.isoformat() if moment is not None else None
    return record


def _address_record(
    address: AddressSummary, origins: Mapping[str, AddressOrigin]
) -> dict[str, Any]:
    """Return one server address and its origin as a JSON-ready dict.

    Parameters
    ----------
    address : AddressSummary
        The address to convert.
    origins : Mapping of str to AddressOrigin
        Known origins; empty when the lookup was off or failed.

    Returns
    -------
    dict
        ``ip``, ``hosts``, ``requests`` and ``transfer_bytes``, then ``prefix``, ``asn``,
        ``origins``, ``as_name``, ``org_id``, ``organization`` and ``country``, which are
        ``null`` (or an empty list) when unknown.
    """
    origin = origins.get(address.ip) if address.ip is not None else None
    info = origin.as_info if origin is not None else None
    return {
        "ip": address.ip,
        "hosts": list(address.hosts),
        "requests": address.requests,
        "transfer_bytes": address.transfer_bytes,
        "prefix": origin.prefix if origin else None,
        "asn": origin.asn if origin else None,
        "origins": list(origin.origins) if origin else [],
        "as_name": info.name if info else None,
        "org_id": info.org_id if info else None,
        "organization": info.organization if info else None,
        "country": info.country if info else None,
    }


def _organization_record(share: OrganizationShare, total: int) -> dict[str, Any]:
    """Return one organization's share as a JSON-ready dict.

    Parameters
    ----------
    share : OrganizationShare
        The organization to convert.
    total : int
        Bytes received from all addresses, for ``byte_share``.

    Returns
    -------
    dict
        The share's fields plus ``byte_share``, its fraction of ``total`` rounded to four
        decimals (zero when ``total`` is zero).
    """
    record = asdict(share)
    record["asns"] = list(share.asns)
    record["hosts"] = list(share.hosts)
    record["byte_share"] = round(share.transfer_bytes / total, 4) if total else 0.0
    return record


def write_summary(summary: dict[str, Any], path: Path) -> None:
    """Write a summary as indented JSON.

    Parameters
    ----------
    summary : dict
        The output of :func:`build_summary`.
    path : pathlib.Path
        Where to write it.
    """
    path.write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def format_table(
    hosts: list[HostSummary], origins: Mapping[str, AddressOrigin] | None = None
) -> str:
    """Return the hosts as a plain-text table, one row per host.

    Parameters
    ----------
    hosts : list of HostSummary
        Per-host summary of the HAR.
    origins : Mapping of str to AddressOrigin, optional
        Origins of the server addresses. When given, an ASN column follows IPS.

    Returns
    -------
    str
        Columns HOST, IPS, (ASN,) REQUESTS, FAILED, BYTES, TLS and ISSUER, separated by two
        spaces. A host with several IP addresses shows the first and how many more there are;
        the ASN column does the same with the distinct origin ASes.
    """
    header = ["HOST", "IPS", "REQUESTS", "FAILED", "BYTES", "TLS", "ISSUER"]
    numeric = {"REQUESTS", "FAILED", "BYTES"}
    if origins is not None:
        header.insert(2, "ASN")
    rows = [header]
    for host in hosts:
        cells = {
            "HOST": host.host,
            "IPS": _more_cell(list(host.server_ips)),
            "ASN": _asn_cell(host.server_ips, origins or {}),
            "REQUESTS": str(host.requests),
            "FAILED": str(host.failed_requests),
            "BYTES": str(host.transfer_bytes),
            "TLS": host.tls.protocol if host.tls else "-",
            "ISSUER": host.tls.issuer if host.tls and host.tls.issuer else "-",
        }
        rows.append([cells[column] for column in header])
    return _render(rows, {index for index, name in enumerate(header) if name in numeric})


def format_organizations(organizations: list[OrganizationShare]) -> str:
    """Return the organizations as a plain-text table, one row per organization.

    Parameters
    ----------
    organizations : list of OrganizationShare
        What each organization served, as from :func:`hartography.routing.by_organization`.

    Returns
    -------
    str
        Columns ORGANIZATION, CC, ASN, HOSTS, REQUESTS, BYTES and SHARE (percent of all bytes,
        one decimal). An organization without a name shows its ``AS<n>`` group, and the group
        without an origin AS shows ``unknown``.
    """
    total = sum(share.transfer_bytes for share in organizations)
    header = ["ORGANIZATION", "CC", "ASN", "HOSTS", "REQUESTS", "BYTES", "SHARE"]
    rows = [header]
    for share in organizations:
        rows.append(
            [
                share.organization or share.org_id or "unknown",
                share.country or "-",
                _more_cell([f"AS{asn}" for asn in share.asns]),
                str(len(share.hosts)),
                str(share.requests),
                str(share.transfer_bytes),
                f"{100 * share.transfer_bytes / total:.1f}%" if total else "-",
            ]
        )
    return _render(rows, {3, 4, 5, 6})


def _render(rows: list[list[str]], numeric: set[int]) -> str:
    """Lay out rows as columns separated by two spaces.

    Parameters
    ----------
    rows : list of list of str
        Header first, then the data rows.
    numeric : set of int
        Column indexes to right-align.

    Returns
    -------
    str
        The table without trailing spaces.
    """
    widths = [max(len(row[column]) for row in rows) for column in range(len(rows[0]))]
    return "\n".join(
        "  ".join(
            cell.rjust(widths[column]) if column in numeric else cell.ljust(widths[column])
            for column, cell in enumerate(row)
        ).rstrip()
        for row in rows
    )


def _more_cell(items: list[str]) -> str:
    """Return a cell that shows the first item and how many more there are.

    Parameters
    ----------
    items : list of str
        Values in display order.

    Returns
    -------
    str
        ``"-"`` for none, the item for one, ``"<first> +N"`` for more.
    """
    if not items:
        return "-"
    if len(items) == 1:
        return items[0]
    return f"{items[0]} +{len(items) - 1}"


def _asn_cell(ips: tuple[str, ...], origins: Mapping[str, AddressOrigin]) -> str:
    """Return the ASN column for one host.

    Parameters
    ----------
    ips : tuple of str
        The host's server addresses, sorted.
    origins : Mapping of str to AddressOrigin
        Origins of the addresses.

    Returns
    -------
    str
        The distinct origin ASes of the addresses in address order, as in :func:`_more_cell`.
    """
    asns: list[str] = []
    for ip in ips:
        origin = origins.get(ip)
        if origin is not None and origin.asn is not None and f"AS{origin.asn}" not in asns:
            asns.append(f"AS{origin.asn}")
    return _more_cell(asns)

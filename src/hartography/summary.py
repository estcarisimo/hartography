"""Turn a capture into a JSON summary and a terminal table."""

import json
from dataclasses import asdict
from pathlib import Path
from typing import Any

from hartography import __version__
from hartography.capture import CaptureResult
from hartography.har import HostSummary

SCHEMA_VERSION = 1


def build_summary(result: CaptureResult, hosts: list[HostSummary]) -> dict[str, Any]:
    """Return the JSON-ready summary of one capture.

    Parameters
    ----------
    result : CaptureResult
        What the capture produced.
    hosts : list of HostSummary
        Per-host summary of the HAR.

    Returns
    -------
    dict
        ``schema``, tool and browser versions, the URLs, the capture time, the HAR file name
        and one record per host. Times are ISO 8601 in UTC.
    """
    return {
        "schema": SCHEMA_VERSION,
        "hartography": __version__,
        "browser": f"chromium {result.browser_version}",
        "url": result.url,
        "final_url": result.final_url,
        "captured_at": result.started_at.isoformat(),
        "har": result.har_path.name,
        "hosts": [_host_record(host) for host in hosts],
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


def format_table(hosts: list[HostSummary]) -> str:
    """Return the hosts as a plain-text table, one row per host.

    Parameters
    ----------
    hosts : list of HostSummary
        Per-host summary of the HAR.

    Returns
    -------
    str
        Columns HOST, IPS, REQUESTS, FAILED, BYTES, TLS and ISSUER, separated by two spaces.
        A host with several IP addresses shows the first and how many more there are.
    """
    header = ("HOST", "IPS", "REQUESTS", "FAILED", "BYTES", "TLS", "ISSUER")
    rows = [header] + [
        (
            host.host,
            _ips_cell(host.server_ips),
            str(host.requests),
            str(host.failed_requests),
            str(host.transfer_bytes),
            host.tls.protocol if host.tls else "-",
            host.tls.issuer if host.tls and host.tls.issuer else "-",
        )
        for host in hosts
    ]
    widths = [max(len(row[column]) for row in rows) for column in range(len(header))]
    numeric = {2, 3, 4}
    return "\n".join(
        "  ".join(
            cell.rjust(widths[column]) if column in numeric else cell.ljust(widths[column])
            for column, cell in enumerate(row)
        ).rstrip()
        for row in rows
    )


def _ips_cell(ips: tuple[str, ...]) -> str:
    """Return the IPS column for one host.

    Parameters
    ----------
    ips : tuple of str
        The host's server IP addresses, sorted.

    Returns
    -------
    str
        ``"-"`` for none, the address for one, ``"<first> +N"`` for more.
    """
    if not ips:
        return "-"
    if len(ips) == 1:
        return ips[0]
    return f"{ips[0]} +{len(ips) - 1}"

"""Turn a summary into the contents of a report, without the network or the website."""

import json
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from hartography import __version__
from hartography.as2org import OrgSource, UpdateCheck
from hartography.control import Control, CountrySource, UnknownReason
from hartography.dns import CONCLUSIVE, PUBLIC_RESOLVERS
from hartography.providers import EvidenceKind, ProviderBasis
from hartography.routing import Attribution
from hartography.summary import KIND_NAMES, SCHEMA_VERSION, unnamed_label
from hartography.tls import ProbeOutcome, ValidationFailure
from hartography.walk import (
    FIRST_ERROR_STATUS,
    LinkSkip,
    NotVisited,
    RobotsOutcome,
    StopReason,
    display_url,
)

SUMMARY_SUFFIX = ".summary.json"
WALK_SCHEMA = 2
LOOKUPS_SCHEMA = 3
ORG_SOURCE_SCHEMA = 4
SCHEMAS = (1, WALK_SCHEMA, LOOKUPS_SCHEMA, SCHEMA_VERSION)

MAX_SHARES = 5
MAX_HOSTS = 10
MAX_ROWS = 5
MAX_LOOKUPS = 3
MAX_REASONS = 3
MAX_OTHER_NAMES = 3
LEADERS = 3

MALFORMED = (ArithmeticError, AttributeError, LookupError, TypeError, ValueError)

NAMED_RESOLVERS = ("system", *(resolver.name for resolver in PUBLIC_RESOLVERS))
OTHER_RESOLVER = "another resolver"

ORGANIZATION_REASONS = {
    Attribution.NO_PREFIX: "no covering prefix",
    Attribution.NO_ADDRESS: "no server address",
}
PROVIDER_REASONS = {
    ProviderBasis.NO_RULE: "not on the list",
    ProviderBasis.NO_PREFIX: "no covering prefix",
    ProviderBasis.NO_ADDRESS: "no server address",
}
CONTROL_REASONS = {
    UnknownReason.NO_ADDRESS: "no server address",
    UnknownReason.NO_PREFIX: "no covering prefix",
    UnknownReason.ORIGIN_ASES_DIFFER: "origin ASes differ",
    UnknownReason.SITE_COUNTRY_UNKNOWN: "site country unknown",
    UnknownReason.REGISTRATION_COUNTRY_UNKNOWN: "registration country unknown",
}
CONTROL_NAMES = {
    Control.STATE: "State",
    Control.GLOBAL: "Global",
    Control.LOCAL: "Local",
    Control.REGIONAL: "Regional",
    Control.FOREIGN_NOT_CLASSIFIED: "Foreign, not classified",
}
CONTROL_MEANINGS = {
    Control.STATE: "State: a government or a state-owned company runs the network.",
    Control.GLOBAL: "Global: it operates on several continents.",
    Control.LOCAL: "Local: it is registered in the site's country.",
    Control.REGIONAL: "Regional: it stays within one continent.",
    Control.FOREIGN_NOT_CLASSIFIED: "Foreign: it is registered in another country.",
}
EVIDENCE_NAMES = {
    EvidenceKind.ORIGIN_AS: "AS",
    EvidenceKind.HOST_NAME: "host name",
    EvidenceKind.CNAME: "CNAME",
    EvidenceKind.RESPONSE_HEADER: "header",
}
VALIDATION_FAILURES = {
    ValidationFailure.EXPIRED: "expired",
    ValidationFailure.NOT_YET_VALID: "not valid yet",
    ValidationFailure.SELF_SIGNED: "self-signed",
    ValidationFailure.UNKNOWN_ISSUER: "issuer not trusted",
    ValidationFailure.NAME_MISMATCH: "for another name",
    ValidationFailure.OTHER: "rejected",
}
STOPS = {
    StopReason.DEPTH: "It stopped at the depth limit.",
    StopReason.MAX_PAGES: "It stopped at the page cap.",
    StopReason.TOO_MANY_REQUESTS: "It stopped when the site answered 429 Too Many Requests.",
}
NOT_VISITED = {
    NotVisited.DEPTH: "beyond the depth",
    NotVisited.MAX_PAGES: "over the cap",
    NotVisited.STOPPED: "left at the stop",
}
SKIPPED = {
    LinkSkip.OTHER_ORIGIN: "to other sites",
    LinkSkip.ROBOTS_TXT: "disallowed by robots.txt",
    LinkSkip.CDN_CGI: "to Cloudflare's /cdn-cgi/",
    LinkSkip.NOT_HTTP: "not HTTP",
    LinkSkip.FRAGMENT: "to a fragment",
    LinkSkip.DOWNLOAD: "downloads",
    LinkSkip.MALFORMED: "malformed",
}
ROBOTS = {
    RobotsOutcome.PARSED: "robots.txt was read and followed",
    RobotsOutcome.UNAVAILABLE: "the site has no robots.txt",
    RobotsOutcome.UNREACHABLE: "robots.txt could not be read, so no other page was loaded",
}
PROBE_FAILURES = {
    ProbeOutcome.NAME_RESOLUTION_FAILED: "not checked: name not resolved",
    ProbeOutcome.CONNECTION_REFUSED: "not checked: connection refused",
    ProbeOutcome.UNREACHABLE: "not checked: unreachable",
    ProbeOutcome.TIMEOUT: "not checked: timeout",
    ProbeOutcome.HANDSHAKE_FAILURE: "not checked: handshake failed",
    ProbeOutcome.MALFORMED_CERTIFICATE: "not checked: malformed certificate",
}


class ReportError(RuntimeError):
    """Raised when a report cannot be made from a summary."""


@dataclass(frozen=True)
class Shown[Item]:
    """The first items of a list, and how many were left out.

    Attributes
    ----------
    items : tuple
        The items to show.
    omitted : int
        How many more there are in the summary.
    """

    items: tuple[Item, ...]
    omitted: int


@dataclass(frozen=True)
class ShareRow:
    """One row of a table of shares.

    Attributes
    ----------
    name : str
        Who the row stands for.
    detail : str
        What is needed to read it, or an empty string.
    requests : int
        Requests that got a response.
    transfer_bytes : int
        Bytes received.
    request_share : float or None
        Fraction of the page's requests, or ``None`` when there are none.
    byte_share : float or None
        Fraction of the page's bytes, or ``None`` when no bytes were received.
    identified : bool
        Whether the row names an organization or an AS. False for the unknown part and for the
        rows that were added up because they do not fit.
    """

    name: str
    detail: str
    requests: int
    transfer_bytes: int
    request_share: float | None
    byte_share: float | None
    identified: bool


@dataclass(frozen=True)
class Headline:
    """The main answer of the report.

    Attributes
    ----------
    subject : str
        Who the sentence is about, or an empty string if nobody can be named.
    text : str
        The rest of the sentence.
    detail : str
        The numbers behind it, or an empty string.
    """

    subject: str
    text: str
    detail: str


@dataclass(frozen=True)
class Fact:
    """One number about the capture.

    Attributes
    ----------
    label : str
        What it counts.
    value : str
        The number, or ``"not looked up"``.
    """

    label: str
    value: str


@dataclass(frozen=True)
class ProtocolRow:
    """Hosts with the same protocol.

    Attributes
    ----------
    name : str
        The protocol, or why there is none.
    hosts : int
        How many hosts.
    share : float
        Fraction of the hosts.
    """

    name: str
    hosts: int
    share: float


@dataclass(frozen=True)
class HostRow:
    """One host of the page.

    Attributes
    ----------
    name : str
        Host name.
    network : str
        ASes and organizations behind its addresses, or an empty string if they were not looked
        up.
    requests : int
        Requests that got a response.
    failed : int
        Requests that got none.
    transfer_bytes : int
        Bytes received.
    protocol : str
        Protocol that Chromium reported, or an empty string.
    issuer : str
        Issuer of the certificate that Chromium saw, or an empty string.
    check : str
        Result of Hartography's own handshake, or an empty string if there was none.
    """

    name: str
    network: str
    requests: int
    failed: int
    transfer_bytes: int
    protocol: str
    issuer: str
    check: str


@dataclass(frozen=True)
class LookupRow:
    """A host without a server address, and what Hartography's own lookups say about it.

    Attributes
    ----------
    host : str
        Host name.
    network : str
        ASes and organizations of the addresses that DNS and Hartography's own TLS handshakes gave.
    """

    host: str
    network: str


@dataclass(frozen=True)
class Conflict:
    """A host whose evidence names another provider than its address does.

    Attributes
    ----------
    host : str
        Host name.
    address : str
        Provider that the address belongs to, or ``"unknown"``.
    suggested : str
        The other providers, each with the kinds of evidence that name it.
    requests : int
        Requests with conflicting evidence.
    """

    host: str
    address: str
    suggested: str
    requests: int


@dataclass(frozen=True)
class Zone:
    """A DNS zone of the page's hosts.

    Attributes
    ----------
    name : str
        Name of the zone.
    nameservers : str
        Its first nameserver and how many more there are.
    hosts : int
        How many hosts of the page are in it.
    """

    name: str
    nameservers: str
    hosts: int


@dataclass(frozen=True)
class Alias:
    """A host that is an alias of another name.

    Attributes
    ----------
    host : str
        Host name.
    target : str
        Where its CNAME chain ends, and how many other ends there are.
    """

    host: str
    target: str


@dataclass(frozen=True)
class DnsSection:
    """What DNS says about the page's hosts.

    Attributes
    ----------
    zones : Shown of Zone
        Zones, the ones with the most hosts first.
    without_zone : int
        Hosts that were looked up and whose zone no resolver gave.
    aliases : Shown of Alias
        Hosts with a CNAME.
    differing : Shown of str
        Hosts for which the resolvers returned different addresses.
    compared : int
        Hosts for which at least two resolvers could be compared.
    skipped : int
        Hosts that are not DNS names.
    lookups : int
        Lookups made through all the resolvers.
    failed : int
        How many of them failed.
    """

    zones: Shown[Zone]
    without_zone: int
    aliases: Shown[Alias]
    differing: Shown[str]
    compared: int
    skipped: int
    lookups: int
    failed: int


@dataclass(frozen=True)
class TlsProblem:
    """A server whose certificate was rejected or could not be checked.

    Attributes
    ----------
    server : str
        Host name, with the port unless it is 443.
    result : str
        What went wrong.
    """

    server: str
    result: str


@dataclass(frozen=True)
class TlsSection:
    """What Hartography's own handshakes found.

    Attributes
    ----------
    servers : int
        Servers that were probed.
    valid : int
        How many have a valid certificate.
    next_server : str
        Server whose valid certificate expires first, or an empty string if none is valid.
    next_days : int
        Days that it had left.
    problems : Shown of TlsProblem
        The servers without a valid certificate.
    """

    servers: int
    valid: int
    next_server: str
    next_days: int
    problems: Shown[TlsProblem]


@dataclass(frozen=True)
class WalkSection:
    """The pages that the numbers of the report cover.

    Attributes
    ----------
    origin : str
        Origin whose links were followed, or an empty string if there was none.
    max_depth, max_pages : int
        The limits of the walk.
    pause : float
        Seconds between page loads.
    pages : int
        Pages that were loaded, the entry page included.
    results : str
        Pages per result, the most pages first, such as ``8 HTTP 200, 1 HTTP 404``. Results
        that do not fit are added up at the end.
    stop : str
        Why the walk ended before it ran out of pages, or an empty string.
    robots : str
        What ``robots.txt`` did, or an empty string if it was not asked for.
    not_visited : str
        Pages of the site that were found and not loaded, per reason, or an empty string.
    skipped : str
        Links that could not lead to a page of the site, per reason, or an empty string.
    """

    origin: str
    max_depth: int
    max_pages: int
    pause: float
    pages: int
    results: str
    stop: str
    robots: str
    not_visited: str
    skipped: str


@dataclass(frozen=True)
class Report:
    """Everything that a report shows. All its text is still untrusted.

    Attributes
    ----------
    site : str
        Host of the URL that was captured.
    url, final_url : str
        The URLs before and after redirects, without query strings or fragments.
    url_shortened : bool
        Whether a query string or a fragment was left out.
    captured_at : datetime
        When the capture started, in UTC.
    page_status : int or None
        HTTP status of the page.
    error_page : bool
        Whether the status is 400 or higher.
    browser : str
        Browser and version.
    captured_with, reported_with : str
        Versions of Hartography that made the capture and the report.
    resolvers : tuple of str or None
        Names of the DNS resolvers, or ``None`` if DNS was not looked up. No addresses.
    snapshots : tuple of str or None
        Datasets with their dates, or ``None`` if ASes were not looked up.
    stale_check : bool
        Whether newer data could not be looked for.
    incomplete_registries : tuple of str
        Registries whose organizations are mostly missing from AS2Org.
    site_country : str
        Country of the site and where it comes from, or an empty string.
    headline : Headline
        The main answer.
    facts : tuple of Fact
        A few numbers.
    organizations, providers, control : tuple of ShareRow or None
        Shares, always with a row for the unknown part, or ``None`` if they were not looked up.
    borges : bool
        Whether the organizations come from Borges instead of AS2Org.
    control_meanings : str
        What each control category on the page means.
    conflicts : Shown of Conflict or None
        Conflicting evidence, or ``None`` if providers were not identified.
    protocols : tuple of ProtocolRow
        Hosts per protocol.
    hosts : Shown of HostRow
        The page's host, then the ones with the most bytes.
    omitted_byte_share : float or None
        Fraction of the bytes that the omitted hosts served.
    lookups : Shown of LookupRow or None
        The hosts without a server address for which a lookup gave one, or ``None`` if ASes were
        not looked up or the summary is older than this field.
    dns : DnsSection or None
        DNS, or ``None`` if it was not looked up.
    tls : TlsSection or None
        Hartography's own handshakes, or ``None`` if they were not made.
    walk : WalkSection or None
        The pages that the numbers cover, or ``None`` if the capture loaded the page alone.
    source : str
        File name of the summary.
    """

    site: str
    url: str
    final_url: str
    url_shortened: bool
    captured_at: datetime
    page_status: int | None
    error_page: bool
    browser: str
    captured_with: str
    reported_with: str
    resolvers: tuple[str, ...] | None
    snapshots: tuple[str, ...] | None
    stale_check: bool
    incomplete_registries: tuple[str, ...]
    site_country: str
    headline: Headline
    facts: tuple[Fact, ...]
    organizations: tuple[ShareRow, ...] | None
    providers: tuple[ShareRow, ...] | None
    control: tuple[ShareRow, ...] | None
    borges: bool
    control_meanings: str
    conflicts: Shown[Conflict] | None
    protocols: tuple[ProtocolRow, ...]
    hosts: Shown[HostRow]
    omitted_byte_share: float | None
    lookups: Shown[LookupRow] | None
    dns: DnsSection | None
    tls: TlsSection | None
    walk: WalkSection | None
    source: str


def load_report(path: Path) -> Report:
    """Read a summary file and return the contents of its report.

    Parameters
    ----------
    path : pathlib.Path
        A ``<host>.summary.json`` file.

    Returns
    -------
    Report
        What the report shows.

    Raises
    ------
    ReportError
        If the file cannot be read, is not a summary, has an unsupported ``schema`` or lacks a
        field.
    """
    try:
        summary = json.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise ReportError(f"cannot read {path}: {error.strerror}") from error
    except (ValueError, RecursionError) as error:
        raise ReportError(f"{path} is not a JSON file: {error}") from error
    if not isinstance(summary, dict) or "schema" not in summary:
        raise ReportError(f"{path} is not a Hartography summary: it has no `schema`")
    if summary["schema"] not in SCHEMAS:
        raise ReportError(
            f"{path} has schema {summary['schema']!r}, and hartography {__version__} reads only "
            f"schemas {', '.join(map(str, SCHEMAS))}. Capture the page again, or use the version "
            "that wrote it."
        )
    try:
        return build_report(summary, path.name)
    except MALFORMED as error:
        raise ReportError(
            f"{path} is not a complete summary ({error!r}). An earlier "
            "version of hartography may have written it: capture the page again."
        ) from error


def build_report(summary: dict[str, Any], source: str) -> Report:
    """Choose what a report shows of a summary.

    Parameters
    ----------
    summary : dict
        A summary with a supported ``schema``, as written by
        :func:`hartography.summary.write_summary`. One of schema 1 has no ``walk``, one before
        schema 3 has no ``lookup_addresses``, and one before schema 4 names organizations with
        AS2Org only.
    source : str
        File name of the summary, which the report points to for what it leaves out.

    Returns
    -------
    Report
        What the report shows.
    """
    url, url_cut = display_url(summary["url"])
    final_url, final_url_cut = display_url(summary["final_url"])
    walk = summary["walk"] if summary["schema"] >= WALK_SCHEMA else None
    status = summary["page_status"]
    error_page = status is not None and status >= FIRST_ERROR_STATUS
    page_host = urlsplit(summary["final_url"]).hostname
    hosts = sorted(
        summary["hosts"],
        key=lambda host: (host["host"] != page_host, -host["transfer_bytes"], host["host"]),
    )
    organizations = _organization_rows(
        summary["organizations"], one_row_per_origin=summary["schema"] >= LOOKUPS_SCHEMA
    )
    routing = summary["routing"]
    registration = _registration(summary) if routing else None
    dns = summary["dns"]
    return Report(
        site=urlsplit(summary["url"]).hostname or "",
        url=url,
        final_url=final_url,
        url_shortened=url_cut or final_url_cut,
        captured_at=_utc(summary["captured_at"]),
        page_status=status,
        error_page=error_page,
        browser=summary["browser"],
        captured_with=summary["hartography"],
        reported_with=__version__,
        resolvers=_resolver_names(dns) if dns else None,
        snapshots=_snapshots(summary) if routing else None,
        stale_check=bool(routing) and UpdateCheck.FAILED in routing["update_check"].values(),
        incomplete_registries=(
            tuple(registration["incomplete_registries"]) if registration else ()
        ),
        site_country=_site_country(summary["site_country"]),
        headline=_headline(
            organizations, hosts, error_page=error_page, pages=len(walk["pages"]) if walk else None
        ),
        facts=_facts(summary["organizations"], organizations, hosts, walk),
        organizations=_fold(organizations),
        providers=_fold(_provider_rows(summary["providers"])),
        control=_fold(_control_rows(summary["control"])),
        borges=bool(routing) and _organization_source(summary) is OrgSource.BORGES,
        control_meanings=" ".join(
            meaning
            for control, meaning in CONTROL_MEANINGS.items()
            if any(record["control"] == control for record in summary["control"] or ())
        ),
        conflicts=_conflicts(hosts) if summary["providers"] is not None else None,
        protocols=_protocols(hosts),
        hosts=_show((_host_row(host) for host in hosts), MAX_HOSTS),
        omitted_byte_share=_byte_share(hosts[MAX_HOSTS:], hosts),
        lookups=(
            _show(
                (
                    _lookup_row(host)
                    for host in hosts
                    if host["lookup_addresses"] and not host["server_ips"]
                ),
                MAX_LOOKUPS,
            )
            if routing and summary["schema"] >= LOOKUPS_SCHEMA
            else None
        ),
        dns=_dns_section(hosts, dns) if dns else None,
        tls=_tls_section(hosts) if summary["tls_probes"] else None,
        walk=_walk_section(walk) if walk else None,
        source=source,
    )


def file_stem(summary_path: Path) -> str:
    """Return what the report's files are named after.

    Parameters
    ----------
    summary_path : pathlib.Path
        Path of the summary.

    Returns
    -------
    str
        The file name without ``.summary.json``, or without its last suffix if it has another
        one.
    """
    if summary_path.name.endswith(SUMMARY_SUFFIX):
        return summary_path.name.removesuffix(SUMMARY_SUFFIX)
    return summary_path.stem


def count(number: int, noun: str) -> str:
    """Write ``number`` with ``noun`` in the singular or the plural.

    Parameters
    ----------
    number : int
        How many.
    noun : str
        Singular noun that takes an ``s`` in the plural.

    Returns
    -------
    str
        For example ``"1 host"`` or ``"1,200 hosts"``.
    """
    return f"{number:,} {noun}" if number == 1 else f"{number:,} {noun}s"


def percent(share: float | None) -> str:
    """Write a fraction as a percentage.

    Parameters
    ----------
    share : float or None
        Fraction between 0 and 1, or ``None`` when it is undefined.

    Returns
    -------
    str
        One decimal, such as ``"38.2%"``; ``"<0.1%"`` for less than that but not zero, and
        ``"n/a"`` for ``None``.
    """
    if share is None:
        return "n/a"
    text = f"{100 * share:.1f}%"
    return "<0.1%" if share > 0 and text == "0.0%" else text


def size(number: int) -> str:
    """Write a number of bytes in decimal units.

    Parameters
    ----------
    number : int
        How many bytes.

    Returns
    -------
    str
        Three significant digits or more, such as ``"845 B"``, ``"35.3 kB"`` or ``"1.69 MB"``.
    """
    if number < 1000:
        return f"{number} B"
    value, unit = number / 1000, "kB"
    for larger in ("MB", "GB"):
        if value >= 999.5:
            value, unit = value / 1000, larger
    if value >= 99.95:
        return f"{value:,.0f} {unit}"
    return f"{value:.1f} {unit}" if value >= 9.995 else f"{value:.2f} {unit}"


def _utc(text: str) -> datetime:
    """Read a time of the summary.

    Parameters
    ----------
    text : str
        ISO 8601 time with its offset from UTC.

    Returns
    -------
    datetime
        The time in UTC.

    Raises
    ------
    ValueError
        If it is not such a time. One without an offset could be in any time zone.
    """
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        raise ValueError(f"{text!r} has no offset from UTC")
    return moment.astimezone(UTC)


def _show[Item](items: Iterable[Item], limit: int) -> Shown[Item]:
    """Keep the first items of a list.

    Parameters
    ----------
    items : Iterable
        All the items.
    limit : int
        How many to keep.

    Returns
    -------
    Shown
        The first ones, and how many were left out.
    """
    everything = tuple(items)
    return Shown(everything[:limit], max(0, len(everything) - limit))


def _first(values: Sequence[str], limit: int = 1, separator: str = ", ") -> str:
    """Write the first values of a list and how many more there are.

    Parameters
    ----------
    values : Sequence of str
        The values, in order.
    limit : int, default 1
        How many to write.
    separator : str, default ", "
        What to write between them.

    Returns
    -------
    str
        For example ``"a, b +3 more"``; empty for no values.
    """
    more = f" +{len(values) - limit} more" if len(values) > limit else ""
    return separator.join(values[:limit]) + more


def _resolver_names(dns: dict[str, Any]) -> tuple[str, ...]:
    """Return the DNS resolvers by name.

    Parameters
    ----------
    dns : dict
        The summary's ``dns``.

    Returns
    -------
    tuple of str
        Names that say nothing about the user's network. A resolver that the user gave by address
        is ``"another resolver"``.
    """
    return tuple(
        dict.fromkeys(
            resolver["name"] if resolver["name"] in NAMED_RESOLVERS else OTHER_RESOLVER
            for resolver in dns["resolvers"]
        )
    )


def _organization_source(summary: dict[str, Any]) -> OrgSource:
    """Return the dataset that names the organizations.

    Parameters
    ----------
    summary : dict
        The summary, with routing data. Before schema 4 the dataset was always AS2Org.

    Returns
    -------
    OrgSource
        The dataset.
    """
    if summary["schema"] < ORG_SOURCE_SCHEMA:
        return OrgSource.AS2ORG
    return OrgSource(summary["routing"]["as_to_organization"]["source"])


def _registration(summary: dict[str, Any]) -> dict[str, Any]:
    """Return the AS2Org release that gives AS names and registration countries.

    Parameters
    ----------
    summary : dict
        The summary, with routing data.

    Returns
    -------
    dict
        The release's record. Before schema 4 it also named the organizations.
    """
    old = summary["schema"] < ORG_SOURCE_SCHEMA
    record: dict[str, Any] = summary["routing"]["as_to_organization" if old else "as_registration"]
    return record


def _snapshots(summary: dict[str, Any]) -> tuple[str, ...]:
    """Return the datasets behind the attribution, with their dates.

    Parameters
    ----------
    summary : dict
        The summary, with routing data.

    Returns
    -------
    tuple of str
        The datasets and Hartography's list of networks.
    """
    routing = summary["routing"]
    families = ", ".join(
        f"{snapshot['family']} {snapshot['date']}" for snapshot in routing["prefix_to_as"]
    )
    as2org = f"CAIDA AS2Org {_registration(summary)['date']}"
    names = (
        (
            f"organizations from Borges {routing['as_to_organization']['date']}",
            f"AS names and countries from {as2org}",
        )
        if _organization_source(summary) is OrgSource.BORGES
        else (as2org,)
    )
    return (
        f"CAIDA prefix-to-AS {families}",
        *names,
        f"network list {summary['rules']['version']}",
    )


def _site_country(site: dict[str, Any] | None) -> str:
    """Say which country the site serves.

    Parameters
    ----------
    site : dict or None
        The summary's ``site_country``.

    Returns
    -------
    str
        The country and where it comes from, or why it is unknown. Empty for ``None``.
    """
    if site is None:
        return ""
    source = CountrySource(site["source"])
    if source is CountrySource.OPTION:
        return f"{site['country']}, as given with --site-country"
    if source is CountrySource.CCTLD:
        return f"{site['country']}, from the domain .{site['tld']}"
    if source is CountrySource.GENERIC_CCTLD:
        return f"unknown, because sites of any country use .{site['tld']}"
    return "unknown, because the host name does not end in a country's domain"


def _row(record: dict[str, Any], name: str, detail: str, *, identified: bool) -> ShareRow:
    """Return the row of one record of the summary.

    Parameters
    ----------
    record : dict
        A record with requests, bytes and shares.
    name : str
        Who the row stands for.
    detail : str
        What is needed to read it. For a row that identifies nobody, the reason.
    identified : bool
        Whether the row names someone.

    Returns
    -------
    ShareRow
        The row.
    """
    return ShareRow(
        name=name,
        detail=detail,
        requests=record["requests"],
        transfer_bytes=record["transfer_bytes"],
        request_share=record["request_share"],
        byte_share=record["byte_share"],
        identified=identified,
    )


def _organization_rows(
    records: list[dict[str, Any]] | None, *, one_row_per_origin: bool
) -> list[ShareRow] | None:
    """Return one row per record of the summary's ``organizations``.

    Parameters
    ----------
    records : list of dict or None
        The records.
    one_row_per_origin : bool
        Whether each record without an organization is about one set of origin ASes. Before
        schema 3, one record added up unrelated ASes, so several of them identify nobody.

    Returns
    -------
    list of ShareRow or None
        The rows, or ``None`` if organizations were not looked up. Organizations that share a
        name but not an identifier show the identifier too, and one that Borges made by merging
        others shows their names. An AS without an organization is named by its number.
    """
    if records is None:
        return None
    known = {(item["name"], item["org_id"]) for row in records for item in row["organizations"]}
    uses = Counter(name for name, _ in known)
    rows = []
    for record in records:
        organizations = record["organizations"]
        if record["attribution"] == Attribution.UNKNOWN_ORGANIZATION:
            asns = [system["asn"] for system in record["ases"]]
            if one_row_per_origin or len(asns) == 1:
                rows.append(_row(record, unnamed_label(asns), "", identified=True))
            else:
                reason = f"no organization for {_first([f'AS{asn}' for asn in asns], MAX_REASONS)}"
                rows.append(_row(record, "Unknown", reason, identified=False))
            continue
        if not organizations:
            reason = ORGANIZATION_REASONS[record["attribution"]]
            rows.append(_row(record, "Unknown", reason, identified=False))
            continue
        name = " / ".join(
            item["name"] if uses[item["name"]] == 1 else f"{item['name']} [{item['org_id']}]"
            for item in organizations
        )
        countries = "/".join(
            dict.fromkeys(item["registration_country"] or "?" for item in organizations)
        )
        ases = _first([f"AS{system['asn']}" for system in record["ases"]], limit=2)
        merged = [other for item in organizations for other in item.get("other_names", ())]
        merges = f"; merges {_first(merged, MAX_OTHER_NAMES, separator='; ')}" if merged else ""
        rows.append(_row(record, name, f"{ases}, {countries}{merges}", identified=True))
    return rows


def _provider_rows(records: list[dict[str, Any]] | None) -> list[ShareRow] | None:
    """Return one row per record of the summary's ``providers``.

    Parameters
    ----------
    records : list of dict or None
        The records.

    Returns
    -------
    list of ShareRow or None
        The rows, or ``None`` if providers were not identified.
    """
    if records is None:
        return None
    rows = []
    for record in records:
        if record["providers"]:
            name = " / ".join(provider["name"] for provider in record["providers"])
            kinds = dict.fromkeys(
                KIND_NAMES[kind] for provider in record["providers"] for kind in provider["kinds"]
            )
            rows.append(_row(record, name, ", ".join(kinds), identified=True))
        elif record["basis"] == ProviderBasis.SUGGESTED_ONLY:
            names = " / ".join(provider["name"] for provider in record["suggested"])
            rows.append(_row(record, "Unknown", f"{names} suggested", identified=False))
        else:
            reason = PROVIDER_REASONS[record["basis"]]
            rows.append(_row(record, "Unknown", reason, identified=False))
    return rows


def _control_rows(records: list[dict[str, Any]] | None) -> list[ShareRow] | None:
    """Return one row per record of the summary's ``control``.

    Parameters
    ----------
    records : list of dict or None
        The records.

    Returns
    -------
    list of ShareRow or None
        The rows, or ``None`` if control was not classified.
    """
    if records is None:
        return None
    rows = []
    for record in records:
        networks = dict.fromkeys(
            system["name"] or f"AS{system['asn']}" for system in record["ases"]
        )
        detail = _first(list(networks), limit=2)
        if record["unknown_reason"]:
            reason = CONTROL_REASONS[record["unknown_reason"]]
            reason = f"{reason} ({detail})" if detail else reason
            rows.append(_row(record, "Unknown", reason, identified=False))
            continue
        name = CONTROL_NAMES[record["control"]]
        label = f"{name} ({record['state']})" if record["state"] else name
        rows.append(_row(record, label, detail, identified=True))
    return rows


def _fold(rows: list[ShareRow] | None) -> tuple[ShareRow, ...] | None:
    """Return the rows to show, which add up to the whole page.

    Parameters
    ----------
    rows : list of ShareRow or None
        All the rows.

    Returns
    -------
    tuple of ShareRow or None
        The identified rows with the most bytes, one row that adds up the other identified ones,
        if there are any, and one row for everything unknown, even if it is nothing.
    """
    if rows is None:
        return None
    ranked = _ranked(row for row in rows if row.identified)
    unknown = _ranked(row for row in rows if not row.identified)
    shown, others = ranked[:MAX_SHARES], ranked[MAX_SHARES:]
    if others:
        shown.append(_total(others, rows, f"{len(others)} others", ""))
    reasons = [f"{row.detail}: {count(row.requests, 'request')}" for row in unknown]
    shown.append(_total(unknown, rows, "Unknown", _first(reasons, MAX_REASONS, separator="; ")))
    return tuple(shown)


def _ranked(rows: Iterable[ShareRow]) -> list[ShareRow]:
    """Sort rows by size.

    Parameters
    ----------
    rows : Iterable of ShareRow
        The rows.

    Returns
    -------
    list of ShareRow
        The most bytes first, then the most requests.
    """
    return sorted(rows, key=lambda row: (-row.transfer_bytes, -row.requests))


def _total(part: list[ShareRow], rows: list[ShareRow], name: str, detail: str) -> ShareRow:
    """Add up some rows.

    Parameters
    ----------
    part : list of ShareRow
        The rows to add up.
    rows : list of ShareRow
        All the rows, which hold the totals.
    name : str
        Name of the new row.
    detail : str
        Detail of the new row.

    Returns
    -------
    ShareRow
        A row that names nobody, with shares of the totals of ``rows``.
    """
    requests = sum(row.requests for row in part)
    transfer_bytes = sum(row.transfer_bytes for row in part)
    return ShareRow(
        name=name,
        detail=detail,
        requests=requests,
        transfer_bytes=transfer_bytes,
        request_share=_fraction(requests, sum(row.requests for row in rows)),
        byte_share=_fraction(transfer_bytes, sum(row.transfer_bytes for row in rows)),
        identified=False,
    )


def _fraction(part: int, whole: int) -> float | None:
    """Divide, or return nothing when there is no whole.

    Parameters
    ----------
    part : int
        The part.
    whole : int
        The whole.

    Returns
    -------
    float or None
        ``part / whole``, or ``None`` if ``whole`` is zero.
    """
    return part / whole if whole else None


def _headline(
    rows: list[ShareRow] | None,
    hosts: list[dict[str, Any]],
    *,
    error_page: bool,
    pages: int | None = None,
) -> Headline:
    """Answer who served most of the page, or of the pages of a walk.

    Parameters
    ----------
    rows : list of ShareRow or None
        One row per organization, or ``None`` if they were not looked up.
    hosts : list of dict
        The summary's hosts.
    error_page : bool
        Whether the page is an error page, which the sentence then says.
    pages : int or None, default None
        Pages that a walk loaded, or ``None`` if the page was loaded alone.

    Returns
    -------
    Headline
        The organization, or the AS without one, with the most bytes. If more bytes are
        unattributed than any of them served, the sentence says that first. Without bytes, it
        names who answered the most requests.
    """
    total = sum(host["transfer_bytes"] for host in hosts)
    requests = sum(host["requests"] for host in hosts)
    page = "error page" if error_page else "page"
    everything = f"the {page}'s bytes"
    servers = "the page's servers"
    if pages is not None:
        page = count(pages, "page")
        everything = f"the bytes of {page}"
        servers = f"the servers of {page}"
    if rows is None:
        return Headline("", f"This capture does not say who served the {page}.", "")
    known = _ranked(row for row in rows if row.identified)
    if not total:
        detail = (
            f"{known[0].name} answered {known[0].requests:,} of {count(requests, 'request')}."
            if known
            else ""
        )
        return Headline("", f"Chromium received no bytes for the {page}.", detail)
    unknown = sum(row.transfer_bytes for row in rows if not row.identified)
    if not known or unknown > known[0].transfer_bytes:
        detail = (
            f"The largest known network, {known[0].name}, served {percent(known[0].byte_share)}."
            if known
            else f"The data names no AS for any of {servers}."
        )
        share = percent(unknown / total)
        return Headline("", f"It is not known who served {share} of {everything}.", detail)
    top = known[0]
    most = "most" if top.transfer_bytes * 2 > total else "the largest share"
    return Headline(
        top.name,
        f"served {most} of {everything}: {percent(top.byte_share)}.",
        f"That is {size(top.transfer_bytes)} of {size(total)}, in {top.requests:,} of "
        f"{count(requests, 'request')}. Third parties count too.",
    )


def _facts(
    records: list[dict[str, Any]] | None,
    rows: list[ShareRow] | None,
    hosts: list[dict[str, Any]],
    walk: dict[str, Any] | None = None,
) -> tuple[Fact, ...]:
    """Count pages, hosts, requests, bytes, ASes and organizations.

    Parameters
    ----------
    records : list of dict or None
        The summary's ``organizations``.
    rows : list of ShareRow or None
        Their rows.
    hosts : list of dict
        The summary's hosts.
    walk : dict or None, default None
        The summary's ``walk``, or ``None`` if the page was loaded alone.

    Returns
    -------
    tuple of Fact
        The counts, and the share of the three organizations with the most bytes, where an AS
        without an organization counts as one. ``Pages`` comes first, and only for a walk.
    """
    facts = [Fact("Pages", f"{len(walk['pages']):,}")] if walk else []
    facts += [
        Fact("Hosts", f"{len(hosts):,}"),
        Fact("Requests", f"{sum(host['requests'] for host in hosts):,}"),
        Fact("Failed requests", f"{sum(host['failed_requests'] for host in hosts):,}"),
        Fact("Received", size(sum(host["transfer_bytes"] for host in hosts))),
    ]
    if records is None or rows is None:
        return (*facts, Fact("ASes and organizations", "not looked up"))
    ases = {system["asn"] for record in records for system in record["ases"]}
    organizations = {item["org_id"] for record in records for item in record["organizations"]}
    leaders = _ranked(row for row in rows if row.identified)[:LEADERS]
    return (
        *facts,
        Fact("ASes", f"{len(ases):,}"),
        Fact("Organizations", f"{len(organizations):,}"),
        Fact("Top three's bytes", percent(_total(leaders, rows, "", "").byte_share)),
    )


def _walk_section(walk: dict[str, Any]) -> WalkSection:
    """Gather the pages that a walk loaded, and what it left.

    Parameters
    ----------
    walk : dict
        The summary's ``walk``. One written before ``cdn_cgi`` was a reason has no count for it:
        that version followed those links, so it skipped none.

    Returns
    -------
    WalkSection
        The pages in the order they were loaded, and counts of the rest.
    """
    pages = walk["pages"]
    results = Counter(_page_result(page) for page in pages).most_common()
    shown = [f"{number:,} {name}" for name, number in results]
    if len(shown) > MAX_REASONS:
        rest = sum(number for _, number in results[MAX_REASONS - 1 :])
        others = len(results) - MAX_REASONS + 1
        shown = [*shown[: MAX_REASONS - 1], f"{rest:,} with {others} other results"]
    robots = walk["robots_txt"]
    not_visited = [
        f"{count(walk['not_visited'][reason], 'page')} {text}"
        for reason, text in NOT_VISITED.items()
        if walk["not_visited"][reason]
    ]
    skipped = [
        f"{count(walk['links_skipped'].get(reason, 0), 'link')} {text}"
        for reason, text in SKIPPED.items()
        if walk["links_skipped"].get(reason, 0)
    ]
    return WalkSection(
        origin=walk["origin"] or "",
        max_depth=walk["max_depth"],
        max_pages=walk["max_pages"],
        pause=walk["pause"],
        pages=len(pages),
        results=", ".join(shown),
        stop=STOPS[StopReason(walk["stopped_by"])] if walk["stopped_by"] else "",
        robots=ROBOTS[RobotsOutcome(robots["outcome"])] if robots else "",
        not_visited=", ".join(not_visited),
        skipped=", ".join(skipped),
    )


def _page_result(page: dict[str, Any]) -> str:
    """Name how one page of a walk ended.

    Parameters
    ----------
    page : dict
        One of the walk's ``pages``.

    Returns
    -------
    str
        ``HTTP`` and the status, the error code, or ``no status``.
    """
    if page["error"] is not None:
        return str(page["error"])
    return "no status" if page["status"] is None else f"HTTP {page['status']}"


def _conflicts(hosts: list[dict[str, Any]]) -> Shown[Conflict]:
    """Return the hosts whose evidence names several providers.

    Parameters
    ----------
    hosts : list of dict
        The summary's hosts.

    Returns
    -------
    Shown of Conflict
        One per host and provider, in the order of the hosts.
    """
    conflicts = []
    for host in hosts:
        for record in host["providers"]:
            if not record["conflicting_requests"]:
                continue
            kinds: dict[str, dict[str, None]] = {item["id"]: {} for item in record["suggested"]}
            for evidence in record["evidence"]:
                if evidence["provider"] in kinds:
                    kinds[evidence["provider"]][EVIDENCE_NAMES[evidence["kind"]]] = None
            suggested = [
                f"{item['name']} ({', '.join(kinds[item['id']])})" for item in record["suggested"]
            ]
            conflicts.append(
                Conflict(
                    host=host["host"],
                    address=" / ".join(item["name"] for item in record["providers"]) or "unknown",
                    suggested=_first(suggested, MAX_REASONS),
                    requests=record["conflicting_requests"],
                )
            )
    return _show(conflicts, MAX_ROWS)


def _protocols(hosts: list[dict[str, Any]]) -> tuple[ProtocolRow, ...]:
    """Count the hosts per protocol.

    Parameters
    ----------
    hosts : list of dict
        The summary's hosts.

    Returns
    -------
    tuple of ProtocolRow
        The protocol of each host's first HTTPS response, the most hosts first.
    """
    counts = Counter(_protocol(host) for host in hosts)
    return tuple(
        ProtocolRow("QUIC (HTTP/3)" if name == "QUIC" else name, number, number / len(hosts))
        for name, number in counts.most_common()
    )


def _protocol(host: dict[str, Any]) -> str:
    """Name the protocol of one host.

    Parameters
    ----------
    host : dict
        A host of the summary.

    Returns
    -------
    str
        The protocol that Chromium reported, or why there is none.
    """
    if host["tls"]:
        name: str = host["tls"]["protocol"]
        return name
    return "no TLS reported" if host["requests"] else "no response"


def _host_row(host: dict[str, Any]) -> HostRow:
    """Return the row of one host.

    Parameters
    ----------
    host : dict
        A host of the summary.

    Returns
    -------
    HostRow
        The row.
    """
    addresses = host["addresses"]
    networks = _networks(addresses or ())
    if addresses == [] and host["requests"]:
        networks = "unknown"
    return HostRow(
        name=host["host"],
        network=networks,
        requests=host["requests"],
        failed=host["failed_requests"],
        transfer_bytes=host["transfer_bytes"],
        protocol=_protocol(host),
        issuer=(host["tls"] or {}).get("issuer") or "",
        check=_first(list(dict.fromkeys(_probe_result(item) for item in host["tls_probes"] or ()))),
    )


def _lookup_row(host: dict[str, Any]) -> LookupRow:
    """Return what Hartography's own lookups say about one host.

    Parameters
    ----------
    host : dict
        A host of the summary.

    Returns
    -------
    LookupRow
        The row. It names no resolver and no address.
    """
    return LookupRow(host["host"], _networks(host["lookup_addresses"]))


def _networks(addresses: Iterable[dict[str, Any]]) -> str:
    """Name the ASes and organizations of some addresses.

    Parameters
    ----------
    addresses : Iterable of dict
        Origins of addresses, as in the summary.

    Returns
    -------
    str
        The first distinct one, such as ``"AS64496 Example CDN, Inc."``, and how many more there
        are. ``"unknown"`` stands for an address that no prefix covers, and comes last.
    """
    names = []
    for address in sorted(addresses, key=lambda item: item["origins"] is None):
        if address["asns_without_organization"]:
            names.append(unnamed_label(system["asn"] for system in address["ases"]))
        elif address["origins"] is None:
            names.append("unknown")
        else:
            organizations = " / ".join(item["name"] for item in address["organizations"])
            ases = " / ".join(f"AS{system['asn']}" for system in address["ases"])
            names.append(f"{ases} {organizations}")
    return _first(list(dict.fromkeys(names)))


def _byte_share(part: list[dict[str, Any]], hosts: list[dict[str, Any]]) -> float | None:
    """Return the fraction of the bytes that some hosts served.

    Parameters
    ----------
    part : list of dict
        Some hosts.
    hosts : list of dict
        All the hosts.

    Returns
    -------
    float or None
        The fraction, or ``None`` if no bytes were received.
    """
    return _fraction(
        sum(host["transfer_bytes"] for host in part), sum(host["transfer_bytes"] for host in hosts)
    )


def _probe_valid(probe: dict[str, Any]) -> bool:
    """Say whether a probe found a valid certificate.

    Parameters
    ----------
    probe : dict
        One of a host's ``tls_probes``.

    Returns
    -------
    bool
        True if the probe completed and validation passed.
    """
    return probe["outcome"] == ProbeOutcome.COMPLETED and probe["validation"]["valid"] is True


def _probe_result(probe: dict[str, Any]) -> str:
    """Return the result of one probe in a few words.

    Parameters
    ----------
    probe : dict
        One of a host's ``tls_probes``.

    Returns
    -------
    str
        The days left of a valid certificate, why it was rejected or why it was not checked.
    """
    if probe["outcome"] != ProbeOutcome.COMPLETED:
        return PROBE_FAILURES[probe["outcome"]]
    days = probe["certificate"]["days_until_expiry"]
    if _probe_valid(probe):
        return f"valid, {count(days, 'day')} left"
    failure = probe["validation"]["failure"]
    if failure == ValidationFailure.EXPIRED:
        return f"expired {count(abs(days), 'day')} ago"
    return VALIDATION_FAILURES[failure]


def _dns_section(hosts: list[dict[str, Any]], dns: dict[str, Any]) -> DnsSection:
    """Gather what DNS says about the hosts.

    Parameters
    ----------
    hosts : list of dict
        The summary's hosts.
    dns : dict
        The summary's ``dns``.

    Returns
    -------
    DnsSection
        Zones, aliases and disagreements. They do not say which resolver gave which answer,
        because that can show that the user's resolver filters names.
    """
    looked_up = [host for host in hosts if host["dns"]["results"]]
    zones: dict[str, set[str]] = {}
    members: Counter[str] = Counter()
    aliases = []
    for host in looked_up:
        authorities = [result["authority"] for result in host["dns"]["results"]]
        zone = max(
            (authority["zone"] for authority in authorities if authority["zone"] is not None),
            key=len,
            default=None,
        )
        if zone is not None:
            members[zone] += 1
            for authority in authorities:
                if authority["zone"] == zone:
                    zones.setdefault(zone, set()).update(authority["nameservers"])
        targets = dict.fromkeys(
            result[family]["cname_chain"][-1]["target"]
            for result in host["dns"]["results"]
            for family in ("a", "aaaa")
            if result[family]["cname_chain"]
        )
        if targets:
            aliases.append(Alias(host["host"], _first(list(targets))))
    comparisons = [{host["dns"]["a_differs"], host["dns"]["aaaa_differs"]} for host in looked_up]
    outcomes: Counter[str] = Counter()
    for resolver in dns["resolvers"]:
        outcomes.update(resolver["outcomes"])
    return DnsSection(
        zones=_show(
            (
                Zone(name, _first(sorted(zones[name])), number)
                for name, number in members.most_common()
            ),
            MAX_ROWS,
        ),
        without_zone=len(looked_up) - members.total(),
        aliases=_show(aliases, MAX_ROWS),
        differing=_show(
            (
                host["host"]
                for host, compared in zip(looked_up, comparisons, strict=True)
                if True in compared
            ),
            MAX_ROWS,
        ),
        compared=sum(compared != {None} for compared in comparisons),
        skipped=len(hosts) - len(looked_up),
        lookups=outcomes.total(),
        failed=sum(number for outcome, number in outcomes.items() if outcome not in CONCLUSIVE),
    )


def _tls_section(hosts: list[dict[str, Any]]) -> TlsSection:
    """Gather the results of Hartography's own handshakes.

    Parameters
    ----------
    hosts : list of dict
        The summary's hosts.

    Returns
    -------
    TlsSection
        How many certificates are valid, which one expires first and what is wrong with the
        others.
    """
    probes = [probe for host in hosts for probe in host["tls_probes"]]
    valid = [probe for probe in probes if _probe_valid(probe)]
    soonest = min(valid, key=lambda probe: probe["certificate"]["days_until_expiry"], default=None)
    return TlsSection(
        servers=len(probes),
        valid=len(valid),
        next_server=_server(soonest) if soonest else "",
        next_days=soonest["certificate"]["days_until_expiry"] if soonest else 0,
        problems=_show(
            (
                TlsProblem(_server(probe), _probe_result(probe))
                for probe in probes
                if not _probe_valid(probe)
            ),
            MAX_ROWS,
        ),
    )


def _server(probe: dict[str, Any]) -> str:
    """Name the server of a probe.

    Parameters
    ----------
    probe : dict
        One of a host's ``tls_probes``.

    Returns
    -------
    str
        The host, with the port unless it is 443.
    """
    host: str = probe["host"]
    return host if probe["port"] == 443 else f"{host}:{probe['port']}"

"""Turn a capture into a JSON summary and a terminal table."""

import json
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any

from hartography import __version__
from hartography.as2org import Organization, OrgSource, UpdateCheck
from hartography.capture import CaptureResult
from hartography.control import Control, ControlReport, ControlVerdict, CountrySource, UnknownReason
from hartography.dns import CONCLUSIVE, DnsReport, HostDns, dns_record, sources_record
from hartography.har import HostSummary
from hartography.lookups import LookupAddress, LookupSource
from hartography.providers import ProviderBasis, ProviderReport, ProviderShare
from hartography.routing import (
    AddressOrigin,
    Attribution,
    OrganizationShare,
    RoutingReport,
    attribute,
)
from hartography.tls import ProbeOutcome, TlsProbe, TlsReport
from hartography.walk import (
    FIRST_ERROR_STATUS,
    LinkSkip,
    NotVisited,
    Robots,
    RobotsOutcome,
    StopReason,
    Walk,
    display_url,
)

SCHEMA_VERSION = 4

MAX_OTHER_NAMES = 8
UNSAFE_CATEGORIES = frozenset({"Cc", "Cf", "Cn", "Co", "Cs", "Zl", "Zp"})

UNATTRIBUTED = {
    Attribution.NO_PREFIX: "unknown (no covering prefix)",
    Attribution.NO_ADDRESS: "unknown (no server address)",
}

UNKNOWN_PROVIDER = {
    ProviderBasis.NO_RULE: "unknown (no rule)",
    ProviderBasis.NO_PREFIX: "unknown (no covering prefix)",
    ProviderBasis.NO_ADDRESS: "unknown (no server address)",
}
UNKNOWN_CONTROL = {
    UnknownReason.NO_ADDRESS: "unknown (no server address)",
    UnknownReason.NO_PREFIX: "unknown (no covering prefix)",
    UnknownReason.ORIGIN_ASES_DIFFER: "unknown (origin ASes differ)",
    UnknownReason.SITE_COUNTRY_UNKNOWN: "unknown (site country unknown)",
    UnknownReason.REGISTRATION_COUNTRY_UNKNOWN: "unknown (registration country unknown)",
}
KIND_NAMES = {"cdn": "CDN", "cloud": "cloud"}
STOPS = {
    StopReason.DEPTH: "stopped at the depth limit",
    StopReason.MAX_PAGES: "stopped at the page cap",
    StopReason.TOO_MANY_REQUESTS: "stopped because the site answered 429 Too Many Requests",
}
NOT_VISITED = {
    NotVisited.DEPTH: "beyond the depth",
    NotVisited.MAX_PAGES: "over the page cap",
    NotVisited.STOPPED: "left after the stop",
}
SKIPPED = {
    LinkSkip.OTHER_ORIGIN: "to other sites",
    LinkSkip.ROBOTS_TXT: "disallowed by robots.txt",
    LinkSkip.CDN_CGI: "to Cloudflare's /cdn-cgi/",
    LinkSkip.NOT_HTTP: "not HTTP(S)",
    LinkSkip.FRAGMENT: "to a fragment",
    LinkSkip.DOWNLOAD: "downloads",
    LinkSkip.MALFORMED: "malformed",
}


def build_summary(
    result: CaptureResult,
    hosts: list[HostSummary],
    routing: RoutingReport | None = None,
    dns: DnsReport | None = None,
    tls: TlsReport | None = None,
    providers: ProviderReport | None = None,
    control: ControlReport | None = None,
    lookups: Mapping[str, Sequence[LookupAddress]] | None = None,
) -> dict[str, Any]:
    """Return the JSON-ready summary of one capture.

    Parameters
    ----------
    result : CaptureResult
        What the capture produced.
    hosts : list of HostSummary
        Per-host summary of the HAR.
    routing : RoutingReport or None, default None
        AS numbers and organizations, or ``None`` when they were not looked up.
    dns : DnsReport or None, default None
        DNS of the hosts, or ``None`` when it was not looked up.
    tls : TlsReport or None, default None
        Hartography's own TLS handshakes, or ``None`` when they were not made.
    providers : ProviderReport or None, default None
        CDN or cloud of every request, or ``None`` without ``routing``.
    control : ControlReport or None, default None
        Who controls the network behind every request, or ``None`` without ``routing``.
    lookups : Mapping of str to Sequence of LookupAddress, or None, default None
        Origins of the addresses that DNS and the TLS probes gave for each host, or ``None``
        without ``routing``.

    Returns
    -------
    dict
        ``schema``, tool and browser versions, the URLs, the page's HTTP status, the capture
        time, the HAR file name, the routing datasets, one record per organization, the rules
        for providers and control, the country of the site, one record per provider and per
        control category, the DNS resolvers, how the TLS probes were made and one record per
        host. ``walk`` describes the pages visited, or is ``None`` if links were not followed;
        everything else adds up the requests of every page. Times are ISO 8601 in UTC. Without
        ``routing``, ``dns``, ``tls``, ``providers``, ``control`` or ``lookups``, the fields that
        depend on it are ``None``.
    """
    return {
        "schema": SCHEMA_VERSION,
        "hartography": __version__,
        "browser": f"chromium {result.browser_version}",
        "url": result.url,
        "final_url": result.final_url,
        "page_status": result.page_status,
        "captured_at": result.started_at.isoformat(),
        "har": result.har_path.name,
        "walk": result.walk.to_record() if result.walk else None,
        "routing": routing.sources if routing else None,
        "organizations": [_share_record(share) for share in routing.shares] if routing else None,
        "rules": providers.rules.to_record() if providers else None,
        "site_country": control.site_record() if control else None,
        "providers": providers.to_records() if providers else None,
        "control": control.to_records() if control else None,
        "dns": sources_record(dns) if dns else None,
        "tls_probes": tls.to_record() if tls else None,
        "hosts": [
            _host_record(host, routing, dns, tls, providers, control)
            | {"lookup_addresses": _lookup_records(lookups[host.host]) if lookups else None}
            for host in hosts
        ],
    }


def _share_record(share: OrganizationShare) -> dict[str, Any]:
    """Return one organization's share as a JSON-ready dict.

    Parameters
    ----------
    share : OrganizationShare
        The share to convert.

    Returns
    -------
    dict
        The share's fields.
    """
    record = asdict(share)
    record["attribution"] = share.attribution.value
    record["organizations"] = [asdict(organization) for organization in share.organizations]
    record["ases"] = [asdict(system) for system in share.ases]
    return record


def _origin_record(origin: AddressOrigin) -> dict[str, Any]:
    """Return one address with its origin as a JSON-ready dict.

    Parameters
    ----------
    origin : AddressOrigin
        The origin to convert.

    Returns
    -------
    dict
        The origin's fields.
    """
    record = asdict(origin)
    record["ases"] = [asdict(system) for system in origin.ases]
    record["organizations"] = [asdict(organization) for organization in origin.organizations]
    record["asns_without_organization"] = list(origin.asns_without_organization)
    return record


def _lookup_records(addresses: Iterable[LookupAddress]) -> list[dict[str, Any]]:
    """Return the addresses that DNS and the TLS probes gave for a host as JSON-ready dicts.

    Parameters
    ----------
    addresses : Iterable of LookupAddress
        The addresses to convert.

    Returns
    -------
    list of dict
        The fields of each origin, and ``sources``.
    """
    return [
        _origin_record(address.origin) | {"sources": [source.value for source in address.sources]}
        for address in addresses
    ]


def _host_record(
    host: HostSummary,
    routing: RoutingReport | None,
    dns: DnsReport | None,
    tls: TlsReport | None,
    providers: ProviderReport | None,
    control: ControlReport | None,
) -> dict[str, Any]:
    """Return one host as a JSON-ready dict.

    Parameters
    ----------
    host : HostSummary
        The host to convert.
    routing : RoutingReport or None
        Origins of the host's addresses, or ``None`` when they were not looked up.
    dns : DnsReport or None
        DNS of the hosts, or ``None`` when it was not looked up.
    tls : TlsReport or None
        Hartography's own TLS handshakes, or ``None`` when they were not made.
    providers : ProviderReport or None
        CDN or cloud of every request, or ``None`` when it was not identified.
    control : ControlReport or None
        Who controls the networks, or ``None`` when it was not classified.

    Returns
    -------
    dict
        The host's fields, with TLS validity dates as ISO 8601 strings, ``addresses``: the
        origin of each server address, ``providers`` with their evidence, ``control``, ``dns``:
        what each resolver answered for its name, and ``tls_probes``: Hartography's own
        handshakes, one per port. ``tls`` is what Chromium saw.
    """
    record = asdict(host)
    record["server_ips"] = list(host.server_ips)
    record["addresses"] = (
        [_origin_record(routing.origins[address]) for address in host.server_ips]
        if routing
        else None
    )
    record["providers"] = providers.host_records(host.host) if providers else None
    record["control"] = control.host_records(host.host) if control else None
    record["dns"] = dns_record(dns.hosts[host.host]) if dns else None
    record["tls_probes"] = [probe.to_record() for probe in tls.for_host(host.host)] if tls else None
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


def format_page_status(status: int | None) -> str:
    """Return the HTTP status of the page, with a warning when it is an error.

    Parameters
    ----------
    status : int or None
        HTTP status of the page's document, or ``None`` if Chromium reported none.

    Returns
    -------
    str
        One line with the status. From 400 up, a second line says that the tables describe the
        error page. It gives no cause, because the status does not tell one.
    """
    if status is None:
        return "page status: not reported by Chromium"
    line = f"page status: HTTP {status}"
    if status < FIRST_ERROR_STATUS:
        return line
    return (
        f"{line}\nWARNING: the server returned an error page. The tables below describe that "
        "page, not the site's normal page."
    )


def format_walk(walk: Walk) -> str:
    """Return the pages of a walk, how it ended and what it left, as plain text.

    Parameters
    ----------
    walk : Walk
        The pages that a capture visited.

    Returns
    -------
    str
        One line on the walk, one on ``robots.txt`` if it was asked for, one with the pages and
        links that were left, if any, and a table with columns DEPTH, STATUS, REQUESTS, FAILED,
        BYTES and URL. URLs have no query string; ``?…`` marks one that had it.
    """
    failed = sum(page.error is not None for page in walk.pages)
    note = f" ({failed} did not load)" if failed else ""
    stop = STOPS[walk.stopped_by] if walk.stopped_by else "every page found was visited"
    noun = "page" if len(walk.pages) == 1 else "pages"
    lines = [
        f"walk:    {len(walk.pages)} {noun}{note}, to depth {walk.max_depth}, at most "
        f"{walk.max_pages}, {walk.pause:g} s apart, on {walk.origin or 'no HTTP(S) origin'}; "
        f"{stop}"
    ]
    if walk.robots:
        lines.append(f"robots:  {_robots_line(walk.robots)}")
    left = [
        f"{walk.not_visited[reason]} {text}"
        for reason, text in NOT_VISITED.items()
        if walk.not_visited[reason]
    ]
    skipped = [
        f"{walk.skipped[reason]} {text}" for reason, text in SKIPPED.items() if walk.skipped[reason]
    ]
    if left:
        lines.append(f"pages not visited: {', '.join(left)}")
    if skipped:
        lines.append(f"links skipped: {', '.join(skipped)}")
    header = ("DEPTH", "STATUS", "REQUESTS", "FAILED", "BYTES", "URL")
    rows = []
    for page in walk.pages:
        shown, cut = display_url(page.final_url)
        rows.append(
            (
                str(page.depth),
                page.error or ("-" if page.status is None else str(page.status)),
                str(page.requests),
                str(page.failed_requests),
                str(page.transfer_bytes),
                shown + ("?…" if cut else ""),
            )
        )
    table = _align(header, rows, numeric={"DEPTH", "REQUESTS", "FAILED", "BYTES"})
    return "\n".join(lines) + "\n\n" + table


def _robots_line(robots: Robots) -> str:
    """Say how the walk's ``robots.txt`` was obtained and what it meant.

    Parameters
    ----------
    robots : Robots
        The site's ``robots.txt``.

    Returns
    -------
    str
        The outcome and its effect on the walk.
    """
    answer = f"HTTP {robots.status}" if robots.status is not None else robots.error
    if robots.outcome is RobotsOutcome.PARSED:
        noun = "rule applies" if len(robots.rules) == 1 else "rules apply"
        return f"{answer}, {len(robots.rules)} {noun} to hartography"
    if robots.outcome is RobotsOutcome.UNAVAILABLE:
        return f"{answer}, so every page may be visited"
    return f"{answer}, so no page but the entry page may be visited"


def format_table(
    hosts: list[HostSummary],
    routing: RoutingReport | None = None,
    tls: TlsReport | None = None,
) -> str:
    """Return the hosts as a plain-text table, one row per host.

    Parameters
    ----------
    hosts : list of HostSummary
        Per-host summary of the HAR.
    routing : RoutingReport or None, default None
        AS numbers and organizations, or ``None`` when they were not looked up.
    tls : TlsReport or None, default None
        Hartography's own TLS handshakes, or ``None`` when they were not made.

    Returns
    -------
    str
        Columns HOST, IPS, AS, ORGANIZATION, REQUESTS, FAILED, BYTES, TLS, ISSUER and PROBE,
        separated by two spaces; AS and ORGANIZATION only with ``routing`` and PROBE only with
        ``tls``. A host with several addresses, ASes or organizations shows the first and how
        many more there are, in the order of its addresses. TLS and ISSUER are Chromium's; PROBE
        is the result of Hartography's own handshake.
    """
    origin_header = ("AS", "ORGANIZATION") if routing else ()
    header = ("HOST", "IPS", *origin_header, "REQUESTS", "FAILED", "BYTES", "TLS", "ISSUER")
    header += ("PROBE",) if tls else ()
    rows = [
        (
            host.host,
            _first_cell(host.server_ips),
            *(_origin_cells(host, routing) if routing else ()),
            str(host.requests),
            str(host.failed_requests),
            str(host.transfer_bytes),
            host.tls.protocol if host.tls else "-",
            host.tls.issuer if host.tls and host.tls.issuer else "-",
            *((_probes_cell(tls.for_host(host.host)),) if tls else ()),
        )
        for host in hosts
    ]
    return _align(header, rows, numeric={"REQUESTS", "FAILED", "BYTES"})


def format_shares(shares: list[OrganizationShare]) -> str:
    """Return the share of each organization as a plain-text table.

    Parameters
    ----------
    shares : list of OrganizationShare
        Requests and bytes per organization.

    Returns
    -------
    str
        Columns ORGANIZATION, REGISTERED IN, AS, REQUESTS, REQ %, BYTES and BYTES %, separated
        by two spaces. REGISTERED IN is the country of registration, not where the servers are.
        Organizations that share a name but not an identifier show the identifier too. Below the
        table, one line per organization that Borges made by merging others names those others.
    """
    identifiers: dict[str, set[str]] = {}
    for share in shares:
        for organization in share.organizations:
            identifiers.setdefault(organization.name, set()).add(organization.org_id)
    header = ("ORGANIZATION", "REGISTERED IN", "AS", "REQUESTS", "REQ %", "BYTES", "BYTES %")
    rows = [
        (
            _label(
                share.attribution,
                [
                    organization.name
                    if len(identifiers[organization.name]) == 1
                    else f"{organization.name} [{organization.org_id}]"
                    for organization in share.organizations
                ],
                [system.asn for system in share.ases],
            ),
            " / ".join(
                organization.registration_country or "?" for organization in share.organizations
            )
            or "-",
            _first_cell(
                tuple(
                    f"AS{system.asn} {system.name}" if system.name else f"AS{system.asn}"
                    for system in share.ases
                )
            ),
            str(share.requests),
            _percent(share.request_share),
            str(share.transfer_bytes),
            _percent(share.byte_share),
        )
        for share in shares
    ]
    table = _align(header, rows, numeric=set(header[3:]))
    merged = dict.fromkeys(
        organization
        for share in shares
        for organization in share.organizations
        if organization.other_names
    )
    lines = "\n".join(_merge_line(organization) for organization in merged)
    return f"{table}\n\n{lines}" if lines else table


def _merge_line(organization: Organization) -> str:
    """Name the organizations that Borges merged into one.

    Parameters
    ----------
    organization : Organization
        An organization with ``other_names``.

    Returns
    -------
    str
        The first names and how many more there are.
    """
    names = organization.other_names
    more = f" and {len(names) - MAX_OTHER_NAMES} more" if len(names) > MAX_OTHER_NAMES else ""
    return visible(
        f"Borges merges into {organization.name}: {'; '.join(names[:MAX_OTHER_NAMES])}{more}"
    )


def format_providers(providers: ProviderReport) -> str:
    """Return the share of each provider as a plain-text table.

    Parameters
    ----------
    providers : ProviderReport
        CDN or cloud of every request.

    Returns
    -------
    str
        Columns PROVIDER, KIND, REQUESTS, REQ %, BYTES, BYTES % and ALSO SUGGESTED, separated by
        two spaces. PROVIDER is who the server address belongs to. ALSO SUGGESTED names the other
        providers that names or headers point to, each with its number of requests.
    """
    header = ("PROVIDER", "KIND", "REQUESTS", "REQ %", "BYTES", "BYTES %", "ALSO SUGGESTED")
    rows = [
        (
            _provider_label(share),
            " / ".join(
                ", ".join(KIND_NAMES[kind] for kind in network.provider_kinds)
                for network in share.match.providers
            )
            or "-",
            str(share.traffic.requests),
            _percent(share.traffic.request_share),
            str(share.traffic.transfer_bytes),
            _percent(share.traffic.byte_share),
            ", ".join(f"{network.name} ({count})" for network, count in share.suggestions.items())
            if share.match.providers and share.suggestions
            else "-",
        )
        for share in providers.shares
    ]
    return _align(header, rows, numeric=set(header[2:6]))


def format_control(control: ControlReport) -> str:
    """Return the share of each control category as a plain-text table.

    Parameters
    ----------
    control : ControlReport
        Who controls the network behind every request.

    Returns
    -------
    str
        Columns CONTROL, NETWORKS, REQUESTS, REQ %, BYTES and BYTES %, separated by two spaces.
        NETWORKS shows the first network and how many more there are.
    """
    header = ("CONTROL", "NETWORKS", "REQUESTS", "REQ %", "BYTES", "BYTES %")
    rows = [
        (
            _control_label(share.verdict, control.site.country),
            _first_cell(
                tuple(dict.fromkeys(system.name or f"AS{system.asn}" for system in share.ases))
            ),
            str(share.traffic.requests),
            _percent(share.traffic.request_share),
            str(share.traffic.transfer_bytes),
            _percent(share.traffic.byte_share),
        )
        for share in control.shares
    ]
    return _align(header, rows, numeric=set(header[2:]))


def format_site_country(control: ControlReport) -> str:
    """Return the country that the site serves, and where it comes from, in one line.

    Parameters
    ----------
    control : ControlReport
        Who controls the networks, with the country of the site.

    Returns
    -------
    str
        The country, or why it is unknown and the option that sets it.
    """
    site = control.site
    if site.source is CountrySource.OPTION:
        return f"{site.country}, from --site-country"
    if site.source is CountrySource.CCTLD:
        return f"{site.country}, from the domain .{site.tld}"
    if site.source is CountrySource.GENERIC_CCTLD:
        why = f".{site.tld} is used by sites of any country"
    else:
        why = "the host name does not end in a country-code domain"
    return f"unknown, because {why}; set it with --site-country"


def format_sources(routing: RoutingReport) -> str:
    """Return the routing datasets in one line.

    Parameters
    ----------
    routing : RoutingReport
        The routing results.

    Returns
    -------
    str
        The dates of the prefix-to-AS snapshots, of the AS2Org release and, when it names the
        organizations, of the Borges run, and a note when newer ones could not be looked for.
    """
    prefixes = ", ".join(
        f"{snapshot['family']} {snapshot['date']}" for snapshot in routing.sources["prefix_to_as"]
    )
    release = f"CAIDA AS2Org {routing.sources['as_registration']['date']}"
    chosen = routing.sources["as_to_organization"]
    if chosen["source"] == OrgSource.BORGES:
        release = (
            f"organizations from Borges {chosen['date']}, AS names and countries from {release}"
        )
    failed = UpdateCheck.FAILED in routing.sources["update_check"].values()
    note = " (cached; could not check for newer data)" if failed else ""
    return f"CAIDA prefix-to-AS {prefixes}; {release}{note}"


def format_dns(dns: DnsReport) -> str:
    """Return the DNS of the hosts as a plain-text table, one row per host.

    Parameters
    ----------
    dns : DnsReport
        DNS of the hosts.

    Returns
    -------
    str
        Columns HOST, DNS ZONE, NAMESERVERS, CNAME TO, A and SAME ADDRESSES, separated by two
        spaces. All but the last are the first resolver's answers: CNAME TO is the end of the
        CNAME chain, and DNS ZONE and A show the outcome of the lookup when it found nothing.
        SAME ADDRESSES compares all resolvers: ``no`` when their A or AAAA sets differ, ``-``
        when fewer than two gave an answer to compare.
    """
    header = ("HOST", "DNS ZONE", "NAMESERVERS", "CNAME TO", "A", "SAME ADDRESSES")
    return _align(header, [_dns_cells(host) for host in dns.hosts.values()], numeric=set())


def format_lookups(
    hosts: Iterable[HostSummary], lookups: Mapping[str, Sequence[LookupAddress]]
) -> str:
    """Return the ASes that Hartography's lookups give for the hosts without a server address.

    Parameters
    ----------
    hosts : Iterable of HostSummary
        Per-host summary of the HAR.
    lookups : Mapping of str to Sequence of LookupAddress
        Origins of the addresses that DNS and the TLS probes gave for each host.

    Returns
    -------
    str
        A line that says what the table is, and columns HOST, AS BY DNS and AS BY TLS PROBE,
        separated by two spaces. Addresses that no prefix covers come last in a cell. Empty if
        there is no such host, or no lookup gave an address for it.
    """
    rows = [
        (
            host.host,
            *(
                _first_cell(
                    tuple(
                        dict.fromkeys(
                            _origin_label(address.origin)
                            for address in sorted(
                                lookups[host.host], key=lambda item: item.origin.origins is None
                            )
                            if source in address.sources
                        )
                    )
                )
                for source in (LookupSource.DNS, LookupSource.TLS_PROBE)
            ),
        )
        for host in hosts
        if lookups[host.host] and not host.server_ips
    ]
    if not rows:
        return ""
    return (
        "Chromium reported no server address for these hosts. These ASes come from Hartography's "
        "own lookups and count in no share:\n"
        + _align(("HOST", "AS BY DNS", "AS BY TLS PROBE"), rows, numeric=set())
    )


def format_resolvers(dns: DnsReport) -> str:
    """Return the DNS resolvers in one line.

    Parameters
    ----------
    dns : DnsReport
        DNS of the hosts.

    Returns
    -------
    str
        Name and address of each resolver, and how many of its lookups failed, if any did. No
        data and NXDOMAIN are answers, not failures.
    """
    parts = []
    for resolver in dns.resolvers:
        outcomes = dns.outcomes(resolver)
        failed = sum(count for outcome, count in outcomes.items() if outcome not in CONCLUSIVE)
        label = " ".join(dict.fromkeys((resolver.name, resolver.address)))
        note = f" ({failed} of {outcomes.total()} lookups failed)" if failed else ""
        parts.append(f"{label}{note}")
    return ", ".join(parts)


def format_probes(tls: TlsReport) -> str:
    """Return how the TLS probes were made in one line.

    Parameters
    ----------
    tls : TlsReport
        Hartography's own TLS handshakes.

    Returns
    -------
    str
        How many servers were probed, how many of the probes did not complete, if any, and the
        trust store. A certificate that fails validation is a result, not a failed probe.
    """
    servers = len(tls.probes)
    failed = servers - tls.outcomes()[ProbeOutcome.COMPLETED]
    note = f" ({failed} failed)" if failed else ""
    noun = "server" if servers == 1 else "servers"
    return f"own TLS handshakes with {servers} {noun}{note}; trust store: {tls.trust_store}"


def _probes_cell(probes: list[TlsProbe]) -> str:
    """Return the PROBE column for one host.

    Parameters
    ----------
    probes : list of TlsProbe
        The host's probes, one per port.

    Returns
    -------
    str
        The distinct results: the first one and how many more there are.
    """
    return _first_cell(tuple(dict.fromkeys(_probe_result(probe) for probe in probes)))


def _probe_result(probe: TlsProbe) -> str:
    """Return the result of one probe in a few words.

    Parameters
    ----------
    probe : TlsProbe
        The probe.

    Returns
    -------
    str
        ``"valid, <days>d left"``, why the certificate was rejected, or how the probe ended if
        it has no certificate to judge.
    """
    if probe.validation is not None and probe.validation.failure is not None:
        return probe.validation.failure.value
    if probe.certificate is None:
        return probe.outcome.value
    return f"valid, {probe.certificate.days_until_expiry}d left"


def _dns_cells(host: HostDns) -> tuple[str, ...]:
    """Return the row of one host in the DNS table.

    Parameters
    ----------
    host : HostDns
        DNS of the host.

    Returns
    -------
    tuple of str
        The cells, ``"-"`` where there is nothing to show.
    """
    if not host.results:
        return (host.host, "-", "-", "-", "-", "-")
    first = host.results[0]
    zone = first.authority.zone or first.authority.outcome.value
    alias_of = first.a.cname_chain[-1].target if first.a.cname_chain else "-"
    addresses = _first_cell(first.a.addresses or (first.a.outcome.value,))
    compared = {host.a_differs, host.aaaa_differs} - {None}
    same = "no" if True in compared else "yes" if compared else "-"
    nameservers = _first_cell(first.authority.nameservers)
    return (host.host, zone, nameservers, alias_of, addresses, same)


def _origin_cells(host: HostSummary, routing: RoutingReport) -> tuple[str, str]:
    """Return the AS and ORGANIZATION columns for one host.

    Parameters
    ----------
    host : HostSummary
        The host.
    routing : RoutingReport
        Origins of the host's addresses.

    Returns
    -------
    tuple of str
        Distinct origins, in CAIDA's notation, and distinct organizations.
    """
    origins = [routing.origins[address] for address in host.server_ips]
    return (
        _first_cell(
            tuple(
                dict.fromkeys(
                    f"AS{origin.origins}" if origin.origins else "unknown" for origin in origins
                )
            )
        ),
        _first_cell(
            tuple(
                dict.fromkeys(
                    _label(
                        attribute(origin),
                        [organization.name for organization in origin.organizations],
                        [system.asn for system in origin.ases],
                    )
                    for origin in origins
                )
            )
        ),
    )


def _origin_label(origin: AddressOrigin) -> str:
    """Return the ASes and organizations behind one address.

    Parameters
    ----------
    origin : AddressOrigin
        Origin of the address.

    Returns
    -------
    str
        For example ``"AS64496 Example CDN, Inc."``, or why there is no AS.
    """
    label = _label(
        attribute(origin),
        [organization.name for organization in origin.organizations],
        [system.asn for system in origin.ases],
    )
    named = origin.origins is not None and not origin.asns_without_organization
    ases = " / ".join(f"AS{system.asn}" for system in origin.ases)
    return f"{ases} {label}" if named else label


def unnamed_label(asns: Iterable[int]) -> str:
    """Return the text that stands for ASes whose organization is unknown.

    Parameters
    ----------
    asns : Iterable of int
        The AS numbers. If several originate a prefix, one without an organization is enough
        for the organization to be unknown.

    Returns
    -------
    str
        For example ``"AS64501 (unknown organization)"``.
    """
    return f"{' / '.join(f'AS{asn}' for asn in asns)} (unknown organization)"


def _label(attribution: Attribution, names: list[str], asns: list[int]) -> str:
    """Return the text that stands for an attribution.

    Parameters
    ----------
    attribution : Attribution
        What the traffic is attributed to.
    names : list of str
        Names of the organizations involved.
    asns : list of int
        The ASes involved.

    Returns
    -------
    str
        The names joined with ``" / "``, the AS numbers if the organization is unknown, or why
        there is no AS.
    """
    if attribution is Attribution.UNKNOWN_ORGANIZATION:
        return unnamed_label(asns)
    return UNATTRIBUTED.get(attribution) or " / ".join(names)


def _provider_label(share: ProviderShare) -> str:
    """Return the PROVIDER column for one share.

    Parameters
    ----------
    share : ProviderShare
        The share.

    Returns
    -------
    str
        The providers that own the address, or ``unknown`` with the reason or the suggestions.
    """
    if share.match.providers:
        return " / ".join(network.name for network in share.match.providers)
    if share.match.basis is ProviderBasis.SUGGESTED_ONLY:
        names = " / ".join(network.name for network in share.match.suggested)
        return f"unknown (suggested: {names})"
    return UNKNOWN_PROVIDER[share.match.basis]


def _control_label(verdict: ControlVerdict, country: str | None) -> str:
    """Return the CONTROL column for one category.

    Parameters
    ----------
    verdict : ControlVerdict
        The category.
    country : str or None
        The country that the site serves.

    Returns
    -------
    str
        The category, with the country for state and local networks and the reason for unknown.
    """
    if verdict.reason:
        return UNKNOWN_CONTROL[verdict.reason]
    if verdict.control is Control.STATE:
        return f"state ({verdict.state})"
    if verdict.control is Control.LOCAL:
        return f"local ({country})"
    if verdict.control is Control.FOREIGN_NOT_CLASSIFIED:
        return "foreign, not classified"
    return verdict.control.value


def _percent(share: float | None) -> str:
    """Return a fraction as a percentage with one decimal.

    Parameters
    ----------
    share : float or None
        Fraction between 0 and 1, or ``None`` when it is undefined.

    Returns
    -------
    str
        For example ``"38.2"``, or ``"-"`` for ``None``.
    """
    return "-" if share is None else f"{100 * share:.1f}"


def visible(text: str) -> str:
    r"""Write invisible and direction-changing characters as their code points.

    They could hide text, reorder it, control the terminal or, for lone surrogates, make a file
    impossible to write. Escaping HTML does not touch them.

    Parameters
    ----------
    text : str
        Untrusted text.

    Returns
    -------
    str
        The text with, for example, ``\u202e`` spelled out.
    """
    return "".join(
        f"\\u{ord(character):04x}"
        if unicodedata.category(character) in UNSAFE_CATEGORIES
        else character
        for character in text
    )


def _align(header: tuple[str, ...], rows: Sequence[tuple[str, ...]], numeric: set[str]) -> str:
    """Lay out a table with columns padded to their widest cell.

    Parameters
    ----------
    header : tuple of str
        Column names.
    rows : Sequence of tuple of str
        Cells, one tuple per row.
    numeric : set of str
        Names of the columns to align to the right.

    Returns
    -------
    str
        One line per row, columns separated by two spaces. Cells are written with
        :func:`visible`.
    """
    lines = [header, *(tuple(visible(cell) for cell in row) for row in rows)]
    widths = [max(len(line[column]) for line in lines) for column in range(len(header))]
    return "\n".join(
        "  ".join(
            cell.rjust(width) if name in numeric else cell.ljust(width)
            for cell, width, name in zip(line, widths, header, strict=True)
        ).rstrip()
        for line in lines
    )


def _first_cell(values: tuple[str, ...]) -> str:
    """Return a cell for a list of values.

    Parameters
    ----------
    values : tuple of str
        The values, in order.

    Returns
    -------
    str
        ``"-"`` for none, the value for one, ``"<first> +N"`` for more.
    """
    if not values:
        return "-"
    return values[0] if len(values) == 1 else f"{values[0]} +{len(values) - 1}"

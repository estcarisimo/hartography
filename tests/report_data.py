"""Synthetic captures for report tests, summarized by the same code as real ones.

Addresses, AS numbers and host names come from the ranges that RFC 5737, RFC 3849, RFC 5398 and
RFC 2606 reserve for documentation and tests, and the organizations are invented.
"""

import gzip
import json
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from originet import Table
from routing_data import write_pfx2as
from rules_data import synthetic_rules

from hartography.as2org import parse_release
from hartography.capture import CaptureResult
from hartography.control import classify_control, site_country
from hartography.dns import (
    AddressLookup,
    CnameRecord,
    DnsReport,
    HostDns,
    Outcome,
    Resolver,
    ResolverResult,
    ZoneLookup,
)
from hartography.har import summarize
from hartography.lookups import locate_lookups
from hartography.providers import identify_providers
from hartography.routing import RoutingData
from hartography.summary import build_summary
from hartography.tls import (
    ProbedCertificate,
    ProbeOutcome,
    ProbeTarget,
    ProbeValidation,
    TlsProbe,
    TlsReport,
    ValidationFailure,
)
from hartography.walk import (
    LinkSkip,
    NotVisited,
    PageVisit,
    Robots,
    RobotsOutcome,
    Rule,
    StopReason,
    Walk,
)

STARTED = datetime(2026, 12, 17, 17, 30, tzinfo=UTC)
SYSTEM_ADDRESS = "198.18.7.53"
GIVEN_ADDRESS = "198.18.9.9"
RESOLVERS = (
    Resolver("system", SYSTEM_ADDRESS),
    Resolver("quad9", "9.9.9.9"),
    Resolver(GIVEN_ADDRESS, GIVEN_ADDRESS),
)
NETWORKS: tuple[tuple[str, int, int, str | None, str], ...] = (
    ("192.0.2.0", 25, 64496, "Example CDN, Inc.", "US"),
    ("192.0.2.128", 25, 64510, "Example Cloud Ltd.", "GB"),
    ("198.51.100.0", 25, 64497, "Example State Network", "AR"),
    ("198.51.100.128", 25, 64498, "Example Hosting S.A.", "AR"),
    ("203.0.113.0", 25, 64499, "Organización de Ejemplo", "CL"),
    ("203.0.113.128", 26, 64501, None, "BR"),
)
MORE_NETWORKS = tuple(
    (f"2001:db8:{index:x}::", 48, 65536 + index, f"Example Network {index}", "US")
    for index in range(16)
) + (
    ("2001:db8:20::", 48, 64502, "Example Web LLC", "US"),
    ("2001:db8:21::", 48, 64503, "Example Web LLC", "US"),
)


@dataclass(frozen=True)
class Server:
    """One host of a synthetic page, with what it sends and what DNS and TLS say about it."""

    host: str
    address: str | None
    sizes: Sequence[int] = (1000,)
    answers: tuple[str, ...] = ("203.0.113.200",)
    failed: int = 0
    headers: Mapping[str, str] = field(default_factory=dict)
    protocol: str | None = "TLS 1.3"
    issuer: str = "Example CA R1"
    cname: str | None = None
    zone: str | None = "example.test"
    nameservers: tuple[str, ...] = ("ns1.example.test", "ns2.example.test")
    differs: bool = False
    days: int = 60
    failure: ValidationFailure | None = None
    outcome: ProbeOutcome = ProbeOutcome.COMPLETED


ORDINARY = (
    Server("www.example.test", "198.51.100.10", (48_200, 61_000, 9_800), days=41),
    Server(
        "cdn.example.test",
        "192.0.2.10",
        (412_000, 230_500, 88_000, 15_300),
        headers={"server": "ExCloud storage"},
        cname="www-example.excdn.test",
        protocol="QUIC",
        issuer="Example CA E5",
        differs=True,
    ),
    Server("img.example.test", "192.0.2.11", (301_000, 122_400), cname="img-example.excdn.test"),
    Server(
        "fonts.letras.test",
        "192.0.2.140",
        (64_000, 31_500),
        zone="letras.test",
        nameservers=("dns1.excloud.test", "dns2.excloud.test", "dns3.excloud.test"),
        days=12,
    ),
    Server(
        "stats.medidor.test",
        "203.0.113.20",
        (5_400,),
        zone="medidor.test",
        nameservers=("ns1.medidor.test",),
        failure=ValidationFailure.EXPIRED,
        days=-3,
    ),
    Server("pixel.medidor.test", None, (43,), failed=2, zone="medidor.test", nameservers=()),
)


TYPICAL = (
    Server(
        "www.libraries.example.test",
        "192.0.2.10",
        (640_000, *(700,) * 49),
        zone="libraries.example.test",
        nameservers=("primary1.ns.excdn.test", "other.ns.excdn.test"),
        days=77,
    ),
    Server(
        "www.examplelabels.test",
        "2001:db8:20::10",
        (291_000, 900),
        zone="examplelabels.test",
        nameservers=tuple(f"ns{index}.example-web.test" for index in range(1, 5)),
    ),
    Server(
        "images.talkbox99.test",
        "198.51.100.140",
        (410_000, *(1_500,) * 3),
        headers={"server": "ExCloud storage", "x-excdn": "hit"},
        cname="talkbox99-files.excdn.test",
        zone="talkbox99.test",
        nameservers=("names1.exampleshost.test", "names2.exampleshost.test"),
        differs=True,
    ),
    Server(
        "media.webletters.test",
        "2001:db8:20::11",
        (52_000, 31_000, 700),
        failed=1,
        protocol="QUIC",
        zone="webletters.test",
        nameservers=tuple(f"ns{index}.example-web.test" for index in range(1, 5)),
        differs=True,
    ),
    Server(
        "files.examplecdn.test",
        "192.0.2.11",
        (66_000, 4_000, 2_500),
        protocol="QUIC",
        zone="files.examplecdn.test",
        nameservers=("first.ns.excdn.test", "next.ns.excdn.test"),
        days=44,
    ),
    Server(
        "style.exampleforms.test",
        "2001:db8:20::12",
        (1_900,) * 5,
        zone="exampleforms.test",
        nameservers=tuple(f"ns{index}.example-web.test" for index in range(1, 5)),
        differs=True,
    ),
    Server(
        "go.talkbox99.test",
        "2001:db8:21::10",
        (1_500, 1_250),
        issuer="Example Certificates for Ordinary Websites G12",
        zone="talkbox99.test",
        nameservers=("names1.exampleshost.test", "names2.exampleshost.test"),
        days=205,
    ),
    Server(
        "www.examplecount.test",
        "2001:db8:20::13",
        (730,),
        cname="www-one.examplecount.test",
        zone="examplecount.test",
        nameservers=tuple(f"ns{index}.example-web.test" for index in range(1, 5)),
        differs=True,
    ),
    Server(
        "banners.examplebanners.test",
        "2001:db8:20::14",
        (0, 0),
        protocol="QUIC",
        zone="examplebanners.test",
        nameservers=tuple(f"ns{index}.example-web.test" for index in range(1, 5)),
    ),
    Server(
        "archive.webobjects.test",
        None,
        (),
        failed=1,
        protocol=None,
        zone="webobjects.test",
        nameservers=tuple(f"ns{index}.example-web.test" for index in range(1, 5)),
        differs=True,
    ),
)


def many_servers(number: int = 48) -> tuple[Server, ...]:
    """Return a page with many hosts, networks, zones, CNAMEs and bad certificates."""
    failures = (None, ValidationFailure.EXPIRED, ValidationFailure.SELF_SIGNED)
    return (
        Server("www.example.test", "198.51.100.10", (500,)),
        *(
            Server(
                f"h{index}.site{index % 12}.test",
                f"2001:db8:{index % 16:x}::{index + 1:x}",
                (100_000 - 1_500 * index, 2_000),
                headers={"x-excdn": "hit"},
                cname=f"h{index}.excloud.test",
                zone=f"site{index % 12}.test",
                nameservers=tuple(f"ns{name}.site{index % 12}.test" for name in range(4)),
                differs=index % 3 == 0,
                failure=failures[index % 3],
                days=-4 if index % 3 == 1 else 30 + index,
            )
            for index in range(number)
        ),
    )


def synthetic_walk(pages: int = 7, site: str = "https://www.example.test") -> Walk:
    """Return a walk of ``pages`` pages of ``site``, with one 404 and one page that failed."""
    visits = [
        PageVisit(
            url=f"{site}/" if index == 0 else f"{site}/section-{index}/page?id={index}",
            final_url=f"{site}/" if index == 0 else f"{site}/section-{index}/page?id={index}",
            depth=0 if index == 0 else 1 + (index > 3),
            status=None if index == 2 else 404 if index == 3 else 200,
            error="ERR_CONNECTION_RESET" if index == 2 else None,
            links=None if index == 2 else 12,
            requests=20,
            failed_requests=0,
            transfer_bytes=10_000 * (index + 1),
        )
        for index in range(pages)
    ]
    return Walk(
        max_depth=2,
        max_pages=10,
        pause=5.0,
        origin=site,
        robots=Robots(
            f"{site}/robots.txt",
            RobotsOutcome.PARSED,
            200,
            None,
            (Rule(allow=False, pattern="/private"),),
        ),
        pages=tuple(visits),
        stopped_by=StopReason.MAX_PAGES if pages >= 10 else StopReason.DEPTH,
        not_visited=Counter({NotVisited.DEPTH: 14, NotVisited.MAX_PAGES: 3 if pages >= 10 else 0}),
        skipped=Counter({LinkSkip.OTHER_ORIGIN: 31, LinkSkip.ROBOTS_TXT: 2, LinkSkip.FRAGMENT: 4}),
    )


def make_summary(
    directory: Path,
    servers: Sequence[Server] = ORDINARY,
    *,
    page_status: int | None = 200,
    url: str = "https://www.example.test/",
    final_url: str | None = None,
    routing: bool = True,
    dns: bool = True,
    tls: bool = True,
    country: str | None = "AR",
    walk: Walk | None = None,
) -> dict[str, Any]:
    """Summarize a capture of ``servers`` as ``hartography capture`` does."""
    entries = [entry for server in servers for entry in _entries(server)]
    rules = synthetic_rules()
    hosts = summarize(entries)
    data = _routing_data(directory) if routing else None
    origins = data.report(entries) if data else None
    names = _dns_report(servers) if dns else None
    handshakes = _tls_report(servers) if tls else None
    summary = build_summary(
        CaptureResult(
            url=url,
            final_url=final_url or url,
            page_status=page_status,
            browser_version="160.0.8195.19",
            started_at=STARTED,
            har_path=directory / "www.example.test.har",
            walk=walk,
        ),
        hosts,
        origins,
        names,
        handshakes,
        identify_providers(entries, origins, names, rules) if origins else None,
        classify_control(
            entries, origins, site_country("www.example.test", rules, chosen=country), rules
        )
        if origins
        else None,
        locate_lookups(data, [host.host for host in hosts], names, handshakes) if data else None,
    )
    document: dict[str, Any] = json.loads(json.dumps(summary))
    if routing:
        for snapshot in document["routing"]["prefix_to_as"]:
            snapshot["date"] = "2026-12-15"
    return document


def _entries(server: Server) -> list[dict[str, Any]]:
    """Return the HAR entries of one server."""
    scheme = "https" if server.protocol else "http"
    request = {"url": f"{scheme}://{server.host}/"}
    details = {"protocol": server.protocol, "issuer": server.issuer, "subjectName": server.host}
    return [
        {
            "request": request,
            "response": {
                "status": 200,
                "_transferSize": size,
                "headers": [
                    {"name": name, "value": value} for name, value in server.headers.items()
                ],
            },
            **({"serverIPAddress": server.address} if server.address else {}),
            **({"_securityDetails": details} if server.protocol else {}),
        }
        for size in server.sizes
    ] + [{"request": request, "response": {"status": -1}}] * server.failed


def _routing_data(directory: Path) -> RoutingData:
    """Build routing data for the synthetic networks."""
    networks = (*NETWORKS, *MORE_NETWORKS)
    tables = [
        write_pfx2as(
            directory / f"v{family}.pfx2as.gz",
            tuple(
                (prefix, length, str(asn))
                for prefix, length, asn, _, _ in networks
                if (":" in prefix) == (family == 6)
            ),
        )
        for family in (4, 6)
    ]
    records: list[dict[str, str]] = []
    for _, _, asn, name, country in networks:
        organization = {"organizationId": f"ORG-{asn}", "source": "TEST", "country": country}
        records.append({**organization, "type": "Organization", **({"name": name} if name else {})})
        records.append(
            {
                "asn": str(asn),
                "organizationId": f"ORG-{asn}",
                "source": "TEST",
                "type": "ASN",
                "name": f"EXAMPLE-{asn}",
            }
        )
    lines = "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records)
    release = parse_release(
        gzip.compress(lines.encode("utf-8")), date(2026, 12, 1), source="synthetic"
    )
    return RoutingData(Table.from_files(ipv4=tables[0], ipv6=tables[1]), release)


def _dns_report(servers: Sequence[Server]) -> DnsReport:
    """Give every resolver the same answer about each server."""
    hosts = {}
    for server in servers:
        chain = (CnameRecord(server.host, server.cname, 60),) if server.cname else ()
        address = AddressLookup(
            Outcome.ANSWER,
            chain,
            (server.address,) if server.address else server.answers,
            60,
            STARTED,
            None,
        )
        missing = AddressLookup(Outcome.NO_DATA, chain, (), None, STARTED, None)
        zone = ZoneLookup(
            Outcome.ANSWER if server.zone else Outcome.SERVFAIL,
            server.zone,
            server.nameservers,
            3600 if server.zone else None,
            STARTED,
            None,
        )
        hosts[server.host] = HostDns(
            server.host,
            None,
            tuple(ResolverResult(resolver, address, missing, zone) for resolver in RESOLVERS),
            a_differs=server.differs,
            aaaa_differs=None,
        )
    return DnsReport(RESOLVERS, 3.0, hosts)


def _tls_report(servers: Sequence[Server]) -> TlsReport:
    """Probe every HTTPS server on paper."""
    probes: dict[ProbeTarget, TlsProbe] = {}
    for server in servers:
        if not server.protocol:
            continue
        completed = server.outcome is ProbeOutcome.COMPLETED
        certificate = ProbedCertificate(
            subject=server.host,
            issuer=server.issuer,
            issuer_organization="Example CA",
            valid_from=STARTED - timedelta(days=30),
            valid_to=STARTED + timedelta(days=server.days),
            days_until_expiry=server.days,
            san_count=1,
        )
        probes[ProbeTarget("probe.test", len(probes) + 1)] = TlsProbe(
            host=server.host,
            port=443,
            ip=server.address,
            outcome=server.outcome,
            detail=None,
            protocol="TLS 1.3" if completed else None,
            accepts_tls_1_2=None,
            accepts_tls_1_3=completed or None,
            tls_1_2_detail=None,
            certificate=certificate if completed else None,
            validation=ProbeValidation(server.failure is None, server.failure, None)
            if completed
            else None,
        )
    return _PaperReport("synthetic store", 5.0, STARTED, probes)


class _PaperReport(TlsReport):
    """Probes found by the host they describe, so that a host name can be anything."""

    def for_host(self, host: str) -> list[TlsProbe]:
        """Return the probes of one host."""
        return [probe for probe in self.probes.values() if probe.host == host]

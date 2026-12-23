import json
import re
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from report_data import synthetic_walk
from routing_data import synthetic_routing
from rules_data import synthetic_rules

from hartography import __version__
from hartography.as2org import Organization
from hartography.capture import CaptureResult
from hartography.control import CountrySource, SiteCountry, classify_control
from hartography.dns import (
    AddressLookup,
    CnameRecord,
    DnsReport,
    HostDns,
    Outcome,
    Resolver,
    ResolverResult,
    SkipReason,
    ZoneLookup,
)
from hartography.har import HostSummary, TlsDetails
from hartography.lookups import LookupAddress, LookupSource
from hartography.providers import identify_providers
from hartography.routing import (
    AddressOrigin,
    Attribution,
    AutonomousSystem,
    OrganizationShare,
    RoutingReport,
)
from hartography.summary import (
    build_summary,
    format_control,
    format_dns,
    format_lookups,
    format_probes,
    format_providers,
    format_resolvers,
    format_shares,
    format_site_country,
    format_sources,
    format_table,
    format_walk,
    write_summary,
)
from hartography.tls import (
    ProbedCertificate,
    ProbeOutcome,
    ProbeTarget,
    ProbeValidation,
    TlsProbe,
    TlsReport,
    ValidationFailure,
)
from hartography.walk import LinkSkip, Robots, RobotsOutcome

TLS = TlsDetails(
    protocol="TLS 1.3",
    subject="www.example.test",
    issuer="Example Test CA",
    valid_from=datetime(2026, 1, 1, tzinfo=UTC),
    valid_to=datetime(2026, 4, 1, tzinfo=UTC),
)
HOSTS = [
    HostSummary("cdn.example.test", 2, 0, 7500, ("198.51.100.7", "2001:db8::7"), None),
    HostSummary("www.example.test", 3, 1, 1500, ("192.0.2.10",), TLS),
    HostSummary("plain.example.test", 1, 0, 43, (), None),
    HostSummary("ads.example.test", 0, 4, 0, (), None),
]
RESULT = CaptureResult(
    url="https://www.example.test/",
    final_url="https://www.example.test/home",
    page_status=200,
    browser_version="160.0.8195.19",
    started_at=datetime(2026, 12, 16, 21, 0, tzinfo=UTC),
    har_path=Path("/out/www.example.test.har"),
)


@pytest.mark.behaviour
def test_build_summary() -> None:
    summary = build_summary(RESULT, HOSTS)
    assert {key: summary[key] for key in summary if key != "hosts"} == {
        "schema": 4,
        "hartography": __version__,
        "browser": "chromium 160.0.8195.19",
        "url": "https://www.example.test/",
        "final_url": "https://www.example.test/home",
        "page_status": 200,
        "captured_at": "2026-12-16T21:00:00+00:00",
        "har": "www.example.test.har",
        "walk": None,
        "routing": None,
        "organizations": None,
        "rules": None,
        "site_country": None,
        "providers": None,
        "control": None,
        "dns": None,
        "tls_probes": None,
    }
    assert summary["hosts"][0] == {
        "host": "cdn.example.test",
        "requests": 2,
        "failed_requests": 0,
        "transfer_bytes": 7500,
        "server_ips": ["198.51.100.7", "2001:db8::7"],
        "tls": None,
        "addresses": None,
        "providers": None,
        "control": None,
        "dns": None,
        "tls_probes": None,
        "lookup_addresses": None,
    }
    assert summary["hosts"][1]["tls"] == {
        "protocol": "TLS 1.3",
        "subject": "www.example.test",
        "issuer": "Example Test CA",
        "valid_from": "2026-01-01T00:00:00+00:00",
        "valid_to": "2026-04-01T00:00:00+00:00",
    }


@pytest.mark.behaviour
def test_write_summary_round_trips_as_json(tmp_path: Path) -> None:
    path = tmp_path / "s.json"
    write_summary(build_summary(RESULT, HOSTS), path)
    text = path.read_text()
    assert text.endswith("}\n")
    assert '"host": "www.example.test"' in text


@pytest.mark.behaviour
def test_format_table() -> None:
    assert format_table(HOSTS).splitlines() == [
        "HOST                IPS              REQUESTS  FAILED  BYTES  TLS      ISSUER",
        "cdn.example.test    198.51.100.7 +1         2       0   7500  -        -",
        "www.example.test    192.0.2.10              3       1   1500  TLS 1.3  Example Test CA",
        "plain.example.test  -                       1       0     43  -        -",
        "ads.example.test    -                       0       4      0  -        -",
    ]


@pytest.mark.behaviour
def test_build_summary_keeps_missing_tls_fields_as_null() -> None:
    partial = TlsDetails("QUIC", None, None, None, None)
    host = HostSummary("h3.example.test", 1, 0, 10, ("192.0.2.1",), partial)
    (record,) = build_summary(RESULT, [host])["hosts"]
    assert record["tls"] == {
        "protocol": "QUIC",
        "subject": None,
        "issuer": None,
        "valid_from": None,
        "valid_to": None,
    }
    assert format_table([host]).splitlines()[1].endswith("QUIC  -")


ROUTED_HOSTS = [
    HostSummary("www.example.test", 3, 0, 900, ("192.0.2.10", "192.0.2.200"), TLS),
    HostSummary("moas.example.test", 1, 0, 100, ("203.0.113.5",), None),
    HostSummary("local.example.test", 1, 0, 0, ("127.0.0.1",), None),
    HostSummary("ads.example.test", 0, 1, 0, (), None),
]


def _entry(host: str, ip: str, size: int) -> dict[str, object]:
    return {
        "request": {"url": f"https://{host}/"},
        "response": {"status": 200, "_transferSize": size},
        "serverIPAddress": ip,
    }


@pytest.fixture
def routed(tmp_path: Path) -> RoutingReport:
    return synthetic_routing(tmp_path).report(
        [
            _entry("www.example.test", "192.0.2.10", 500),
            _entry("www.example.test", "192.0.2.10", 100),
            _entry("www.example.test", "192.0.2.200", 300),
            _entry("moas.example.test", "203.0.113.5", 100),
            _entry("local.example.test", "127.0.0.1", 0),
        ]
    )


@pytest.mark.behaviour
def test_build_summary_with_routing(routed: RoutingReport) -> None:
    summary = build_summary(RESULT, ROUTED_HOSTS, routed)
    assert summary["routing"] == routed.sources
    assert summary["organizations"][0] == {
        "attribution": "organization",
        "organizations": [
            {
                "org_id": "EXCDN-TEST",
                "name": "Example CDN, Inc.",
                "registration_country": "US",
                "other_names": (),
            }
        ],
        "ases": [{"asn": 64496, "name": "EXAMPLE-CDN"}],
        "requests": 2,
        "transfer_bytes": 600,
        "request_share": 0.4,
        "byte_share": 0.6,
    }
    www, moas, local, ads = (host["addresses"] for host in summary["hosts"])
    assert [(record["address"], record["ases"]) for record in www] == [
        ("192.0.2.10", [{"asn": 64496, "name": "EXAMPLE-CDN"}]),
        ("192.0.2.200", [{"asn": 64497, "name": None}]),
    ]
    assert moas == [
        {
            "address": "203.0.113.5",
            "prefix": "203.0.113.0/25",
            "origins": "64496_64500",
            "ases": [{"asn": 64496, "name": "EXAMPLE-CDN"}, {"asn": 64500, "name": None}],
            "organizations": [
                {
                    "org_id": "EXCDN-TEST",
                    "name": "Example CDN, Inc.",
                    "registration_country": "US",
                    "other_names": (),
                },
                {
                    "org_id": "EXHOST-TEST",
                    "name": "Example Hosting S.A.",
                    "registration_country": "AR",
                    "other_names": (),
                },
            ],
            "asns_without_organization": [],
        }
    ]
    assert (local[0]["prefix"], local[0]["ases"]) == (None, [])
    assert ads == []


@pytest.mark.behaviour
def test_format_table_with_routing(routed: RoutingReport) -> None:
    rows = [line.split("  ") for line in format_table(ROUTED_HOSTS, routed).splitlines()]
    cells = [[cell.strip() for cell in row if cell.strip()][:4] for row in rows]
    assert cells == [
        ["HOST", "IPS", "AS", "ORGANIZATION"],
        ["www.example.test", "192.0.2.10 +1", "AS64496 +1", "Example CDN, Inc. +1"],
        [
            "moas.example.test",
            "203.0.113.5",
            "AS64496_64500",
            "Example CDN, Inc. / Example Hosting S.A.",
        ],
        ["local.example.test", "127.0.0.1", "unknown", "unknown (no covering prefix)"],
        ["ads.example.test", "-", "-", "-"],
    ]


@pytest.mark.behaviour
def test_format_shares(routed: RoutingReport) -> None:
    rows = [
        [cell.strip() for cell in line.split("  ") if cell.strip()]
        for line in format_shares(routed.shares).splitlines()
    ]
    both = "Example CDN, Inc. / Example Hosting S.A."
    assert rows == [
        ["ORGANIZATION", "REGISTERED IN", "AS", "REQUESTS", "REQ %", "BYTES", "BYTES %"],
        ["Example CDN, Inc.", "US", "AS64496 EXAMPLE-CDN", "2", "40.0", "600", "60.0"],
        ["Example Hosting S.A.", "AR", "AS64497", "1", "20.0", "300", "30.0"],
        [both, "US / AR", "AS64496 EXAMPLE-CDN +1", "1", "20.0", "100", "10.0"],
        ["unknown (no covering prefix)", "-", "-", "1", "20.0", "0", "0.0"],
    ]


@pytest.mark.behaviour
def test_format_shares_tells_organizations_with_one_name_apart() -> None:
    shares = [
        OrganizationShare(
            Attribution.ORGANIZATION,
            (Organization(org_id, name, None),),
            (AutonomousSystem(asn, None),),
            1,
            10,
            1 / 3,
            1 / 3,
        )
        for org_id, name, asn in (("A-1", "Twin", 64496), ("A-2", "Twin", 64497), ("B", "B", 64498))
    ]
    names = [line.split("  ")[0] for line in format_shares(shares).splitlines()[1:]]
    assert names == ["Twin [A-1]", "Twin [A-2]", "B"]


@pytest.mark.behaviour
def test_format_shares_without_bytes(tmp_path: Path) -> None:
    report = synthetic_routing(tmp_path).report([_entry("a.test", "192.0.2.1", 0)])
    assert format_shares(report.shares).splitlines()[1].split()[-3:] == ["100.0", "0", "-"]


@pytest.mark.behaviour
@pytest.mark.parametrize(
    ("check", "note"),
    [("ok", ""), ("failed", " (cached; could not check for newer data)")],
)
def test_format_sources(check: str, note: str) -> None:
    report = RoutingReport(
        sources={
            "prefix_to_as": [
                {"family": "ipv4", "date": "2026-12-15"},
                {"family": "ipv6", "date": "2026-12-14"},
            ],
            "as_to_organization": {"source": "as2org", "date": "2026-12-01"},
            "as_registration": {"source": "as2org", "date": "2026-12-01"},
            "update_check": {"prefix_to_as": "ok", "as_to_organization": check},
        },
        origins={},
        shares=[],
        as_organizations={},
    )
    assert format_sources(report) == (
        "CAIDA prefix-to-AS ipv4 2026-12-15, ipv6 2026-12-14; CAIDA AS2Org 2026-12-01" + note
    )


@pytest.mark.behaviour
def test_format_shares_names_what_borges_merged() -> None:
    names = tuple(f"Example {index}" for index in range(10))
    shares = [
        OrganizationShare(Attribution.ORGANIZATION, (organization,), (), 1, size, 0.5, size / 100)
        for organization, size in (
            (Organization("org_A", "Example A", None, names), 60),
            (Organization("org_B", "Example B", None, names[:2]), 30),
            (Organization("org_C", "Example C", None), 10),
        )
    ]
    assert format_shares(shares).splitlines()[4:] == [
        "",
        f"Borges merges into Example A: {'; '.join(names[:8])} and 2 more",
        "Borges merges into Example B: Example 0; Example 1",
    ]


LOCAL = Resolver("local", "192.0.2.53")
OTHER = Resolver("192.0.2.54", "192.0.2.54")


def _addresses(outcome: Outcome, *chain: CnameRecord) -> AddressLookup:
    addresses = ("192.0.2.1", "192.0.2.2") if outcome is Outcome.ANSWER else ()
    return AddressLookup(outcome, chain, addresses, None, RESULT.started_at, None)


def _result(
    resolver: Resolver, a: AddressLookup, outcome: Outcome, zone: str | None, *nameservers: str
) -> ResolverResult:
    authority = ZoneLookup(outcome, zone, nameservers, None, RESULT.started_at, None)
    return ResolverResult(resolver, a, _addresses(Outcome.NO_DATA), authority)


@pytest.fixture
def dns_report() -> DnsReport:
    chain = (CnameRecord("cdn.test", "b.test", 60), CnameRecord("b.test", "edge.test", 60))
    failed = _result(LOCAL, _addresses(Outcome.TIMEOUT), Outcome.SERVFAIL, None)
    hosts = [
        HostDns(
            "cdn.test",
            None,
            (
                _result(
                    LOCAL, _addresses(Outcome.ANSWER, *chain), Outcome.ANSWER, "test", "a", "b"
                ),
                _result(OTHER, _addresses(Outcome.ANSWER), Outcome.ANSWER, "other.test", "c"),
            ),
            True,
            False,
        ),
        HostDns(
            "same.test",
            None,
            (_result(LOCAL, _addresses(Outcome.NXDOMAIN), Outcome.ANSWER, "test", "a"),),
            False,
            None,
        ),
        HostDns("down.test", None, (failed,), None, None),
        HostDns("192.0.2.9", SkipReason.IP_ADDRESS, (), None, None),
    ]
    return DnsReport((LOCAL, OTHER), 3.0, {host.host: host for host in hosts})


@pytest.mark.behaviour
def test_format_dns(dns_report: DnsReport) -> None:
    rows = [
        [cell.strip() for cell in line.split("  ") if cell.strip()]
        for line in format_dns(dns_report).splitlines()
    ]
    assert rows == [
        ["HOST", "DNS ZONE", "NAMESERVERS", "CNAME TO", "A", "SAME ADDRESSES"],
        ["cdn.test", "test", "a +1", "edge.test", "192.0.2.1 +1", "no"],
        ["same.test", "test", "a", "-", "nxdomain", "yes"],
        ["down.test", "servfail", "-", "-", "timeout", "-"],
        ["192.0.2.9", "-", "-", "-", "-", "-"],
    ]


@pytest.mark.behaviour
def test_format_resolvers_counts_failures_but_not_missing_names(dns_report: DnsReport) -> None:
    assert format_resolvers(dns_report) == ("local 192.0.2.53 (2 of 9 lookups failed), 192.0.2.54")


def _probe(
    host: str, port: int, outcome: ProbeOutcome, failure: ValidationFailure | None = None
) -> TlsProbe:
    completed = outcome is ProbeOutcome.COMPLETED
    moment = RESULT.started_at
    return TlsProbe(
        host=host,
        port=port,
        ip="192.0.2.1",
        outcome=outcome,
        detail=None if completed else "why",
        protocol="TLS 1.3" if completed else None,
        accepts_tls_1_2=completed or None,
        accepts_tls_1_3=completed or None,
        tls_1_2_detail=None,
        certificate=ProbedCertificate(host, "CA", "CA Inc.", moment, moment, 42, 1)
        if completed
        else None,
        validation=ProbeValidation(failure is None, failure, failure) if completed else None,
    )


@pytest.fixture
def tls_report() -> TlsReport:
    probes = [
        _probe("cdn.example.test", 443, ProbeOutcome.COMPLETED),
        _probe("cdn.example.test", 8443, ProbeOutcome.COMPLETED, ValidationFailure.EXPIRED),
        _probe("www.example.test", 443, ProbeOutcome.TIMEOUT),
    ]
    return TlsReport(
        "the CAs",
        5.0,
        RESULT.started_at,
        {ProbeTarget(probe.host, probe.port, probe.ip): probe for probe in probes},
    )


@pytest.mark.behaviour
def test_tls_probes_stay_apart_from_what_chromium_saw(tls_report: TlsReport) -> None:
    plain = build_summary(RESULT, HOSTS)
    summary = build_summary(RESULT, HOSTS, tls=tls_report)
    assert summary["schema"] == plain["schema"] == 4
    assert summary["tls_probes"] == tls_report.to_record()
    probes = [host.pop("tls_probes") for host in summary["hosts"]]
    assert [[probe["port"] for probe in host] for host in probes[:2]] == [[443, 8443], [443]]
    assert {probe["source"] for host in probes for probe in host} == {"hartography-handshake"}
    for host in plain["hosts"]:
        del host["tls_probes"]
    assert summary["hosts"] == plain["hosts"]


@pytest.mark.behaviour
def test_format_table_shows_the_result_of_each_probe(tls_report: TlsReport) -> None:
    lines = format_table(HOSTS, tls=tls_report).splitlines()
    assert lines[0].endswith("ISSUER           PROBE")
    assert lines[1].endswith("  valid, 42d left +1")
    assert lines[2].endswith("  timeout")
    unprobed = TlsReport("the CAs", 5.0, RESULT.started_at, {})
    assert format_table(HOSTS, tls=unprobed).splitlines()[1].endswith("  -")


@pytest.mark.behaviour
def test_format_probes(tls_report: TlsReport) -> None:
    assert format_probes(tls_report) == (
        "own TLS handshakes with 3 servers (1 failed); trust store: the CAs"
    )
    target = ProbeTarget("cdn.example.test", 8443, "192.0.2.1")
    one = TlsReport("the CAs", 5.0, RESULT.started_at, {target: tls_report.probes[target]})
    assert format_probes(one) == "own TLS handshakes with 1 server; trust store: the CAs"


@pytest.mark.behaviour
def test_format_providers_shows_the_unknown_share_and_the_conflicts(tmp_path: Path) -> None:
    conflicting = {
        "request": {"url": "https://www.site.test/"},
        "response": {
            "status": 200,
            "_transferSize": 60,
            "headers": [{"name": "Server", "value": "ExCloud storage"}],
        },
        "serverIPAddress": "192.0.2.1",
    }
    entries = [
        conflicting,
        _entry("www.site.test", "192.0.2.1", 10),
        _entry("www.site.test", "198.51.100.7", 20),
        _entry("a.excdn.test", "198.51.100.7", 6),
        _entry("www.site.test", "10.0.0.1", 4),
    ]
    routing = synthetic_routing(tmp_path).report(entries)
    report = identify_providers(entries, routing, None, synthetic_rules())
    rows = [re.split(" {2,}", line) for line in format_providers(report).splitlines()]
    assert rows == [
        ["PROVIDER", "KIND", "REQUESTS", "REQ %", "BYTES", "BYTES %", "ALSO SUGGESTED"],
        ["Example CDN", "CDN", "2", "40.0", "70", "70.0", "Example Cloud (1)"],
        ["unknown (no rule)", "-", "1", "20.0", "20", "20.0", "-"],
        ["unknown (suggested: Example CDN)", "-", "1", "20.0", "6", "6.0", "-"],
        ["unknown (no covering prefix)", "-", "1", "20.0", "4", "4.0", "-"],
    ]


@pytest.mark.behaviour
def test_format_control_labels(tmp_path: Path) -> None:
    entries = [
        _entry("www.site.test", "192.0.2.200", 50),
        _entry("www.site.test", "192.0.2.1", 30),
        _entry("www.site.test", "2001:db8:1::1", 15),
        _entry("www.site.test", "198.51.100.7", 5),
    ]
    routing = synthetic_routing(tmp_path).report(entries)
    site = SiteCountry("AR", CountrySource.CCTLD, "ar")
    report = classify_control(entries, routing, site, synthetic_rules())
    assert [line.split("  ")[0] for line in format_control(report).splitlines()] == [
        "CONTROL",
        "state (AR)",
        "global",
        "local (AR)",
        "unknown (registration country unknown)",
    ]
    abroad = SiteCountry("CL", CountrySource.OPTION, "cl")
    foreign = classify_control(entries, routing, abroad, synthetic_rules())
    assert "foreign, not classified" in format_control(foreign)
    assert "Example State Network" in format_control(foreign)


@pytest.mark.behaviour
@pytest.mark.parametrize(
    ("site", "line"),
    [
        (SiteCountry("AR", CountrySource.CCTLD, "ar"), "AR, from the domain .ar"),
        (SiteCountry("CO", CountrySource.OPTION, "co"), "CO, from --site-country"),
        (
            SiteCountry(None, CountrySource.GENERIC_CCTLD, "io"),
            "unknown, because .io is used by sites of any country; set it with --site-country",
        ),
        (
            SiteCountry(None, CountrySource.NOT_A_CCTLD, "com"),
            "unknown, because the host name does not end in a country-code domain; set it with "
            "--site-country",
        ),
    ],
)
def test_format_site_country(tmp_path: Path, site: SiteCountry, line: str) -> None:
    routing = synthetic_routing(tmp_path).report([])
    assert format_site_country(classify_control([], routing, site, synthetic_rules())) == line


@pytest.mark.behaviour
def test_format_lookups_puts_an_address_without_a_prefix_last() -> None:
    blocked = AddressOrigin("203.0.113.200", None, None, (), (), ())
    covered = AddressOrigin(
        "192.0.2.10", "192.0.2.0/24", "64501", (AutonomousSystem(64501, None),), (), (64501,)
    )
    found = tuple(LookupAddress(origin, (LookupSource.DNS,)) for origin in (blocked, covered))
    row = format_lookups([HOSTS[3]], {"ads.example.test": found}).splitlines()[-1]
    assert re.split(r"\s{2,}", row) == [
        "ads.example.test",
        "AS64501 (unknown organization) +1",
        "-",
    ]


@pytest.mark.behaviour
def test_format_walk() -> None:
    walk = synthetic_walk(10)
    assert format_walk(walk) == (
        "walk:    10 pages (1 did not load), to depth 2, at most 10, 5 s apart, on "
        "https://www.example.test; stopped at the page cap\n"
        "robots:  HTTP 200, 1 rule applies to hartography\n"
        "pages not visited: 14 beyond the depth, 3 over the page cap\n"
        "links skipped: 31 to other sites, 2 disallowed by robots.txt, 4 to a fragment\n"
        "\n"
        "DEPTH  STATUS                REQUESTS  FAILED   BYTES  URL\n"
        "    0  200                         20       0   10000  https://www.example.test/\n"
        "    1  200                         20       0   20000  https://www.example.test/section-1/page?…\n"
        "    1  ERR_CONNECTION_RESET        20       0   30000  https://www.example.test/section-2/page?…\n"
        "    1  404                         20       0   40000  https://www.example.test/section-3/page?…\n"
        + "".join(
            f"    2  200                         20       0  {10_000 * (index + 1):>6}  "
            f"https://www.example.test/section-{index}/page?…\n"
            for index in range(4, 10)
        ).rstrip("\n")
    )


@pytest.mark.behaviour
@pytest.mark.parametrize(
    ("robots", "line"),
    [
        (
            Robots("https://x.test/robots.txt", RobotsOutcome.UNAVAILABLE, 404, None),
            "robots:  HTTP 404, so every page may be visited",
        ),
        (
            Robots("https://x.test/robots.txt", RobotsOutcome.UNREACHABLE, None, "timeout"),
            "robots:  timeout, so no page but the entry page may be visited",
        ),
    ],
)
def test_format_walk_says_what_robots_txt_meant(robots: Robots, line: str) -> None:
    walk = replace(synthetic_walk(1), robots=robots, stopped_by=None)
    lines = format_walk(walk).splitlines()
    assert lines[0].startswith("walk:    1 page, ")
    assert lines[0].endswith("; every page found was visited")
    assert lines[1] == line


@pytest.mark.behaviour
def test_build_summary_with_a_walk() -> None:
    summary = build_summary(replace(RESULT, walk=synthetic_walk(3)), HOSTS)
    walk = summary["walk"]
    assert [page["depth"] for page in walk["pages"]] == [0, 1, 1]
    assert walk["robots_txt"] == {
        "url": "https://www.example.test/robots.txt",
        "outcome": "parsed",
        "status": 200,
        "error": None,
        "rules": 1,
    }
    assert "?id=" not in json.dumps(summary)


@pytest.mark.behaviour
def test_format_walk_counts_links_to_cdn_cgi() -> None:
    walk = synthetic_walk(1)
    walk.skipped[LinkSkip.CDN_CGI] = 3
    lines = format_walk(walk).splitlines()
    assert lines[3] == (
        "links skipped: 31 to other sites, 2 disallowed by robots.txt, "
        "3 to Cloudflare's /cdn-cgi/, 4 to a fragment"
    )


@pytest.mark.behaviour
def test_control_characters_in_names_do_not_reach_the_terminal() -> None:
    organization = Organization("org_A", "A\x1b[2J", None, ("TELEF\u00c3\u0094NICA",))
    share = OrganizationShare(
        attribution=Attribution.ORGANIZATION,
        organizations=(organization,),
        ases=(AutonomousSystem(64496, "EXAMPLE\x9b"),),
        requests=1,
        transfer_bytes=1,
        request_share=1.0,
        byte_share=1.0,
    )
    text = format_shares([share])
    assert "A\\u001b[2J" in text
    assert "EXAMPLE\\u009b" in text
    assert "TELEF\u00c3\\u0094NICA" in text
    assert not {"\x1b", "\x94", "\x9b"} & set(text)

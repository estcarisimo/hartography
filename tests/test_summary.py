from datetime import UTC, datetime
from pathlib import Path

import pytest
from routing_data import synthetic_routing

from hartography import __version__
from hartography.as2org import Organization
from hartography.capture import CaptureResult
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
from hartography.routing import Attribution, AutonomousSystem, OrganizationShare, RoutingReport
from hartography.summary import (
    build_summary,
    format_dns,
    format_resolvers,
    format_shares,
    format_sources,
    format_table,
    write_summary,
)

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
    browser_version="160.0.8195.19",
    started_at=datetime(2026, 12, 16, 21, 0, tzinfo=UTC),
    har_path=Path("/out/www.example.test.har"),
)


@pytest.mark.behaviour
def test_build_summary() -> None:
    summary = build_summary(RESULT, HOSTS)
    assert {key: summary[key] for key in summary if key != "hosts"} == {
        "schema": 1,
        "hartography": __version__,
        "browser": "chromium 160.0.8195.19",
        "url": "https://www.example.test/",
        "final_url": "https://www.example.test/home",
        "captured_at": "2026-12-16T21:00:00+00:00",
        "har": "www.example.test.har",
        "routing": None,
        "organizations": None,
        "dns": None,
    }
    assert summary["hosts"][0] == {
        "host": "cdn.example.test",
        "requests": 2,
        "failed_requests": 0,
        "transfer_bytes": 7500,
        "server_ips": ["198.51.100.7", "2001:db8::7"],
        "tls": None,
        "addresses": None,
        "dns": None,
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
            {"org_id": "EXCDN-TEST", "name": "Example CDN, Inc.", "registration_country": "US"}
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
                {"org_id": "EXCDN-TEST", "name": "Example CDN, Inc.", "registration_country": "US"},
                {
                    "org_id": "EXHOST-TEST",
                    "name": "Example Hosting S.A.",
                    "registration_country": "AR",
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
    [("ok", ""), ("failed", " (cached; could not check CAIDA for newer data)")],
)
def test_format_sources(check: str, note: str) -> None:
    report = RoutingReport(
        sources={
            "prefix_to_as": [
                {"family": "ipv4", "date": "2026-12-15"},
                {"family": "ipv6", "date": "2026-12-14"},
            ],
            "as_to_organization": {"date": "2026-12-01"},
            "update_check": {"prefix_to_as": "ok", "as_to_organization": check},
        },
        origins={},
        shares=[],
    )
    assert format_sources(report) == (
        "CAIDA prefix-to-AS ipv4 2026-12-15, ipv6 2026-12-14; CAIDA AS2Org 2026-12-01" + note
    )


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

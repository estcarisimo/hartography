from datetime import UTC, datetime
from pathlib import Path

import pytest
from routing_data import make_routing

from hartography import __version__
from hartography.capture import CaptureResult
from hartography.har import AddressSummary, HostSummary, TlsDetails
from hartography.routing import annotate
from hartography.summary import (
    build_summary,
    format_organizations,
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
ADDRESSES = [
    AddressSummary("198.51.100.7", ("cdn.example.test",), 1, 6000),
    AddressSummary("2001:db8::7", ("cdn.example.test",), 1, 1500),
    AddressSummary("192.0.2.10", ("www.example.test",), 3, 1500),
    AddressSummary(None, ("plain.example.test",), 1, 43),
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
    summary = build_summary(RESULT, HOSTS, ADDRESSES, None)
    assert {key: summary[key] for key in summary if key not in {"hosts", "addresses"}} == {
        "schema": 2,
        "hartography": __version__,
        "browser": "chromium 160.0.8195.19",
        "url": "https://www.example.test/",
        "final_url": "https://www.example.test/home",
        "captured_at": "2026-12-16T21:00:00+00:00",
        "har": "www.example.test.har",
        "routing": None,
        "organizations": [],
    }
    assert summary["addresses"][0] == {
        "ip": "198.51.100.7",
        "hosts": ["cdn.example.test"],
        "requests": 1,
        "transfer_bytes": 6000,
        "prefix": None,
        "asn": None,
        "origins": [],
        "as_name": None,
        "org_id": None,
        "organization": None,
        "country": None,
    }
    assert summary["hosts"][0] == {
        "host": "cdn.example.test",
        "requests": 2,
        "failed_requests": 0,
        "transfer_bytes": 7500,
        "server_ips": ["198.51.100.7", "2001:db8::7"],
        "tls": None,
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
    write_summary(build_summary(RESULT, HOSTS, ADDRESSES, None), path)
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
    (record,) = build_summary(RESULT, [host], [], None)["hosts"]
    assert record["tls"] == {
        "protocol": "QUIC",
        "subject": None,
        "issuer": None,
        "valid_from": None,
        "valid_to": None,
    }
    assert format_table([host]).splitlines()[1].endswith("QUIC  -")


@pytest.mark.behaviour
def test_build_summary_with_routing(tmp_path: Path) -> None:
    routing = annotate(make_routing(tmp_path), ADDRESSES)
    summary = build_summary(RESULT, HOSTS, ADDRESSES, routing)
    assert summary["routing"] == {
        "snapshots": [
            {
                "dataset": "pfx2as-ipv4",
                "date": "2026-12-01",
                "file": "routeviews-rv2-20261201-1200.pfx2as.gz",
            },
            {"dataset": "as2org", "date": "2026-10-01", "file": "20261001.as-org2info.jsonl.gz"},
        ]
    }
    assert summary["addresses"][0] == {
        "ip": "198.51.100.7",
        "hosts": ["cdn.example.test"],
        "requests": 1,
        "transfer_bytes": 6000,
        "prefix": "198.51.100.0/24",
        "asn": 64510,
        "origins": [64510, 64511],
        "as_name": "EXAMPLE-CDN",
        "org_id": "ORG-CDN",
        "organization": "Example CDN",
        "country": "US",
    }
    assert summary["addresses"][-1]["ip"] is None
    assert summary["addresses"][-1]["asn"] is None
    assert summary["organizations"] == [
        {
            "org_id": "ORG-CDN",
            "organization": "Example CDN",
            "country": "US",
            "asns": [64510],
            "hosts": ["cdn.example.test"],
            "requests": 2,
            "transfer_bytes": 7500,
            "byte_share": 0.8294,
        },
        {
            "org_id": "ORG-EX",
            "organization": "Example Hosting",
            "country": "AR",
            "asns": [64500],
            "hosts": ["www.example.test"],
            "requests": 3,
            "transfer_bytes": 1500,
            "byte_share": 0.1659,
        },
        {
            "org_id": None,
            "organization": None,
            "country": None,
            "asns": [],
            "hosts": ["plain.example.test"],
            "requests": 1,
            "transfer_bytes": 43,
            "byte_share": 0.0048,
        },
    ]


@pytest.mark.math
def test_byte_shares_match_an_independent_division(tmp_path: Path) -> None:
    routing = annotate(make_routing(tmp_path), ADDRESSES)
    shares = [
        o["byte_share"] for o in build_summary(RESULT, HOSTS, ADDRESSES, routing)["organizations"]
    ]
    total = 6000 + 1500 + 1500 + 43
    assert shares == pytest.approx([7500 / total, 1500 / total, 43 / total], abs=5e-5)


@pytest.mark.behaviour
def test_build_summary_records_a_routing_error() -> None:
    summary = build_summary(RESULT, HOSTS, ADDRESSES, "could not load it")
    assert summary["routing"] == {"error": "could not load it"}
    assert summary["organizations"] == []
    assert all(address["asn"] is None for address in summary["addresses"])


@pytest.mark.behaviour
def test_byte_share_is_zero_without_bytes(tmp_path: Path) -> None:
    empty = [AddressSummary("192.0.2.10", ("www.example.test",), 1, 0)]
    routing = annotate(make_routing(tmp_path), empty)
    (organization,) = build_summary(RESULT, HOSTS, empty, routing)["organizations"]
    assert organization["byte_share"] == 0.0
    assert format_organizations(routing.organizations).splitlines()[1].split()[-1] == "-"


@pytest.mark.behaviour
def test_format_table_with_origins(tmp_path: Path) -> None:
    origins = annotate(make_routing(tmp_path), ADDRESSES).origins
    many = HostSummary("mixed.example.test", 1, 0, 1, ("192.0.2.10", "198.51.100.7"), None)
    assert format_table([*HOSTS, many], origins).splitlines() == [
        "HOST                IPS              ASN         REQUESTS  FAILED  BYTES  TLS      ISSUER",
        "cdn.example.test    198.51.100.7 +1  AS64510            2       0   7500  -        -",
        "www.example.test    192.0.2.10       AS64500            3       1   1500  TLS 1.3  "
        "Example Test CA",
        "plain.example.test  -                -                  1       0     43  -        -",
        "ads.example.test    -                -                  0       4      0  -        -",
        "mixed.example.test  192.0.2.10 +1    AS64500 +1         1       0      1  -        -",
    ]


@pytest.mark.behaviour
def test_format_organizations(tmp_path: Path) -> None:
    unknown_as = AddressSummary("203.0.113.9", ("ads.example.test",), 1, 457)
    routing = annotate(make_routing(tmp_path), [*ADDRESSES, unknown_as])
    assert format_organizations(routing.organizations).splitlines() == [
        "ORGANIZATION     CC  ASN      HOSTS  REQUESTS  BYTES  SHARE",
        "Example CDN      US  AS64510      1         2   7500  78.9%",
        "Example Hosting  AR  AS64500      1         3   1500  15.8%",
        "AS64520          -   AS64520      1         1    457   4.8%",
        "unknown          -   -            1         1     43   0.5%",
    ]

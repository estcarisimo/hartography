import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from hartography.har import (
    AddressSummary,
    TlsDetails,
    entry_bytes,
    is_failed,
    load_har,
    server_ip,
    summarize,
    summarize_addresses,
    tls_details,
)


def entry(
    url: str,
    *,
    status: int = 200,
    failure: str | None = None,
    transfer: int | None = None,
    body: int | None = None,
    ip: str | None = None,
    security: dict[str, Any] | None = None,
) -> dict[str, Any]:
    response: dict[str, Any] = {"status": status}
    if failure is not None:
        response["_failureText"] = failure
    if transfer is not None:
        response["_transferSize"] = transfer
    if body is not None:
        response["bodySize"] = body
    record: dict[str, Any] = {"request": {"url": url}, "response": response}
    if ip is not None:
        record["serverIPAddress"] = ip
    if security is not None:
        record["_securityDetails"] = security
    return record


SECURITY = {
    "protocol": "TLS 1.3",
    "subjectName": "www.example.test",
    "issuer": "Example Test CA",
    "validFrom": 1_700_000_000,
    "validTo": 1_800_000_000,
}


@pytest.mark.behaviour
@pytest.mark.parametrize(
    ("transfer", "body", "expected"),
    [(500, 400, 500), (-1, 400, 400), (0, 0, 0), (None, -1, 0), (None, None, 0)],
)
def test_entry_bytes_prefers_transfer_size(
    transfer: int | None, body: int | None, expected: int
) -> None:
    assert entry_bytes(entry("https://a.test/", transfer=transfer, body=body)) == expected


@pytest.mark.behaviour
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("192.0.2.10", "192.0.2.10"),
        ("[2001:db8::1]", "2001:db8::1"),
        ("2001:0db8:0000::0001", "2001:db8::1"),
        ("", None),
        ("not-an-ip", None),
        (None, None),
    ],
)
def test_server_ip_is_canonical_or_none(raw: str | None, expected: str | None) -> None:
    assert server_ip(entry("https://a.test/", ip=raw)) == expected


@pytest.mark.behaviour
def test_tls_details_parses_playwright_security_details() -> None:
    details = tls_details(entry("https://a.test/", security=SECURITY))
    assert details == TlsDetails(
        protocol="TLS 1.3",
        subject="www.example.test",
        issuer="Example Test CA",
        valid_from=datetime(2023, 11, 14, 22, 13, 20, tzinfo=UTC),
        valid_to=datetime(2027, 1, 15, 8, 0, tzinfo=UTC),
    )


@pytest.mark.behaviour
def test_tls_details_keeps_missing_fields_as_none() -> None:
    details = tls_details(entry("https://a.test/", security={"protocol": "QUIC", "validTo": 0}))
    assert details == TlsDetails("QUIC", None, None, None, None)


@pytest.mark.behaviour
@pytest.mark.parametrize(
    ("status", "failure", "expected"),
    [
        (200, None, False),
        (304, None, False),
        (-1, None, True),
        (0, None, True),
        (-1, "net::ERR_ABORTED", True),
        (200, "net::ERR_ABORTED", False),
    ],
)
def test_is_failed(status: int, failure: str | None, expected: bool) -> None:
    assert is_failed(entry("https://a.test/", status=status, failure=failure)) is expected


@pytest.mark.behaviour
def test_is_failed_without_a_status() -> None:
    assert is_failed({"request": {"url": "https://a.test/"}, "response": {}})


@pytest.mark.behaviour
def test_tls_details_is_none_without_security_details() -> None:
    assert tls_details(entry("http://a.test/")) is None
    assert tls_details(entry("https://a.test/", security={"protocol": ""})) is None


@pytest.mark.math
def test_summarize_matches_a_hand_count() -> None:
    entries = [
        entry("https://www.example.test/", transfer=1000, ip="192.0.2.10", security=SECURITY),
        entry("https://www.example.test/app.js", transfer=300, ip="192.0.2.11"),
        entry("https://www.example.test/logo.png", transfer=-1, body=200, ip="[2001:db8::1]"),
        entry("https://CDN.example.test/lib.js", transfer=5000, ip="198.51.100.7"),
        entry("https://cdn.example.test/font.woff2", transfer=2500, ip="198.51.100.7"),
        entry("http://plain.example.test/pixel.gif", body=43),
        entry(
            "https://www.example.test/blocked.js",
            status=-1,
            failure="net::ERR_ABORTED",
            transfer=999,
            ip="192.0.2.99",
            security={**SECURITY, "issuer": "Never Seen CA"},
        ),
        entry("https://ads.example.test/t.js", status=-1, failure="net::ERR_NAME_NOT_RESOLVED"),
        entry(
            "https://media.example.test/clip.mp4",
            failure="net::ERR_ABORTED",
            transfer=64,
            ip="203.0.113.5",
        ),
        entry("https://ads.example.test/u.js", status=-1),
        entry("data:image/png;base64,AAAA", body=4),
        entry("chrome-extension://abc/x.js", body=4),
    ]
    hosts = summarize(entries)
    assert [host.host for host in hosts] == [
        "cdn.example.test",
        "www.example.test",
        "media.example.test",
        "plain.example.test",
        "ads.example.test",
    ]
    cdn, www, media, plain, ads = hosts
    assert (cdn.requests, cdn.failed_requests, cdn.transfer_bytes) == (2, 0, 7500)
    assert cdn.server_ips == ("198.51.100.7",)
    assert (www.requests, www.failed_requests, www.transfer_bytes) == (3, 1, 1500)
    assert www.server_ips == ("192.0.2.10", "192.0.2.11", "2001:db8::1")
    assert www.tls is not None and www.tls.issuer == "Example Test CA"
    assert cdn.tls is None
    assert (plain.requests, plain.transfer_bytes, plain.server_ips, plain.tls) == (1, 43, (), None)
    assert (ads.requests, ads.failed_requests, ads.transfer_bytes, ads.server_ips) == (0, 2, 0, ())
    assert (media.requests, media.failed_requests, media.transfer_bytes) == (1, 0, 64)
    assert media.server_ips == ("203.0.113.5",)


@pytest.mark.behaviour
def test_summarize_breaks_byte_ties_by_host_name() -> None:
    hosts = summarize([entry("https://b.test/", body=10), entry("https://a.test/", body=10)])
    assert [host.host for host in hosts] == ["a.test", "b.test"]


@pytest.mark.behaviour
def test_summarize_keeps_the_first_tls_details_per_host() -> None:
    later = {**SECURITY, "issuer": "Other CA"}
    hosts = summarize(
        [
            entry("https://a.test/", security=SECURITY),
            entry("https://a.test/x", security=later),
        ]
    )
    assert hosts[0].tls is not None and hosts[0].tls.issuer == "Example Test CA"


@pytest.mark.behaviour
def test_load_har_reads_entries(tmp_path: Path) -> None:
    path = tmp_path / "page.har"
    path.write_text(json.dumps({"log": {"entries": [entry("https://a.test/")]}}))
    assert load_har(path)["log"]["entries"][0]["request"]["url"] == "https://a.test/"


@pytest.mark.behaviour
@pytest.mark.parametrize("document", [[], {"log": {}}, {"log": {"entries": {}}}])
def test_load_har_rejects_other_json(tmp_path: Path, document: object) -> None:
    path = tmp_path / "page.har"
    path.write_text(json.dumps(document))
    with pytest.raises(ValueError, match="not a HAR file"):
        load_har(path)


@pytest.mark.math
def test_summarize_addresses_matches_a_hand_count() -> None:
    entries = [
        entry("https://www.example.test/", transfer=1000, ip="192.0.2.10"),
        entry("https://www.example.test/a.css", transfer=200, ip="192.0.2.10"),
        entry("https://img.example.test/x.png", transfer=200, ip="192.0.2.10"),
        entry("https://cdn.example.test/a.js", transfer=5000, ip="[2001:db8::7]"),
        entry("https://www.example.test/cached.js", transfer=0, body=300),
        entry("https://ads.example.test/t.js", status=-1, failure="net::ERR_BLOCKED_BY_CLIENT"),
        entry("data:image/png;base64,AAAA", transfer=10, ip="192.0.2.10"),
        entry(
            "https://late.example.test/v.mp4",
            status=206,
            failure="net::ERR_ABORTED",
            transfer=700,
            ip="198.51.100.9",
        ),
    ]
    assert summarize_addresses(entries) == [
        AddressSummary("2001:db8::7", ("cdn.example.test",), 1, 5000),
        AddressSummary("192.0.2.10", ("img.example.test", "www.example.test"), 3, 1400),
        AddressSummary("198.51.100.9", ("late.example.test",), 1, 700),
        AddressSummary(None, ("www.example.test",), 1, 300),
    ]


@pytest.mark.math
def test_summarize_addresses_adds_up_to_the_host_totals() -> None:
    entries = [
        entry("https://a.example.test/", transfer=10, ip="192.0.2.1"),
        entry("https://b.example.test/", transfer=20, ip="192.0.2.1"),
        entry("https://b.example.test/x", transfer=30, ip="192.0.2.2"),
        entry("https://c.example.test/", transfer=40),
        entry("https://d.example.test/", status=-1),
    ]
    hosts = summarize(entries)
    addresses = summarize_addresses(entries)
    assert sum(a.transfer_bytes for a in addresses) == sum(h.transfer_bytes for h in hosts) == 100
    assert sum(a.requests for a in addresses) == sum(h.requests for h in hosts) == 4


@pytest.mark.behaviour
def test_summarize_addresses_orders_ties_by_version_and_number() -> None:
    entries = [
        entry("https://a.example.test/", transfer=5),
        entry("https://a.example.test/", transfer=5, ip="2001:db8::1"),
        entry("https://a.example.test/", transfer=5, ip="192.0.2.20"),
        entry("https://a.example.test/", transfer=5, ip="192.0.2.3"),
    ]
    assert [a.ip for a in summarize_addresses(entries)] == [
        "192.0.2.3",
        "192.0.2.20",
        "2001:db8::1",
        None,
    ]

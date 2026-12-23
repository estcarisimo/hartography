import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from hartography.har import (
    TlsDetails,
    entry_bytes,
    is_failed,
    load_har,
    sanitize,
    server_ip,
    strip_userinfo,
    summarize,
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


@pytest.mark.behaviour
def test_sanitize_removes_cookies_credentials_and_post_data() -> None:
    def headers(*names: str) -> list[dict[str, str]]:
        return [{"name": name, "value": f"{name} value"} for name in names]

    kept: dict[str, Any] = {"serverIPAddress": "192.0.2.10", "_securityDetails": SECURITY}
    document = {
        "log": {
            "entries": [
                {
                    **kept,
                    "request": {
                        "url": "https://a.test/",
                        "cookies": [{"name": "session", "value": "secret"}],
                        "headers": headers(
                            "cookie", "AUTHORIZATION", "Proxy-Authorization", "Accept"
                        ),
                        "postData": {"params": [{"name": "password", "value": "secret"}]},
                        "bodySize": 15,
                    },
                    "response": {
                        "status": 200,
                        "cookies": [{"name": "session", "value": "secret"}],
                        "headers": headers(
                            "Set-Cookie", "set-cookie", "cf-ray", "X-Amz-Cf-Id", "x-served-by"
                        ),
                        "_transferSize": 1200,
                    },
                }
            ]
        }
    }
    sanitize(document)
    assert document["log"]["entries"] == [
        {
            **kept,
            "request": {
                "url": "https://a.test/",
                "cookies": [],
                "headers": headers("Accept"),
                "bodySize": 15,
            },
            "response": {
                "status": 200,
                "cookies": [],
                "headers": headers("cf-ray", "X-Amz-Cf-Id", "x-served-by"),
                "_transferSize": 1200,
            },
        }
    ]


@pytest.mark.behaviour
@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://user:secret@a.test:8443/b?q=1#c", "https://a.test:8443/b?q=1#c"),
        ("https://user@a.test/", "https://a.test/"),
        ("https://:secret@a.test/", "https://a.test/"),
        ("HTTPS://us@er:se:cr@et@a.test/", "HTTPS://a.test/"),
        ("https://user:secret@[2001:db8::1]/", "https://[2001:db8::1]/"),
        ("wss://user:secret@a.test/socket", "wss://a.test/socket"),
        ("//user:secret@a.test/b", "//a.test/b"),
        ("https:\\\\user:secret@a.test/", "https:\\\\a.test/"),
        ("https:user:secret@a.test/", "https:a.test/"),
        ('https://user:se cr"et@a.test/', "https://a.test/"),
        ("http:/\t/user:secret@a.test/b", "http://a.test/b"),
        ("/\t/user:secret@a.test/b", "//a.test/b"),
        ("ht\ttp://us\ter:secret@a.test/b", "http://a.test/b"),
        ("\x01 http://user:secret@a.test/b", "http://a.test/b"),
        (" https://a.test/\tb", " https://a.test/\tb"),
        ("https://a.test/@user/b@c", "https://a.test/@user/b@c"),
        ("https://a.test?mail=b@c.test", "https://a.test?mail=b@c.test"),
        ("https://a.test/?next=https://u:p@b.test/", "https://a.test/?next=https://u:p@b.test/"),
        ("/b?next=//u:p@b.test/", "/b?next=//u:p@b.test/"),
        ("mailto:user@a.test", "mailto:user@a.test"),
        ("data:text/plain,//u:p@b.test", "data:text/plain,//u:p@b.test"),
        ("about:blank", "about:blank"),
        ("", ""),
    ],
)
def test_strip_userinfo_changes_only_the_host_part(url: str, expected: str) -> None:
    assert strip_userinfo(url) == expected


@pytest.mark.behaviour
@pytest.mark.parametrize(
    ("name", "value", "expected"),
    [
        ("Location", "//u:p@a.test/?next=//v:q@b.test/", "//a.test/?next=//v:q@b.test/"),
        ("REFERER", "https://u:p@a.test/?n=//v:q@b.test/", "https://a.test/?n=//v:q@b.test/"),
        ("content-location", "//u:p@a.test/?n=//v:q@b.test/", "//a.test/?n=//v:q@b.test/"),
        ("Refresh", "0;url=https://u:p@a.test/b?q=1", "0;url=https://a.test/b?q=1"),
        ("Link", "<https://u:p@a.test/x>, <//v:q@b.test>", "<https://a.test/x>, <//b.test>"),
        ("Report-To", r'{"url":"https:\/\/u:p@a.test\/r"}', r'{"url":"https:\/\/a.test\/r"}'),
        ("From", "someone@a.test", "someone@a.test"),
        ("Link", "<https://a.test/npm/pkg@1.0/x.js>", "<https://a.test/npm/pkg@1.0/x.js>"),
        ("Link", "<https://a.test//@scope/x.js>", "<https://a.test//@scope/x.js>"),
        ("Link", "<https://a.test/b//logo@2x.png>", "<https://a.test/b//logo@2x.png>"),
        ("X-Next", "///u:p@a.test/b", "///a.test/b"),
        ("X-Next", "app://u:p@a.test/b", "app://a.test/b"),
    ],
)
def test_sanitize_strips_the_urls_in_headers(name: str, value: str, expected: str) -> None:
    exchange = entry("https://a.test/")
    exchange["request"]["headers"] = [{"name": name, "value": value}]
    exchange["response"]["headers"] = [{"name": name, "value": value}]
    sanitize({"log": {"entries": [exchange]}})
    stripped = [{"name": name, "value": expected}]
    assert exchange["request"]["headers"] == stripped
    assert exchange["response"]["headers"] == stripped


@pytest.mark.behaviour
def test_sanitize_strips_the_urls_in_page_titles() -> None:
    page = {"title": "a@b.test read https://u:p'w@a.test/x?q=1 and //v@c.test"}
    sanitize({"log": {"pages": [page], "entries": []}})
    assert page == {"title": "a@b.test read https://a.test/x?q=1 and //c.test"}


@pytest.mark.behaviour
@pytest.mark.parametrize("log", [{"pages": [{}], "entries": []}, {"entries": [{}]}])
def test_sanitize_rejects_a_malformed_document(log: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="malformed HAR"):
        sanitize({"log": log})

from datetime import UTC, datetime
from pathlib import Path

import pytest

from hartography import __version__
from hartography.capture import CaptureResult
from hartography.har import HostSummary, TlsDetails
from hartography.summary import build_summary, format_table, write_summary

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

import json
import socket
import ssl
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.x509.oid import ExtensionOID, NameOID
from sites import Identity, LocalServer, issue, serve_connections, serve_tls, server_context

from hartography.tls import (
    ProbeOutcome,
    ProbeTarget,
    ProbeValidation,
    TlsProbe,
    TlsReport,
    TrustStore,
    TrustStoreError,
    ValidationFailure,
    days_until_expiry,
    load_trust_store,
    probe_targets,
    probe_tls,
)

NOW = datetime.now(tz=UTC).replace(microsecond=0)
DAY = timedelta(days=1)
UNUSED = TrustStore("unused", ssl.create_default_context())
LOCALHOST = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
LOCALHOST_SAN = x509.SubjectAlternativeName([x509.DNSName("localhost")])


def authority(common_name: str, issuer: Identity | None = None) -> Identity:
    name = x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Hartography Tests"),
            x509.NameAttribute(NameOID.COMMON_NAME, common_name),
        ]
    )
    return issue(name, issuer=issuer, valid_from=NOW - DAY, valid_to=NOW + 30 * DAY, ca=True)


@pytest.fixture(scope="module")
def ca() -> Identity:
    return authority("Trusted CA")


@pytest.fixture
def ca_file(ca: Identity, tmp_path: Path) -> Path:
    path = tmp_path / "ca.pem"
    path.write_bytes(ca.certificate.public_bytes(serialization.Encoding.PEM))
    return path


def leaf(
    issuer: Identity | None,
    *,
    name: x509.Name = LOCALHOST,
    valid_from: datetime = NOW - DAY,
    valid_to: datetime = NOW + 7 * DAY,
    san: x509.ExtensionType | None = LOCALHOST_SAN,
) -> Identity:
    return issue(
        name,
        issuer=issuer,
        valid_from=valid_from,
        valid_to=valid_to,
        extensions=[san] if san is not None else [],
    )


def probe(
    port: int,
    ca_file: Path,
    *,
    host: str = "localhost",
    ip: str | None = "127.0.0.1",
    at: datetime = NOW,
    timeout: float = 5.0,
) -> TlsProbe:
    target = ProbeTarget(host, port, ip)
    report = probe_tls([target], trust_store=load_trust_store(ca_file), at=at, timeout=timeout)
    return report.probes[target]


@pytest.mark.behaviour
def test_valid_certificate(ca: Identity, ca_file: Path, tmp_path: Path) -> None:
    with serve_tls(leaf(ca).write(tmp_path / "leaf.pem")) as server:
        result = probe(server.port, ca_file)
    assert result.outcome is ProbeOutcome.COMPLETED
    assert result.detail is None
    assert result.ip == "127.0.0.1"
    assert result.protocol == "TLS 1.3"
    assert (result.accepts_tls_1_2, result.accepts_tls_1_3) == (True, True)
    assert result.validation == ProbeValidation(valid=True, failure=None, message=None)
    assert result.certificate is not None
    assert result.certificate.subject == "localhost"
    assert result.certificate.issuer == "Trusted CA"
    assert result.certificate.issuer_organization == "Hartography Tests"
    assert result.certificate.valid_from == NOW - DAY
    assert result.certificate.valid_to == NOW + 7 * DAY
    assert server.names == ["localhost", "localhost"]
    assert server.connections == 2


@pytest.mark.parametrize(
    ("make_leaf", "failure"),
    [
        (
            lambda ca: leaf(ca, valid_from=NOW - 9 * DAY, valid_to=NOW - 2 * DAY),
            ValidationFailure.EXPIRED,
        ),
        (
            lambda ca: leaf(ca, valid_from=NOW + 2 * DAY, valid_to=NOW + 9 * DAY),
            ValidationFailure.NOT_YET_VALID,
        ),
        (lambda ca: leaf(None), ValidationFailure.SELF_SIGNED),
        (lambda ca: leaf(authority("Stranger CA")), ValidationFailure.UNKNOWN_ISSUER),
        (
            lambda ca: leaf(ca, san=x509.SubjectAlternativeName([x509.DNSName("other.test")])),
            ValidationFailure.NAME_MISMATCH,
        ),
        (
            lambda ca: leaf(ca, san=x509.ExtendedKeyUsage([x509.OID_CLIENT_AUTH])),
            ValidationFailure.OTHER,
        ),
    ],
    ids=["expired", "not-yet-valid", "self-signed", "unknown-issuer", "name-mismatch", "other"],
)
@pytest.mark.behaviour
def test_invalid_certificate_is_still_described(
    make_leaf: Callable[[Identity], Identity],
    failure: ValidationFailure,
    ca: Identity,
    ca_file: Path,
    tmp_path: Path,
) -> None:
    identity = make_leaf(ca)
    with serve_tls(identity.write(tmp_path / "leaf.pem")) as server:
        result = probe(server.port, ca_file)
    assert result.outcome is ProbeOutcome.COMPLETED
    assert result.validation is not None
    assert result.validation.valid is False
    assert result.validation.failure is failure
    assert result.validation.message
    assert result.certificate is not None
    assert result.certificate.subject == "localhost"
    assert result.certificate.valid_to == identity.certificate.not_valid_after_utc
    assert (result.accepts_tls_1_2, result.accepts_tls_1_3) == (True, True)
    assert server.connections == 3


@pytest.mark.behaviour
def test_untrusted_root_sent_by_the_server_is_an_unknown_issuer(
    ca_file: Path, tmp_path: Path
) -> None:
    stranger = authority("Stranger CA")
    path = leaf(stranger).write(tmp_path / "leaf.pem")
    root = stranger.certificate.public_bytes(serialization.Encoding.PEM)
    path.write_bytes(path.read_bytes() + root)
    with serve_tls(path) as server:
        result = probe(server.port, ca_file)
    assert result.validation is not None
    assert result.validation.failure is ValidationFailure.UNKNOWN_ISSUER


@pytest.mark.behaviour
def test_ip_address_host_is_checked_against_ip_entries(
    ca: Identity, ca_file: Path, tmp_path: Path
) -> None:
    with serve_tls(leaf(ca).write(tmp_path / "leaf.pem")) as server:
        result = probe(server.port, ca_file, host="127.0.0.1", ip=None)
    assert result.validation is not None
    assert result.validation.failure is ValidationFailure.NAME_MISMATCH
    assert server.names == [None, None, None]


@pytest.mark.parametrize(
    ("version", "protocol", "accepts", "connections"),
    [
        (ssl.TLSVersion.TLSv1_2, "TLS 1.2", (True, False), 1),
        (ssl.TLSVersion.TLSv1_3, "TLS 1.3", (False, True), 2),
    ],
    ids=["tls-1.2-only", "tls-1.3-only"],
)
@pytest.mark.behaviour
def test_single_version_server(
    version: ssl.TLSVersion,
    protocol: str,
    accepts: tuple[bool, bool],
    connections: int,
    ca: Identity,
    ca_file: Path,
    tmp_path: Path,
) -> None:
    path = leaf(ca).write(tmp_path / "leaf.pem")
    with serve_tls(path, minimum=version, maximum=version) as server:
        result = probe(server.port, ca_file)
    assert result.outcome is ProbeOutcome.COMPLETED
    assert result.protocol == protocol
    assert (result.accepts_tls_1_2, result.accepts_tls_1_3) == accepts
    assert server.connections == connections


@pytest.mark.behaviour
def test_server_that_refuses_both_versions(ca_file: Path) -> None:
    def refuse(connection: socket.socket, server: LocalServer) -> None:
        connection.settimeout(5)
        connection.recv(65536)
        connection.sendall(bytes([21, 3, 3, 0, 2, 2, 70]))

    with serve_connections(refuse) as server:
        result = probe(server.port, ca_file)
    assert result.outcome is ProbeOutcome.HANDSHAKE_FAILURE
    assert (result.accepts_tls_1_2, result.accepts_tls_1_3) == (False, False)
    assert server.connections == 1


@pytest.mark.behaviour
def test_dropped_tls_1_2_handshake_is_inconclusive(
    ca: Identity, ca_file: Path, tmp_path: Path
) -> None:
    context = server_context(leaf(ca).write(tmp_path / "leaf.pem"))

    def only_first(connection: socket.socket, server: LocalServer) -> None:
        connection.settimeout(5)
        if server.connections == 1:
            with context.wrap_socket(connection, server_side=True) as secure:
                secure.recv(1)

    with serve_connections(only_first) as server:
        result = probe(server.port, ca_file)
    assert result.outcome is ProbeOutcome.COMPLETED
    assert (result.accepts_tls_1_2, result.accepts_tls_1_3) == (None, True)
    assert result.tls_1_2_detail


@pytest.mark.behaviour
def test_connection_refused(ca_file: Path) -> None:
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        result = probe(unused.getsockname()[1], ca_file)
    assert result.outcome is ProbeOutcome.CONNECTION_REFUSED
    assert result.detail
    assert result.certificate is None
    assert result.validation is None
    assert result.protocol is None
    assert (result.accepts_tls_1_2, result.accepts_tls_1_3) == (None, None)


@pytest.mark.behaviour
def test_server_that_never_answers_times_out(ca_file: Path) -> None:
    with socket.create_server(("127.0.0.1", 0)) as silent:
        started = time.monotonic()
        result = probe(silent.getsockname()[1], ca_file, timeout=0.2)
        elapsed = time.monotonic() - started
    assert result.outcome is ProbeOutcome.TIMEOUT
    assert result.ip == "127.0.0.1"
    assert 0.2 <= elapsed < 2


@pytest.mark.behaviour
def test_server_that_does_not_speak_tls(ca_file: Path) -> None:
    def greet(connection: socket.socket, server: LocalServer) -> None:
        connection.settimeout(5)
        connection.recv(65536)
        connection.sendall(b"HTTP/1.1 400 Bad Request\r\n\r\n")

    with serve_connections(greet) as server:
        result = probe(server.port, ca_file, host="localhost", ip=None)
    assert result.outcome is ProbeOutcome.HANDSHAKE_FAILURE
    assert result.ip == "127.0.0.1"
    assert (result.accepts_tls_1_2, result.accepts_tls_1_3) == (None, None)


@pytest.mark.parametrize(
    ("error", "outcome"),
    [
        (socket.gaierror(-2, "Name or service not known"), ProbeOutcome.NAME_RESOLUTION_FAILED),
        (TimeoutError("timed out"), ProbeOutcome.TIMEOUT),
        (OSError(113, "No route to host"), ProbeOutcome.UNREACHABLE),
    ],
)
@pytest.mark.behaviour
def test_connection_errors(
    error: OSError, outcome: ProbeOutcome, ca_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*args: object) -> socket.socket:
        raise error

    monkeypatch.setattr(socket, "create_connection", fail)
    result = probe(443, ca_file, host="site.test", ip=None)
    assert result.outcome is outcome
    assert result.detail == str(error)
    assert result.ip is None


@pytest.mark.behaviour
def test_malformed_certificate_has_its_own_outcome(
    ca: Identity, ca_file: Path, tmp_path: Path
) -> None:
    localhost_and_byte_ff = b"\x30\x0e\x82\x09localhost\x82\x01\xff"
    san = x509.UnrecognizedExtension(ExtensionOID.SUBJECT_ALTERNATIVE_NAME, localhost_and_byte_ff)
    with serve_tls(leaf(ca, san=san).write(tmp_path / "leaf.pem")) as server:
        result = probe(server.port, ca_file)
    assert result.outcome is ProbeOutcome.MALFORMED_CERTIFICATE
    assert result.detail
    assert result.certificate is None
    assert result.validation == ProbeValidation(valid=True, failure=None, message=None)
    assert result.protocol == "TLS 1.3"


@pytest.mark.behaviour
def test_missing_name_fields_are_none(ca_file: Path, tmp_path: Path) -> None:
    with serve_tls(leaf(None, name=x509.Name([])).write(tmp_path / "leaf.pem")) as server:
        result = probe(server.port, ca_file)
    assert result.certificate is not None
    assert result.certificate.subject is None
    assert result.certificate.issuer is None
    assert result.certificate.issuer_organization is None


@pytest.mark.parametrize("count", [0, 1, 37])
@pytest.mark.math
def test_san_count_matches_openssl(count: int, ca: Identity, ca_file: Path, tmp_path: Path) -> None:
    names: list[x509.GeneralName] = [x509.DNSName(f"h{number}.test") for number in range(count)]
    san = x509.SubjectAlternativeName(names) if names else None
    identity = leaf(ca, san=san)
    trusting = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    trusting.minimum_version = ssl.TLSVersion.TLSv1_2
    trusting.load_verify_locations(cafile=ca_file)
    trusting.check_hostname = False
    with serve_tls(identity.write(tmp_path / "leaf.pem")) as server:
        result = probe(server.port, ca_file)
        with (
            socket.create_connection(("127.0.0.1", server.port), 5) as connection,
            trusting.wrap_socket(connection) as secure,
        ):
            decoded = secure.getpeercert()
    assert decoded is not None
    entries = decoded.get("subjectAltName", ())
    assert isinstance(entries, tuple)
    assert result.certificate is not None
    assert result.certificate.san_count == len(entries) == count


@pytest.mark.parametrize("seconds", [0, 1, 86_399, 86_400, 90 * 86_400 + 5, -1, -86_400, -86_401])
@pytest.mark.math
def test_days_until_expiry_matches_integer_seconds(seconds: int) -> None:
    valid_to = datetime(2026, 3, 1, tzinfo=UTC)
    at = datetime.fromtimestamp(valid_to.timestamp() - seconds, tz=timezone(timedelta(hours=-3)))
    assert days_until_expiry(valid_to, at) == seconds // 86_400


@pytest.mark.math
def test_probe_counts_days_from_the_given_time(ca: Identity, ca_file: Path, tmp_path: Path) -> None:
    at = NOW - timedelta(days=100, hours=1)
    with serve_tls(leaf(ca).write(tmp_path / "leaf.pem")) as server:
        result = probe(server.port, ca_file, at=at)
    expected = int((NOW + 7 * DAY).timestamp() - at.timestamp()) // 86_400
    assert result.certificate is not None
    assert result.certificate.days_until_expiry == expected == 107


@pytest.mark.behaviour
def test_repeated_targets_are_probed_once_and_keep_their_order(
    ca: Identity, ca_file: Path, tmp_path: Path
) -> None:
    with serve_tls(leaf(ca).write(tmp_path / "leaf.pem")) as server:
        first = ProbeTarget("localhost.", server.port, "127.0.0.1")
        second = ProbeTarget("other.test", server.port, "127.0.0.1")
        results = probe_tls(
            [first, second, first], trust_store=load_trust_store(ca_file), at=NOW
        ).probes
    assert list(results) == [first, second]
    assert [result.validation and result.validation.valid for result in results.values()] == [
        True,
        False,
    ]
    assert server.connections == 5


@pytest.mark.parametrize(("concurrency", "parallel"), [(1, False), (4, True)])
@pytest.mark.behaviour
def test_concurrency_limits_simultaneous_targets(
    concurrency: int, parallel: bool, ca_file: Path
) -> None:
    with socket.create_server(("127.0.0.1", 0)) as silent:
        port = silent.getsockname()[1]
        targets = [ProbeTarget(f"h{number}.test", port, "127.0.0.1") for number in range(4)]
        started = time.monotonic()
        probe_tls(
            targets,
            trust_store=load_trust_store(ca_file),
            at=NOW,
            timeout=0.5,
            concurrency=concurrency,
        )
        elapsed = time.monotonic() - started
    assert (elapsed < 2) is parallel


@pytest.mark.behaviour
def test_record_is_json_and_names_its_source(ca: Identity, ca_file: Path, tmp_path: Path) -> None:
    with serve_tls(leaf(ca).write(tmp_path / "leaf.pem")) as server:
        record = probe(server.port, ca_file).to_record()
    assert json.loads(json.dumps(record)) == record
    assert record["source"] == "hartography-handshake"
    assert record["outcome"] == "completed"
    assert record["certificate"]["valid_to"] == (NOW + 7 * DAY).isoformat()


@pytest.mark.behaviour
def test_record_without_a_certificate(ca_file: Path) -> None:
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        record = probe(unused.getsockname()[1], ca_file).to_record()
    assert json.loads(json.dumps(record)) == record
    assert record["certificate"] is None


@pytest.mark.behaviour
def test_default_trust_store_follows_openssl_settings(
    ca: Identity, ca_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SSL_CERT_FILE", str(ca_file))
    monkeypatch.setenv("SSL_CERT_DIR", str(tmp_path / "missing"))
    with serve_tls(leaf(ca).write(tmp_path / "leaf.pem")) as server:
        target = ProbeTarget("localhost", server.port, "127.0.0.1")
        report = probe_tls([target], trust_store=load_trust_store(), at=NOW)
    result = report.probes[target]
    assert result.validation is not None
    assert result.validation.valid is True
    assert report.trust_store == f"OpenSSL default ({ca_file})"


@pytest.mark.behaviour
def test_empty_default_trust_store_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "missing.pem"))
    monkeypatch.setenv("SSL_CERT_DIR", str(empty))
    with pytest.raises(TrustStoreError, match="ca-certificates"):
        load_trust_store()


@pytest.mark.parametrize("content", [None, "not a certificate"])
@pytest.mark.behaviour
def test_unusable_ca_file_is_an_error(content: str | None, tmp_path: Path) -> None:
    path = tmp_path / "bad.pem"
    if content is not None:
        path.write_text(content, encoding="utf-8")
    with pytest.raises(TrustStoreError, match="bad.pem"):
        load_trust_store(path)


@pytest.mark.parametrize(
    "call",
    [
        lambda: probe_tls([], trust_store=UNUSED, at=datetime(2026, 1, 1)),
        lambda: probe_tls([], trust_store=UNUSED, at=NOW, timeout=0),
        lambda: probe_tls([], trust_store=UNUSED, at=NOW, concurrency=0),
        lambda: days_until_expiry(datetime(2026, 1, 1), NOW),
        lambda: ProbeTarget(""),
        lambda: ProbeTarget(".example.com"),
        lambda: ProbeTarget("example.com", ip="example.com"),
    ],
)
@pytest.mark.behaviour
def test_invalid_arguments(call: Callable[[], object]) -> None:
    with pytest.raises(ValueError):
        call()


def entry(url: str, ip: str | None = None, failure: str | None = None) -> dict[str, object]:
    response: dict[str, object] = {"status": -1 if ip is None else 200}
    if failure is not None:
        response["_failureText"] = failure
    record: dict[str, object] = {"request": {"url": url}, "response": response}
    return record if ip is None else record | {"serverIPAddress": ip}


@pytest.mark.behaviour
def test_targets_skip_names_that_sni_cannot_carry(caplog: pytest.LogCaptureFixture) -> None:
    names = [".", ".a.test", "a..test", f"{'a' * 64}.test"]
    entries = [entry(f"https://{name}/", "192.0.2.1") for name in [*names, "a.test."]]
    assert probe_targets(entries) == [ProbeTarget("a.test.", 443, "192.0.2.1")]
    assert [record.args for record in caplog.records] == [(name,) for name in names]


@pytest.mark.behaviour
def test_targets_are_the_https_servers_chromium_reached() -> None:
    entries = [
        entry("http://plain.test/", "192.0.2.1"),
        entry("data:,x"),
        entry("https://a.test/1", "192.0.2.2"),
        entry("https://a.test/2", "192.0.2.3"),
        entry("https://a.test:8443/", "[2001:db8::1]"),
        entry("https://expired.test/", failure="net::ERR_CERT_DATE_INVALID"),
        entry("https://old.test/", failure="net::ERR_SSL_VERSION_OR_CIPHER_MISMATCH"),
        entry("https://blocked.test/", failure="net::ERR_BLOCKED_BY_CLIENT"),
        entry("https://unresolved.test/", failure="net::ERR_NAME_NOT_RESOLVED"),
        entry("https://pending.test/"),
        entry("https://later.test/", failure="net::ERR_SSL_PROTOCOL_ERROR"),
        entry("https://later.test/", "192.0.2.4"),
    ]
    assert probe_targets(entries) == [
        ProbeTarget("a.test", 443, "192.0.2.2"),
        ProbeTarget("a.test", 8443, "2001:db8::1"),
        ProbeTarget("expired.test", 443, None),
        ProbeTarget("old.test", 443, None),
        ProbeTarget("later.test", 443, "192.0.2.4"),
    ]


@pytest.mark.behaviour
def test_report_record(ca: Identity, ca_file: Path, tmp_path: Path) -> None:
    with serve_tls(leaf(ca).write(tmp_path / "leaf.pem")) as server, socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        ports = [server.port, unused.getsockname()[1]]
        targets = [
            *(ProbeTarget("localhost", port, "127.0.0.1") for port in ports),
            ProbeTarget("other.test", server.port, "127.0.0.1"),
        ]
        report: TlsReport = probe_tls(targets, trust_store=load_trust_store(ca_file), at=NOW)
    assert report.to_record() == {
        "source": "hartography-handshake",
        "trust_store": str(ca_file),
        "timeout": 5.0,
        "reference_time": NOW.isoformat(),
        "outcomes": {"completed": 2, "connection_refused": 1},
    }
    assert [probe.port for probe in report.for_host("localhost")] == ports
    assert report.for_host("absent.test") == []

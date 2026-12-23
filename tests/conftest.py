"""Shared pytest configuration."""

import datetime as dt
import socket
from collections.abc import Iterator
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.x509.oid import NameOID
from nameservers import Nameserver, serve_dns
from routing_data import synthetic_routing
from sites import LocalServer, issue, serve, serve_tls

from hartography import tls
from hartography.as2org import OrgSource
from hartography.routing import RoutingData
from hartography.tls import ProbeTarget, TrustStore, load_trust_store

KINDS = frozenset({"math", "behaviour"})
LOOPBACK = frozenset({"localhost", "127.0.0.1", "::1"})


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Fail collection unless every test carries exactly one kind marker.

    Parameters
    ----------
    items : list of pytest.Item
        Collected tests.

    Raises
    ------
    pytest.UsageError
        If a test has no kind marker or more than one.
    """
    wrong = [
        item.nodeid
        for item in items
        if len({marker.name for marker in item.iter_markers()} & KINDS) != 1
    ]
    if wrong:
        raise pytest.UsageError(
            "every test needs exactly one of the markers math or behaviour: " + ", ".join(wrong)
        )


@pytest.fixture
def http_site(tmp_path: Path) -> Iterator[str]:
    """Base URL of a local HTTP site with a page, a stylesheet and a script."""
    root = tmp_path / "http-site"
    root.mkdir()
    with serve(root, tls=False) as url:
        yield url


@pytest.fixture
def https_site(tmp_path: Path) -> Iterator[str]:
    """Base URL of the same site over HTTPS with a certificate from a throwaway CA."""
    root = tmp_path / "https-site"
    root.mkdir()
    with serve(root, tls=True) as url:
        yield url


@pytest.fixture(autouse=True)
def synthetic_routing_in_the_cli(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """Give the CLI synthetic routing data instead of a download."""
    directory = tmp_path_factory.mktemp("routing")

    def load(*_: object, org_source: OrgSource, **__: object) -> RoutingData:
        return synthetic_routing(directory, org_source)

    monkeypatch.setattr("hartography.cli.load_routing", load)


@pytest.fixture(scope="session")
def example_nameserver() -> Iterator[Nameserver]:
    """Local DNS server with a few names below example.test."""
    records = {
        ". NS": (518400, ["a.root.test."]),
        "example.test NS": (3600, ["ns1.example.test.", "ns2.example.test."]),
        "www.example.test A": (300, ["203.0.113.80"]),
        "cdn.example.test CNAME": (60, ["edge.cdn.test."]),
        "edge.cdn.test A": (20, ["203.0.113.81"]),
    }
    with serve_dns(Nameserver(records)) as nameserver:
        yield nameserver


@pytest.fixture(autouse=True)
def local_dns_in_the_cli(monkeypatch: pytest.MonkeyPatch, example_nameserver: Nameserver) -> None:
    """Give the CLI a local DNS server instead of the system's and the public ones."""
    resolvers = (example_nameserver.resolver("local"),)
    monkeypatch.setattr("hartography.cli.default_resolvers", lambda: resolvers)


@pytest.fixture(scope="session")
def example_ca(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[LocalServer, Path]]:
    """Local TLS server for the names below example.test, and the file with its CA."""
    directory = tmp_path_factory.mktemp("example-ca")
    now = dt.datetime.now(tz=dt.UTC).replace(microsecond=0)
    valid_from, valid_to = now - dt.timedelta(days=1), now + dt.timedelta(days=30)
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Example CA")])
    ca = issue(ca_name, issuer=None, ca=True, valid_from=valid_from, valid_to=valid_to)
    leaf = issue(
        x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "example.test")]),
        issuer=ca,
        extensions=[x509.SubjectAlternativeName([x509.DNSName("*.example.test")])],
        valid_from=valid_from,
        valid_to=valid_to,
    )
    ca_file = directory / "ca.pem"
    ca_file.write_bytes(ca.certificate.public_bytes(serialization.Encoding.PEM))
    with serve_tls(leaf.write(directory / "leaf.pem")) as server:
        yield server, ca_file


@pytest.fixture(autouse=True)
def local_tls_probes(monkeypatch: pytest.MonkeyPatch, example_ca: tuple[LocalServer, Path]) -> None:
    """Send every TLS probe that would leave this machine to a local server instead."""
    server, ca_file = example_ca
    connect = tls._connect

    def connect_locally(target: ProbeTarget, ip: str | None, timeout: float) -> socket.socket:
        address = ip or target.server_name
        if address in LOOPBACK:
            return connect(target, ip, timeout)
        return connect(ProbeTarget(target.host, server.port), "127.0.0.1", timeout)

    def load_local_trust_store() -> TrustStore:
        return load_trust_store(ca_file)

    monkeypatch.setattr(tls, "_connect", connect_locally)
    monkeypatch.setattr("hartography.cli.load_trust_store", load_local_trust_store)

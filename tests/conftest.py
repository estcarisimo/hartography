"""Shared pytest configuration."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from nameservers import Nameserver, serve_dns
from routing_data import synthetic_routing
from sites import serve

KINDS = frozenset({"math", "behaviour"})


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
    """Give the CLI synthetic routing data instead of a download from CAIDA."""
    data = synthetic_routing(tmp_path_factory.mktemp("routing"))
    monkeypatch.setattr("hartography.cli.load_routing", lambda *_, **__: data)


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

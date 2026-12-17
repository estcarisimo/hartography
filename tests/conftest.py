"""Shared pytest configuration."""

from collections.abc import Iterator
from pathlib import Path

import pytest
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

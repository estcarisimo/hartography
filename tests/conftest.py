"""Shared pytest configuration."""

import pytest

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

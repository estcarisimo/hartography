import hashlib
import ipaddress
import logging
import os
import random
from collections import defaultdict
from datetime import UTC, date, datetime
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest
from originet import Table
from routing_data import (
    AS_NAMES,
    MEMBERS,
    ORGANIZATIONS,
    PREFIXES_V4,
    PREFIXES_V6,
    as2org_release,
    borges_index,
    borges_mapping,
    borges_run,
    synthetic_routing,
    write_borges_runs,
    write_pfx2as_cache,
)

from hartography.as2org import Organization, OrgSource, RoutingDataError, UpdateCheck
from hartography.routing import (
    AddressOrigin,
    Attribution,
    AutonomousSystem,
    OrganizationShare,
    RoutingData,
    _load_prefixes,
    attribute,
    default_cache_dir,
    load_routing,
)

CDN = Organization("EXCDN-TEST", "Example CDN, Inc.", "US")
HOSTING = Organization("EXHOST-TEST", "Example Hosting S.A.", "AR")
FAMILY = Organization("@family-1", "Organización de Ejemplo", None)


def _as(asn: int) -> AutonomousSystem:
    return AutonomousSystem(asn, AS_NAMES.get(asn))


@pytest.fixture
def routing(tmp_path: Path) -> RoutingData:
    return synthetic_routing(tmp_path)


def entry(url: str, ip: str | None, size: int, status: int = 200) -> dict[str, Any]:
    record: dict[str, Any] = {
        "request": {"url": url},
        "response": {"status": status, "_transferSize": size},
    }
    if ip is not None:
        record["serverIPAddress"] = ip
    return record


@pytest.mark.behaviour
def test_locate_keeps_the_prefix_and_the_origin_notation(routing: RoutingData) -> None:
    origins = routing.locate(
        ["192.0.2.10", "192.0.2.200", "198.51.100.7", "203.0.113.5", "203.0.113.200", "192.0.2.10"]
    )
    assert list(origins.values()) == [
        AddressOrigin("192.0.2.10", "192.0.2.0/24", "64496", (_as(64496),), (CDN,), ()),
        AddressOrigin("192.0.2.200", "192.0.2.128/25", "64497", (_as(64497),), (HOSTING,), ()),
        AddressOrigin(
            "198.51.100.7",
            "198.51.100.0/24",
            "64498_64499",
            (_as(64498), _as(64499)),
            (FAMILY,),
            (),
        ),
        AddressOrigin(
            "203.0.113.5",
            "203.0.113.0/25",
            "64496_64500",
            (_as(64496), _as(64500)),
            (CDN, HOSTING),
            (),
        ),
        AddressOrigin(
            "203.0.113.200",
            "203.0.113.192/27",
            "64496,64501",
            (_as(64496), _as(64501)),
            (CDN,),
            (64501,),
        ),
    ]


@pytest.mark.behaviour
@pytest.mark.parametrize("address", ["127.0.0.1", "203.0.113.250", "::1", "fe80::1%eth0"])
def test_locate_reports_an_uncovered_address_as_unknown(routing: RoutingData, address: str) -> None:
    origin = routing.locate([address])[address]
    assert origin == AddressOrigin(address, None, None, (), (), ())
    assert attribute(origin) is Attribution.NO_PREFIX


@pytest.mark.behaviour
def test_attribute_needs_one_known_organization_for_every_origin(routing: RoutingData) -> None:
    expected = {
        "192.0.2.10": Attribution.ORGANIZATION,
        "198.51.100.7": Attribution.ORGANIZATION,
        "203.0.113.5": Attribution.MULTIPLE_ORGANIZATIONS,
        "203.0.113.130": Attribution.UNKNOWN_ORGANIZATION,
        "203.0.113.200": Attribution.UNKNOWN_ORGANIZATION,
    }
    origins = routing.locate(expected)
    assert {address: attribute(origin) for address, origin in origins.items()} == expected
    assert attribute(None) is Attribution.NO_ADDRESS


@pytest.mark.math
def test_shares_match_a_hand_count_for_a_host_in_two_ases(routing: RoutingData) -> None:
    report = routing.report(
        [
            entry("https://www.example.test/", "192.0.2.10", 600),
            entry("https://www.example.test/a", "192.0.2.200", 100),
            entry("https://www.example.test/b", "2001:db8:1::5", 50),
            entry("https://www.example.test/c", "203.0.113.5", 200),
            entry("https://www.example.test/d", None, 50),
            entry("https://www.example.test/failed", "192.0.2.10", 9999, status=-1),
            entry("data:text/plain,x", "192.0.2.10", 9999),
        ]
    )
    assert report.shares == [
        OrganizationShare(Attribution.ORGANIZATION, (CDN,), (_as(64496),), 1, 600, 0.2, 0.6),
        OrganizationShare(
            Attribution.MULTIPLE_ORGANIZATIONS,
            (CDN, HOSTING),
            (_as(64496), _as(64500)),
            1,
            200,
            0.2,
            0.2,
        ),
        OrganizationShare(
            Attribution.ORGANIZATION, (HOSTING,), (_as(64497), _as(64500)), 2, 150, 0.4, 0.15
        ),
        OrganizationShare(Attribution.NO_ADDRESS, (), (), 1, 50, 0.2, 0.05),
    ]


def _expected_bucket(address: str | None) -> tuple[str, frozenset[str | int]]:
    if address is None:
        return "no_address", frozenset()
    parsed = ipaddress.ip_address(address)
    covering = [
        (length, origins)
        for prefix, length, origins in (*PREFIXES_V4, *PREFIXES_V6)
        if parsed in ipaddress.ip_network(f"{prefix}/{length}")
    ]
    if not covering:
        return "no_prefix", frozenset()
    origins = max(covering)[1].replace(",", "_").split("_")
    owners = {MEMBERS[int(asn)][0] for asn in origins}
    if any(ORGANIZATIONS[owner][0] is None for owner in owners):
        return "unknown_organization", frozenset(int(asn) for asn in origins)
    return (
        "organization" if len(owners) == 1 else "multiple_organizations",
        frozenset(owners),
    )


@pytest.mark.math
@pytest.mark.parametrize("seed", range(5))
def test_shares_match_a_linear_scan_with_exact_fractions(routing: RoutingData, seed: int) -> None:
    generator = random.Random(seed)
    networks = ["192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24", "2001:db8::/46", "10.0.0.0/8"]
    sample: list[tuple[str | None, int]] = []
    for _ in range(400):
        network = ipaddress.ip_network(generator.choice(networks))
        address = str(network[generator.randrange(network.num_addresses)])
        sample.append(
            (generator.choice([address, address, address, None]), generator.randrange(1, 10**6))
        )
    requests: dict[tuple[str, frozenset[str | int]], int] = defaultdict(int)
    sizes: dict[tuple[str, frozenset[str | int]], int] = defaultdict(int)
    for ip, size in sample:
        requests[_expected_bucket(ip)] += 1
        sizes[_expected_bucket(ip)] += size
    shares = routing.report(
        [entry(f"https://h{i % 7}.example.test/{i}", ip, n) for i, (ip, n) in enumerate(sample)]
    ).shares
    found = {
        (
            share.attribution.value,
            frozenset[str | int](
                (system.asn for system in share.ases)
                if share.attribution is Attribution.UNKNOWN_ORGANIZATION
                else (organization.org_id for organization in share.organizations)
            ),
        ): share
        for share in shares
    }
    assert found.keys() == requests.keys()
    assert len(shares) == len(found)
    for key, share in found.items():
        assert (share.requests, share.transfer_bytes) == (requests[key], sizes[key])
        assert share.request_share == pytest.approx(float(Fraction(requests[key], len(sample))))
        assert share.byte_share == pytest.approx(
            float(Fraction(sizes[key], sum(size for _, size in sample)))
        )
    assert sum(share.byte_share or 0 for share in shares) == pytest.approx(1)


@pytest.mark.behaviour
def test_ases_without_an_organization_do_not_share_a_row(routing: RoutingData) -> None:
    report = routing.report(
        [
            entry("https://a.example.test/", "203.0.113.130", 70),
            entry("https://b.example.test/", "203.0.113.200", 30),
            entry("https://b.example.test/x", "203.0.113.201", 20),
        ]
    )
    assert [
        (share.attribution, [system.asn for system in share.ases], share.transfer_bytes)
        for share in report.shares
    ] == [
        (Attribution.UNKNOWN_ORGANIZATION, [64501], 70),
        (Attribution.UNKNOWN_ORGANIZATION, [64496, 64501], 50),
    ]


@pytest.mark.behaviour
def test_shares_are_undefined_without_bytes(routing: RoutingData) -> None:
    assert routing.report([]).shares == []
    (share,) = routing.report([entry("https://a.test/", "192.0.2.1", 0)]).shares
    assert (share.request_share, share.byte_share) == (1.0, None)


@pytest.mark.behaviour
def test_load_routing_reads_a_cache_offline(tmp_path: Path) -> None:
    write_pfx2as_cache(tmp_path / "pfx2as")
    (tmp_path / "as2org").mkdir()
    (tmp_path / "as2org" / "20261201.as-org2info.jsonl.gz").write_bytes(as2org_release())
    (tmp_path / "as2org" / "index.html").write_text('<a href="20261201.as-org2info.jsonl.gz">')
    routing = load_routing(tmp_path, offline=True)
    assert routing.locate(["192.0.2.1"])["192.0.2.1"].organizations == (CDN,)
    assert routing.locate(["2001:db8::1"])["2001:db8::1"].organizations == (FAMILY,)
    sources = routing.sources()
    assert [
        (source["family"], source["date"], source["file"]) for source in sources["prefix_to_as"]
    ] == [
        ("ipv4", "2026-12-15", "routeviews-rv2-20261215-0000.pfx2as.gz"),
        ("ipv6", "2026-12-15", "routeviews-rv6-20261215-0000.pfx2as.gz"),
    ]
    assert sources["as_to_organization"]["date"] == "2026-12-01"
    assert sources["as_to_organization"]["incomplete_registries"] == []
    assert sources["as_to_organization"] == sources["as_registration"]
    assert sources["as_to_organization"]["source"] == "as2org"
    assert set(sources["update_check"].values()) == {"skipped"}
    with pytest.raises(RoutingDataError, match="no usable Borges run is cached"):
        load_routing(tmp_path, offline=True, org_source=OrgSource.BORGES)


@pytest.mark.behaviour
def test_load_routing_reads_borges_and_as2org(tmp_path: Path) -> None:
    write_pfx2as_cache(tmp_path / "pfx2as")
    (tmp_path / "as2org").mkdir()
    (tmp_path / "as2org" / "20261201.as-org2info.jsonl.gz").write_bytes(as2org_release())
    runs = {"2026-12": (borges_mapping(), borges_run())}
    write_borges_runs(tmp_path / "borges", runs)
    (tmp_path / "borges" / "index.json").write_bytes(borges_index(runs))
    routing = load_routing(tmp_path, offline=True, org_source=OrgSource.BORGES)
    sources = routing.sources()
    assert sources["as_to_organization"] == {
        "source": "borges",
        "date": "2026-12-18",
        "file": "2026-12/consolidated_groups_summary.parquet",
        "location": "https://huggingface.co/datasets/estcarisimo/borges/resolve/"
        f"{'0' * 40}/2026-12/consolidated_groups_summary.parquet",
        "sha256": hashlib.sha256(runs["2026-12"][0]).hexdigest(),
        "incomplete_registries": None,
    }
    assert sources["as_registration"]["date"] == "2026-12-01"
    assert sources["update_check"]["as_to_organization"] == "skipped"
    (tmp_path / "as2org" / "20261201.as-org2info.jsonl.gz").unlink()
    with pytest.raises(RoutingDataError, match="no AS2Org release is cached"):
        load_routing(tmp_path, offline=True, org_source=OrgSource.BORGES)


@pytest.mark.behaviour
def test_borges_merges_siblings_that_as2org_keeps_apart(tmp_path: Path) -> None:
    entries = [
        entry("https://a.test/", "192.0.2.1", 60),
        entry("https://b.test/", "192.0.2.200", 40),
    ]
    apart = synthetic_routing(tmp_path).report(entries)
    merged = synthetic_routing(tmp_path, OrgSource.BORGES).report(entries)
    assert [(share.organizations, share.byte_share) for share in apart.shares] == [
        ((CDN,), 0.6),
        ((HOSTING,), 0.4),
    ]
    (share,) = merged.shares
    assert share.organizations == (
        Organization("org_EXCDN-TEST", "Example CDN, Inc.", None, ("Example Hosting S.A.",)),
    )
    assert (share.requests, share.byte_share) == (2, 1.0)
    assert [system.name for system in share.ases] == ["EXAMPLE-CDN", None]
    assert merged.as_organizations == apart.as_organizations


@pytest.mark.behaviour
def test_no_source_fills_the_gaps_of_the_other(tmp_path: Path) -> None:
    both, new = "198.51.100.1", "203.0.113.130"
    as2org = synthetic_routing(tmp_path).locate([both, new])
    borges = synthetic_routing(tmp_path, OrgSource.BORGES).locate([both, new])
    assert as2org[both].asns_without_organization == ()
    assert borges[both].asns_without_organization == (64499,)
    assert attribute(borges[both]) is Attribution.UNKNOWN_ORGANIZATION
    assert as2org[new].asns_without_organization == (64501,)
    assert [organization.name for organization in borges[new].organizations] == ["Example New Ltd."]


def _without_network(monkeypatch: pytest.MonkeyPatch) -> None:
    original = Table.from_caida

    class OfflineTable:
        @staticmethod
        def from_caida(day: str | None, *, cache_dir: Path, offline: bool) -> Table:
            if not offline:
                raise RuntimeError("downloading https://caida.test/: timed out")
            return original(day, cache_dir=cache_dir, offline=True)

    monkeypatch.setattr("hartography.routing.Table", OfflineTable)


@pytest.mark.behaviour
def test_an_outage_uses_the_cached_prefixes_and_says_so(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(logging.getLogger("hartography"), "propagate", True)
    _without_network(monkeypatch)
    write_pfx2as_cache(tmp_path)
    table, check = _load_prefixes(tmp_path, None, offline=False)
    assert check is UpdateCheck.FAILED
    assert [snapshot["date"] for snapshot in table.snapshots] == ["2026-12-15", "2026-12-15"]
    assert "using the cached data of 2026-12-15" in caplog.text


@pytest.mark.behaviour
@pytest.mark.parametrize(
    ("age_days", "day", "expected"),
    [
        (0, None, UpdateCheck.OK),
        (2, None, UpdateCheck.FAILED),
        (2, date(2027, 1, 10), UpdateCheck.FAILED),
        (2, date(2026, 12, 15), UpdateCheck.OK),
    ],
)
def test_an_old_list_that_originet_could_not_refresh_is_reported(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    age_days: int,
    day: date | None,
    expected: UpdateCheck,
) -> None:
    original = Table.from_caida

    class StaleTable:
        @staticmethod
        def from_caida(day: str | None, *, cache_dir: Path, offline: bool) -> Table:
            return original(None, cache_dir=cache_dir, offline=True)

    monkeypatch.setattr("hartography.routing.Table", StaleTable)
    write_pfx2as_cache(tmp_path)
    now = datetime(2027, 1, 10, 12, tzinfo=UTC).timestamp()
    monkeypatch.setattr("hartography.routing.time.time", lambda: now)
    for index in tmp_path.glob("*/pfx2as-creation.log"):
        os.utime(index, (now - age_days * 86400,) * 2)
    assert _load_prefixes(tmp_path, day, offline=False)[1] is expected


@pytest.mark.behaviour
def test_an_outage_without_usable_prefixes_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _without_network(monkeypatch)
    with pytest.raises(RoutingDataError, match="timed out"):
        _load_prefixes(tmp_path, None, offline=False)
    write_pfx2as_cache(tmp_path)
    with pytest.raises(RoutingDataError, match="timed out"):
        _load_prefixes(tmp_path, date(2026, 12, 14), offline=False)
    (tmp_path / "routeviews-prefix2as" / "pfx2as-creation.log").unlink()
    with pytest.raises(RoutingDataError, match="timed out.*; the cache cannot replace it"):
        _load_prefixes(tmp_path, None, offline=False)


@pytest.mark.behaviour
def test_load_routing_reports_missing_prefix_data(tmp_path: Path) -> None:
    with pytest.raises(RoutingDataError, match="could not load CAIDA's prefix-to-AS data"):
        load_routing(tmp_path, day=date(2026, 12, 1), offline=True)


@pytest.mark.behaviour
def test_default_cache_dir_follows_xdg(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    assert default_cache_dir() == tmp_path / "hartography"
    monkeypatch.delenv("XDG_CACHE_HOME")
    monkeypatch.setenv("HOME", "/home/someone")
    assert default_cache_dir() == Path("/home/someone/.cache/hartography")

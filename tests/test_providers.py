import random
from collections import defaultdict
from datetime import UTC, datetime
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest
from routing_data import synthetic_routing
from rules_data import synthetic_rules

from hartography.dns import (
    AddressLookup,
    CnameRecord,
    DnsReport,
    HostDns,
    Outcome,
    Resolver,
    ResolverResult,
    ZoneLookup,
)
from hartography.providers import (
    EvidenceKind,
    ProviderBasis,
    ProviderReport,
    identify_providers,
    match_provider,
)
from hartography.routing import AddressOrigin, AutonomousSystem
from hartography.rules import load_rules

CDN_ADDRESS = "192.0.2.10"
UNLISTED_ADDRESS = "198.51.100.7"
PARTLY_LISTED_ADDRESS = "203.0.113.5"
UNCOVERED_ADDRESS = "10.0.0.1"


def har_entry(
    host: str, ip: str | None, size: int = 100, headers: dict[str, str] | None = None
) -> dict[str, Any]:
    record: dict[str, Any] = {
        "request": {"url": f"https://{host}/"},
        "response": {
            "status": 200,
            "_transferSize": size,
            "headers": [{"name": key, "value": value} for key, value in (headers or {}).items()],
        },
    }
    if ip is not None:
        record["serverIPAddress"] = ip
    return record


def dns_with_cname(host: str, target: str) -> DnsReport:
    resolver = Resolver("local", "192.0.2.53")
    moment = datetime(2026, 12, 17, tzinfo=UTC)
    alias = CnameRecord(host, target, 60)
    a = AddressLookup(Outcome.ANSWER, (alias,), ("192.0.2.200",), 60, moment, None)
    aaaa = AddressLookup(Outcome.NO_DATA, (alias,), (), None, moment, None)
    zone = ZoneLookup(Outcome.ANSWER, "site.test", ("ns.site.test",), 60, moment, None)
    result = ResolverResult(resolver, a, aaaa, zone)
    return DnsReport((resolver,), 3.0, {host: HostDns(host, None, (result,), None, None)})


def identify(
    tmp_path: Path, entries: list[dict[str, Any]], dns: DnsReport | None = None
) -> ProviderReport:
    routing = synthetic_routing(tmp_path).report(entries)
    return identify_providers(entries, routing, dns, synthetic_rules())


@pytest.mark.behaviour
def test_the_address_decides_and_agreeing_evidence_is_recorded(tmp_path: Path) -> None:
    entries = [har_entry("www.site.test", CDN_ADDRESS, headers={"X-ExCDN": "abc-EZE"})]
    report = identify(tmp_path, entries, dns_with_cname("www.site.test", "s.excdn.test"))
    (record,) = report.host_records("www.site.test")
    assert record == {
        "basis": "address",
        "providers": [{"id": "excdn", "name": "Example CDN", "kinds": ["cdn"]}],
        "suggested": [],
        "conflicting_requests": 0,
        "requests": 1,
        "transfer_bytes": 100,
        "evidence": [
            {
                "kind": "origin_as",
                "value": "AS64496",
                "provider": "excdn",
                "service": None,
                "requests": 1,
            },
            {
                "kind": "cname",
                "value": "s.excdn.test",
                "provider": "excdn",
                "service": "Edge",
                "requests": 1,
            },
            {
                "kind": "response_header",
                "value": "x-excdn",
                "provider": "excdn",
                "service": None,
                "requests": 1,
            },
        ],
    }


@pytest.mark.behaviour
def test_a_conflicting_header_is_reported_and_does_not_replace_the_address(tmp_path: Path) -> None:
    entries = [
        har_entry("www.site.test", CDN_ADDRESS, 10, {"server": "ExCloud storage"}),
        har_entry("www.site.test", CDN_ADDRESS, 30),
    ]
    report = identify(tmp_path, entries)
    (page,) = report.to_records()
    assert page["providers"][0]["id"] == "excdn"
    assert [(item["id"], item["requests"]) for item in page["suggested"]] == [("excloud", 1)]
    assert (page["requests"], page["conflicting_requests"]) == (2, 1)
    assert (page["request_share"], page["byte_share"]) == (1.0, 1.0)
    hosts = report.host_records("www.site.test")
    assert [(row["conflicting_requests"], row["requests"]) for row in hosts] == [(0, 1), (1, 1)]


@pytest.mark.behaviour
def test_a_cname_to_another_provider_does_not_replace_the_address(tmp_path: Path) -> None:
    dns = dns_with_cname("www.site.test", "site.excloud.test")
    report = identify(tmp_path, [har_entry("www.site.test", CDN_ADDRESS)], dns)
    (share,) = report.shares
    assert share.match.basis is ProviderBasis.ADDRESS
    assert [network.network_id for network in share.match.providers] == ["excdn"]
    assert share.conflicting_requests == 1


@pytest.mark.behaviour
@pytest.mark.parametrize("ip", [UNLISTED_ADDRESS, UNCOVERED_ADDRESS, None])
def test_names_and_headers_alone_only_suggest_a_provider(tmp_path: Path, ip: str | None) -> None:
    report = identify(tmp_path, [har_entry("a.excdn.test", ip)])
    (share,) = report.shares
    assert share.match.basis is ProviderBasis.SUGGESTED_ONLY
    assert share.match.providers == ()
    assert [network.network_id for network in share.match.suggested] == ["excdn"]
    assert share.conflicting_requests == 0
    assert [evidence.kind for evidence in share.evidence] == [EvidenceKind.HOST_NAME]


@pytest.mark.behaviour
def test_two_suggested_providers_conflict(tmp_path: Path) -> None:
    entries = [har_entry("a.excdn.test", UNLISTED_ADDRESS, headers={"Server": "ExCloud storage"})]
    (share,) = identify(tmp_path, entries).shares
    assert share.match.basis is ProviderBasis.SUGGESTED_ONLY
    assert share.conflicting_requests == 1


@pytest.mark.behaviour
@pytest.mark.parametrize(
    ("ip", "basis"),
    [
        (UNLISTED_ADDRESS, ProviderBasis.NO_RULE),
        (UNCOVERED_ADDRESS, ProviderBasis.NO_PREFIX),
        (None, ProviderBasis.NO_ADDRESS),
    ],
)
def test_without_evidence_the_provider_is_unknown(
    tmp_path: Path, ip: str | None, basis: ProviderBasis
) -> None:
    (share,) = identify(tmp_path, [har_entry("www.site.test", ip)]).shares
    assert (share.match.basis, share.match.providers, share.match.suggested) == (basis, (), ())
    assert share.traffic.request_share == 1.0


@pytest.mark.behaviour
def test_a_state_network_that_is_not_a_provider_has_no_provider(tmp_path: Path) -> None:
    (share,) = identify(tmp_path, [har_entry("www.site.test", "192.0.2.200")]).shares
    assert share.match.basis is ProviderBasis.NO_RULE


@pytest.mark.behaviour
def test_a_prefix_with_an_unlisted_origin_only_suggests_the_listed_one(tmp_path: Path) -> None:
    (share,) = identify(tmp_path, [har_entry("www.site.test", PARTLY_LISTED_ADDRESS)]).shares
    assert share.match.basis is ProviderBasis.SUGGESTED_ONLY
    assert [network.network_id for network in share.match.suggested] == ["excdn"]


@pytest.mark.behaviour
@pytest.mark.parametrize(
    ("asns", "basis", "providers"),
    [
        ((64510, 64511), ProviderBasis.ADDRESS, ["excloud"]),
        ((64510, 64496), ProviderBasis.MULTIPLE_PROVIDERS, ["excdn", "excloud"]),
    ],
)
def test_a_prefix_with_several_listed_origins(
    asns: tuple[int, ...], basis: ProviderBasis, providers: list[str]
) -> None:
    ases = tuple(AutonomousSystem(asn, None) for asn in asns)
    origin = AddressOrigin("192.0.2.1", "192.0.2.0/24", "_".join(map(str, asns)), ases, (), asns)
    match, _ = match_provider(
        har_entry("www.site.test", "192.0.2.1"), origin, (), synthetic_rules()
    )
    assert match.basis is basis
    assert sorted(network.network_id for network in match.providers) == providers
    assert not match.conflict


@pytest.mark.behaviour
def test_failed_requests_do_not_count(tmp_path: Path) -> None:
    failed = har_entry("www.site.test", None)
    failed["response"]["status"] = -1
    report = identify(tmp_path, [failed])
    assert (report.shares, report.host_records("www.site.test")) == ([], [])


@pytest.mark.behaviour
def test_cloudflare_in_front_of_amazon_is_cloudflare_serving() -> None:
    origin = AddressOrigin(
        "192.0.2.1", "192.0.2.0/24", "13335", (AutonomousSystem(13335, None),), (), ()
    )
    entry = har_entry(
        "www.site.test", "192.0.2.1", headers={"CF-RAY": "1-EZE", "X-Amz-Cf-Id": "abc"}
    )
    match, evidence = match_provider(entry, origin, (), load_rules())
    assert [network.network_id for network in match.providers] == ["cloudflare"]
    assert [network.network_id for network in match.suggested] == ["amazon"]
    assert match.conflict
    assert "1-EZE" not in {item.value for item in evidence}


@pytest.mark.math
@pytest.mark.parametrize("seed", range(5))
def test_provider_shares_match_exact_fractions(tmp_path: Path, seed: int) -> None:
    generator = random.Random(seed)
    expected_row = {
        CDN_ADDRESS: "excdn",
        UNLISTED_ADDRESS: "no_rule",
        PARTLY_LISTED_ADDRESS: "suggested_only",
        UNCOVERED_ADDRESS: "no_prefix",
        None: "no_address",
    }
    sample = [
        (generator.choice(list(expected_row)), generator.randrange(1, 10**6)) for _ in range(300)
    ]
    requests: dict[str, int] = defaultdict(int)
    sizes: dict[str, int] = defaultdict(int)
    for ip, size in sample:
        requests[expected_row[ip]] += 1
        sizes[expected_row[ip]] += size
    total = sum(size for _, size in sample)
    records = identify(
        tmp_path, [har_entry(f"h{i % 7}.site.test", ip, n) for i, (ip, n) in enumerate(sample)]
    ).to_records()
    found = {
        record["providers"][0]["id"] if record["providers"] else record["basis"]: record
        for record in records
    }
    assert len(records) == len(found)
    assert found.keys() == requests.keys()
    for key, record in found.items():
        assert (record["requests"], record["transfer_bytes"]) == (requests[key], sizes[key])
        assert record["request_share"] == pytest.approx(float(Fraction(requests[key], 300)))
        assert record["byte_share"] == pytest.approx(float(Fraction(sizes[key], total)))
    assert [record["transfer_bytes"] for record in records] == sorted(sizes.values(), reverse=True)

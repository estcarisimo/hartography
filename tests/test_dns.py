import ipaddress
import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

import dns.rcode
import pytest
from nameservers import Nameserver, serve_dns

from hartography.dns import (
    PUBLIC_RESOLVERS,
    AddressLookup,
    CnameRecord,
    HostDns,
    Outcome,
    Resolver,
    ResolverConfigurationError,
    SkipReason,
    address_sets_differ,
    default_resolvers,
    dns_record,
    lookup_hosts,
    system_resolver,
)

ROOT = {
    ". NS": (518400, ["a.root.test."]),
    "test NS": (86400, ["ns.nic.test."]),
    "site.test NS": (3600, ["NS2.site.test.", "ns1.site.test."]),
}


def lookup(nameserver: Nameserver, *hosts: str, timeout: float = 5.0) -> list[HostDns]:
    with serve_dns(nameserver):
        return lookup_hosts(
            hosts, resolvers=[nameserver.resolver("local")], timeout=timeout, max_rate=1000
        )


def address_lookup(outcome: Outcome, *addresses: str) -> AddressLookup:
    return AddressLookup(outcome, (), addresses, None, datetime.now(tz=UTC), None)


@pytest.mark.behaviour
def test_addresses_ttls_and_time() -> None:
    nameserver = Nameserver(
        {
            **ROOT,
            "www.site.test A": (300, ["192.0.2.10", "192.0.2.9"]),
            "www.site.test AAAA": (120, ["2001:DB8:0::1"]),
        }
    )
    before = datetime.now(tz=UTC)
    [host] = lookup(nameserver, "www.site.test")
    after = datetime.now(tz=UTC)
    [result] = host.results
    assert (host.host, host.skipped) == ("www.site.test", None)
    assert result.resolver == nameserver.resolver("local")
    assert (result.a.outcome, result.a.ttl) == (Outcome.ANSWER, 300)
    assert result.a.addresses == ("192.0.2.9", "192.0.2.10")
    assert (result.aaaa.outcome, result.aaaa.ttl) == (Outcome.ANSWER, 120)
    assert result.aaaa.addresses == ("2001:db8::1",)
    assert result.a.cname_chain == ()
    for stamped in (result.a, result.aaaa, result.authority):
        assert stamped.queried_at.utcoffset() == timedelta(0)
        assert before <= stamped.queried_at <= after


@pytest.mark.behaviour
def test_cname_chain_in_order_with_each_ttl() -> None:
    nameserver = Nameserver(
        {
            **ROOT,
            "www.site.test CNAME": (60, ["edge.cdn.test."]),
            "edge.cdn.test CNAME": (30, ["POP.cdn.test."]),
            "POP.cdn.test A": (20, ["198.51.100.7"]),
            "cdn.test NS": (3600, ["ns.cdn.test."]),
        }
    )
    [host] = lookup(nameserver, "www.site.test")
    [result] = host.results
    chain = (
        CnameRecord("www.site.test", "edge.cdn.test", 60),
        CnameRecord("edge.cdn.test", "pop.cdn.test", 30),
    )
    assert result.a.cname_chain == chain
    assert (result.a.addresses, result.a.ttl) == (("198.51.100.7",), 20)
    assert result.aaaa.cname_chain == chain
    assert (result.aaaa.outcome, result.aaaa.addresses) == (Outcome.NO_DATA, ())


@pytest.mark.behaviour
def test_cname_to_missing_name_is_nxdomain_and_keeps_the_chain() -> None:
    nameserver = Nameserver({**ROOT, "old.site.test CNAME": (60, ["gone.cdn.test."])})
    [host] = lookup(nameserver, "old.site.test")
    [result] = host.results
    assert result.a.outcome is Outcome.NXDOMAIN
    assert result.a.cname_chain == (CnameRecord("old.site.test", "gone.cdn.test", 60),)
    assert result.authority.zone == "site.test"


@pytest.mark.behaviour
def test_cname_loop_is_an_error() -> None:
    nameserver = Nameserver(
        {
            **ROOT,
            "a.site.test CNAME": (60, ["b.site.test."]),
            "b.site.test CNAME": (60, ["a.site.test."]),
        }
    )
    [host] = lookup(nameserver, "a.site.test")
    [result] = host.results
    assert result.a.outcome is Outcome.ERROR
    assert result.a.detail is not None
    assert "ChainTooLong" in result.a.detail


@pytest.mark.behaviour
@pytest.mark.parametrize(
    ("nameserver", "outcome", "detail"),
    [
        (Nameserver(ROOT), Outcome.NXDOMAIN, None),
        (Nameserver({**ROOT, "x.site.test TXT": (60, ["hi"])}), Outcome.NO_DATA, None),
        (
            Nameserver(ROOT, rcodes={"x.site.test": dns.rcode.SERVFAIL}),
            Outcome.SERVFAIL,
            None,
        ),
        (
            Nameserver(ROOT, silent=frozenset({"x.site.test"})),
            Outcome.TIMEOUT,
            "no reply within 0.3 s",
        ),
        (
            Nameserver(ROOT, rcodes={"x.site.test": dns.rcode.REFUSED}),
            Outcome.ERROR,
            "response code REFUSED",
        ),
    ],
    ids=["nxdomain", "no-data", "servfail", "timeout", "refused"],
)
def test_each_outcome_is_distinct(
    nameserver: Nameserver, outcome: Outcome, detail: str | None
) -> None:
    [host] = lookup(nameserver, "x.site.test", timeout=0.3)
    [result] = host.results
    for answer in (result.a, result.aaaa):
        assert (answer.outcome, answer.detail) == (outcome, detail)
        assert (answer.addresses, answer.ttl) == ((), None)


@pytest.mark.behaviour
def test_malformed_reply_is_an_error() -> None:
    nameserver = Nameserver(ROOT, malformed=frozenset({"x.site.test"}))
    [host] = lookup(nameserver, "x.site.test")
    [result] = host.results
    assert result.a.outcome is Outcome.ERROR
    assert result.a.detail


@pytest.mark.behaviour
def test_truncated_reply_is_fetched_over_tcp() -> None:
    nameserver = Nameserver(
        {**ROOT, "big.site.test A": (60, ["192.0.2.1"])}, truncated=frozenset({"big.site.test"})
    )
    [host] = lookup(nameserver, "big.site.test")
    assert host.results[0].a.addresses == ("192.0.2.1",)
    assert [
        query.transport
        for query in nameserver.queries
        if (query.name, query.record_type) == ("big.site.test", "A")
    ] == ["udp", "tcp"]


@pytest.mark.behaviour
@pytest.mark.parametrize(
    ("host", "zone", "nameservers"),
    [
        ("site.test", "site.test", ("ns1.site.test", "ns2.site.test")),
        ("a.b.c.site.test", "site.test", ("ns1.site.test", "ns2.site.test")),
        ("www.sub.site.test", "sub.site.test", ("ns.other.test",)),
        ("unregistered.test", "test", ("ns.nic.test",)),
        ("host.invalid", ".", ("a.root.test",)),
    ],
    ids=["apex", "below-missing-names", "delegated-subzone", "held-by-tld", "held-by-root"],
)
def test_zone_cut_walk(host: str, zone: str, nameservers: tuple[str, ...]) -> None:
    nameserver = Nameserver({**ROOT, "sub.site.test NS": (900, ["ns.other.test."])})
    [found] = lookup(nameserver, host)
    authority = found.results[0].authority
    assert authority.outcome is Outcome.ANSWER
    assert (authority.zone, authority.nameservers) == (zone, nameservers)
    assert authority.ttl == nameserver.records[f"{zone} NS"][0]
    assert authority.detail is None


@pytest.mark.behaviour
def test_zone_of_an_alias_is_not_its_targets_zone() -> None:
    nameserver = Nameserver(
        {
            **ROOT,
            "www.site.test CNAME": (60, ["cdn.test."]),
            "cdn.test NS": (3600, ["ns.cdn.test."]),
            "cdn.test A": (60, ["192.0.2.1"]),
        }
    )
    [host] = lookup(nameserver, "www.site.test")
    assert host.results[0].authority.zone == "site.test"


@pytest.mark.behaviour
def test_zone_walk_stops_at_a_failure_instead_of_reporting_a_parent() -> None:
    nameserver = Nameserver(
        {**ROOT, "www.site.test A": (60, ["192.0.2.1"])},
        rcodes={"site.test": dns.rcode.SERVFAIL},
        silent=frozenset({"slow.test"}),
    )
    failed, slow = lookup(nameserver, "www.site.test", "www.slow.test", timeout=0.3)
    authority = failed.results[0].authority
    assert (authority.outcome, authority.zone) == (Outcome.SERVFAIL, None)
    assert authority.detail == "NS site.test"
    assert failed.results[0].a.outcome is Outcome.ANSWER
    authority = slow.results[0].authority
    assert (authority.outcome, authority.zone) == (Outcome.TIMEOUT, None)
    assert authority.detail == "NS slow.test: no reply within 0.3 s"
    assert ("test", "NS") not in nameserver.asked()


@pytest.mark.behaviour
def test_zone_walk_without_any_ns_records() -> None:
    nameserver = Nameserver({"www.site.test A": (60, ["192.0.2.1"])})
    [host] = lookup(nameserver, "www.site.test")
    authority = host.results[0].authority
    assert (authority.outcome, authority.zone) == (Outcome.NO_DATA, None)
    assert authority.detail == "no NS records up to the root"


@pytest.mark.behaviour
def test_resolvers_are_compared_and_failures_do_not_fall_back() -> None:
    first = Nameserver({**ROOT, "www.site.test A": (60, ["192.0.2.1"])})
    second = Nameserver({**ROOT, "www.site.test A": (60, ["192.0.2.2"])})
    broken = Nameserver(ROOT, rcodes={"www.site.test": dns.rcode.SERVFAIL})
    with serve_dns(first), serve_dns(second), serve_dns(broken):
        [host] = lookup_hosts(
            ["www.site.test"],
            resolvers=[
                first.resolver("first"),
                broken.resolver("broken"),
                second.resolver("second"),
            ],
            max_rate=1000,
        )
    assert [
        (result.resolver.name, result.a.outcome, result.a.addresses) for result in host.results
    ] == [
        ("first", Outcome.ANSWER, ("192.0.2.1",)),
        ("broken", Outcome.SERVFAIL, ()),
        ("second", Outcome.ANSWER, ("192.0.2.2",)),
    ]
    assert host.a_differs is True
    assert host.aaaa_differs is False


@pytest.mark.behaviour
@pytest.mark.parametrize(
    ("lookups", "expected"),
    [
        ([], None),
        ([address_lookup(Outcome.ANSWER, "192.0.2.1")], None),
        (
            [
                address_lookup(Outcome.ANSWER, "192.0.2.1"),
                address_lookup(Outcome.TIMEOUT),
                address_lookup(Outcome.SERVFAIL),
                address_lookup(Outcome.ERROR),
            ],
            None,
        ),
        (
            [
                address_lookup(Outcome.ANSWER, "192.0.2.1", "192.0.2.2"),
                address_lookup(Outcome.ANSWER, "192.0.2.2", "192.0.2.1"),
            ],
            False,
        ),
        (
            [
                address_lookup(Outcome.ANSWER, "192.0.2.1", "192.0.2.2"),
                address_lookup(Outcome.ANSWER, "192.0.2.1"),
            ],
            True,
        ),
        ([address_lookup(Outcome.ANSWER, "192.0.2.1"), address_lookup(Outcome.NXDOMAIN)], True),
        ([address_lookup(Outcome.NO_DATA), address_lookup(Outcome.NXDOMAIN)], False),
    ],
    ids=["none", "one", "failures-left-out", "order", "subset", "blocked", "both-empty"],
)
def test_address_sets_differ(lookups: list[AddressLookup], expected: bool | None) -> None:
    assert address_sets_differ(lookups) is expected


@pytest.mark.behaviour
def test_each_name_and_type_is_queried_once() -> None:
    nameserver = Nameserver(ROOT)
    hosts = lookup(nameserver, "a.site.test", "b.site.test", "a.site.test", "A.site.test")
    assert [host.host for host in hosts] == ["a.site.test", "b.site.test", "A.site.test"]
    assert nameserver.asked() == [
        ("a.site.test", "A"),
        ("a.site.test", "AAAA"),
        ("a.site.test", "NS"),
        ("b.site.test", "A"),
        ("b.site.test", "AAAA"),
        ("b.site.test", "NS"),
        ("site.test", "NS"),
    ]


@pytest.mark.math
def test_query_rate_stays_under_the_limit() -> None:
    nameserver = Nameserver(ROOT)
    max_rate = 50.0
    with serve_dns(nameserver):
        lookup_hosts(
            [f"h{index}.site.test" for index in range(5)],
            resolvers=[nameserver.resolver("local")],
            max_rate=max_rate,
        )
    times = [query.received_at for query in nameserver.queries]
    assert len(times) == 5 * 3 + 1
    assert max(times) - min(times) >= (len(times) - 1) / max_rate * 0.9


@pytest.mark.math
def test_addresses_sort_numerically() -> None:
    values = ["192.0.2.100", "10.0.0.2", "192.0.2.9", "10.0.0.10"]
    nameserver = Nameserver({**ROOT, "www.site.test A": (60, values)})
    [host] = lookup(nameserver, "www.site.test")
    packed = sorted(ipaddress.IPv4Address(value).packed for value in values)
    assert host.results[0].a.addresses == tuple(str(ipaddress.IPv4Address(raw)) for raw in packed)


@pytest.mark.behaviour
@pytest.mark.parametrize(
    ("host", "reason"),
    [
        ("192.0.2.1", SkipReason.IP_ADDRESS),
        ("2001:db8::1", SkipReason.IP_ADDRESS),
        ("a..b", SkipReason.INVALID_NAME),
        (f"{'x' * 64}.test", SkipReason.INVALID_NAME),
        ("", SkipReason.INVALID_NAME),
        (".", SkipReason.INVALID_NAME),
    ],
)
def test_hosts_without_a_dns_name_are_skipped_with_a_reason(host: str, reason: SkipReason) -> None:
    nameserver = Nameserver(ROOT)
    [result] = lookup(nameserver, host)
    assert result == HostDns(host, reason, (), None, None)
    assert nameserver.queries == []


@pytest.mark.behaviour
def test_record_is_json_ready() -> None:
    nameserver = Nameserver(
        {
            **ROOT,
            "www.site.test CNAME": (60, ["edge.site.test."]),
            "edge.site.test A": (20, ["192.0.2.1"]),
        }
    )
    [host] = lookup(nameserver, "www.site.test")
    [result] = host.results
    record = dns_record(host)
    assert json.loads(json.dumps(record)) == record
    assert record == {
        "host": "www.site.test",
        "skipped": None,
        "results": [
            {
                "resolver": {"name": "local", "address": "127.0.0.1", "port": nameserver.port},
                "a": {
                    "outcome": "answer",
                    "cname_chain": [
                        {"name": "www.site.test", "target": "edge.site.test", "ttl": 60}
                    ],
                    "addresses": ["192.0.2.1"],
                    "ttl": 20,
                    "queried_at": result.a.queried_at.isoformat(),
                    "detail": None,
                },
                "aaaa": {
                    "outcome": "no_data",
                    "cname_chain": [
                        {"name": "www.site.test", "target": "edge.site.test", "ttl": 60}
                    ],
                    "addresses": [],
                    "ttl": None,
                    "queried_at": result.aaaa.queried_at.isoformat(),
                    "detail": None,
                },
                "authority": {
                    "outcome": "answer",
                    "zone": "site.test",
                    "nameservers": ["ns1.site.test", "ns2.site.test"],
                    "ttl": 3600,
                    "queried_at": result.authority.queried_at.isoformat(),
                    "detail": None,
                },
            }
        ],
        "a_differs": None,
        "aaaa_differs": None,
    }


@pytest.mark.behaviour
def test_system_resolver_is_the_first_nameserver(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    resolv_conf = tmp_path / "resolv.conf"
    resolv_conf.write_text("nameserver 192.0.2.53\nnameserver 192.0.2.54\n", encoding="utf-8")
    with caplog.at_level(logging.INFO, logger="hartography.dns"):
        assert system_resolver(resolv_conf) == Resolver("system", "192.0.2.53", 53)
    assert "192.0.2.54" in caplog.text


@pytest.mark.behaviour
def test_system_without_nameserver(tmp_path: Path) -> None:
    with pytest.raises(ResolverConfigurationError, match="add a nameserver line"):
        system_resolver(tmp_path / "missing.conf")


@pytest.mark.behaviour
def test_default_resolvers(monkeypatch: pytest.MonkeyPatch) -> None:
    system = Resolver("system", "192.0.2.53")
    monkeypatch.setattr("hartography.dns.system_resolver", lambda: system)
    assert default_resolvers() == (system, *PUBLIC_RESOLVERS)
    assert [resolver.address for resolver in PUBLIC_RESOLVERS] == ["1.1.1.1", "8.8.8.8", "9.9.9.9"]


@pytest.mark.behaviour
def test_lookup_uses_the_default_resolvers(monkeypatch: pytest.MonkeyPatch) -> None:
    nameserver = Nameserver({**ROOT, "www.site.test A": (60, ["192.0.2.1"])})
    with serve_dns(nameserver):
        monkeypatch.setattr(
            "hartography.dns.default_resolvers", lambda: (nameserver.resolver("default"),)
        )
        [host] = lookup_hosts(["www.site.test"])
    assert [result.resolver.name for result in host.results] == ["default"]


@pytest.mark.behaviour
def test_invalid_parameters() -> None:
    resolver = Resolver("one", "127.0.0.1")
    with pytest.raises(ValueError, match="at least one resolver"):
        lookup_hosts([], resolvers=[])
    with pytest.raises(ValueError, match="distinct"):
        lookup_hosts([], resolvers=[resolver, Resolver("one", "127.0.0.2")])
    with pytest.raises(ValueError, match="positive"):
        lookup_hosts([], resolvers=[resolver], timeout=0)
    with pytest.raises(ValueError, match="positive"):
        lookup_hosts([], resolvers=[resolver], concurrency=0)
    with pytest.raises(ValueError, match="positive"):
        lookup_hosts([], resolvers=[resolver], max_rate=0)
    with pytest.raises(ValueError, match="dns.example"):
        Resolver("named", "dns.example")


@pytest.mark.behaviour
def test_unexpected_errors_are_raised_not_reported_as_outcomes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(*args: object, **kwargs: object) -> None:
        raise RuntimeError("bug")

    monkeypatch.setattr("dns.query.udp_with_fallback", fail)
    with pytest.raises(RuntimeError, match="bug"):
        lookup_hosts(["www.site.test"], resolvers=[Resolver("one", "127.0.0.1")])

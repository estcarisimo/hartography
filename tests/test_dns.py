import ipaddress
import json
import logging
import time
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
    parse_resolver,
    sources_record,
    system_resolver,
)

ROOT = {
    ". NS": (518400, ["a.root.test."]),
    "test NS": (86400, ["ns.nic.test."]),
    "site.test NS": (3600, ["NS2.site.test.", "ns1.site.test."]),
}


def lookup(nameserver: Nameserver, *hosts: str, timeout: float = 5.0) -> list[HostDns]:
    with serve_dns(nameserver):
        report = lookup_hosts(
            hosts, resolvers=[nameserver.resolver("local")], timeout=timeout, max_rate=1000
        )
    assert list(report.hosts) == [host.host for host in report.hosts.values()]
    return list(report.hosts.values())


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
        assert stamped.queried_at is not None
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
        report = lookup_hosts(
            ["www.site.test"],
            resolvers=[
                first.resolver("first"),
                broken.resolver("broken"),
                second.resolver("second"),
            ],
            max_rate=1000,
        )
    host = report.hosts["www.site.test"]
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
                address_lookup(Outcome.NOT_QUERIED),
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
        ("localhost", SkipReason.LOCALHOST),
        ("app.LOCALHOST", SkipReason.LOCALHOST),
    ],
)
def test_hosts_without_a_dns_name_are_skipped_with_a_reason(host: str, reason: SkipReason) -> None:
    nameserver = Nameserver(ROOT)
    [result] = lookup(nameserver, host)
    assert result == HostDns(host, reason, (), None, None)
    assert nameserver.queries == []


def _stamp(moment: datetime | None) -> str | None:
    return moment.isoformat() if moment else None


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
        "skipped": None,
        "results": [
            {
                "resolver": "local",
                "a": {
                    "outcome": "answer",
                    "cname_chain": [
                        {"name": "www.site.test", "target": "edge.site.test", "ttl": 60}
                    ],
                    "addresses": ["192.0.2.1"],
                    "ttl": 20,
                    "queried_at": _stamp(result.a.queried_at),
                    "detail": None,
                },
                "aaaa": {
                    "outcome": "no_data",
                    "cname_chain": [
                        {"name": "www.site.test", "target": "edge.site.test", "ttl": 60}
                    ],
                    "addresses": [],
                    "ttl": None,
                    "queried_at": _stamp(result.aaaa.queried_at),
                    "detail": None,
                },
                "authority": {
                    "outcome": "answer",
                    "zone": "site.test",
                    "nameservers": ["ns1.site.test", "ns2.site.test"],
                    "ttl": 3600,
                    "queried_at": _stamp(result.authority.queried_at),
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
        host = lookup_hosts(["www.site.test"]).hosts["www.site.test"]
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
    with pytest.raises(ValueError, match="positive"):
        lookup_hosts([], resolvers=[resolver], max_timeouts=0)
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


@pytest.mark.behaviour
def test_a_resolver_that_never_replies_is_given_up_on(caplog: pytest.LogCaptureFixture) -> None:
    hosts = [f"h{index}.site.test" for index in range(40)]
    working = Nameserver({**ROOT, "site.test A": (60, ["192.0.2.1"])})
    dead = Nameserver(silent=frozenset(hosts))
    timeout = 0.3
    with serve_dns(working), serve_dns(dead):
        resolvers = [working.resolver("working"), dead.resolver("dead")]
        started = time.monotonic()
        report = lookup_hosts(
            hosts, resolvers=resolvers, timeout=timeout, concurrency=4, max_rate=1000
        )
        elapsed = time.monotonic() - started
    assert elapsed < 40 * 3 / 4 * timeout / 2
    assert 8 <= len(dead.queries) <= 8 + 4
    outcomes = report.outcomes(resolvers[1])
    assert set(outcomes) == {Outcome.TIMEOUT, Outcome.NOT_QUERIED}
    assert outcomes[Outcome.TIMEOUT] == len(dead.queries)
    assert outcomes.total() == 40 * 3
    assert report.outcomes(resolvers[0]) == {Outcome.NXDOMAIN: 80, Outcome.ANSWER: 40}
    last = report.hosts[hosts[-1]].results[1]
    assert (last.a.outcome, last.a.queried_at) == (Outcome.NOT_QUERIED, None)
    assert last.a.detail == "not sent after 8 timeouts in a row from this resolver"
    assert last.authority.outcome is Outcome.NOT_QUERIED
    assert [record.getMessage() for record in caplog.records] == [
        "DNS resolver dead (127.0.0.1) timed out 8 times in a row; it is not asked again"
    ]


@pytest.mark.behaviour
def test_a_reply_between_timeouts_keeps_the_resolver() -> None:
    silent = [f"slow{index}.site.test" for index in range(4)]
    hosts = [name for host in silent for name in (host, f"ok-{host}")]
    nameserver = Nameserver(ROOT, silent=frozenset(silent))
    with serve_dns(nameserver):
        resolver = nameserver.resolver("local")
        report = lookup_hosts(
            hosts,
            resolvers=[resolver],
            timeout=0.1,
            concurrency=1,
            max_rate=1000,
            max_timeouts=4,
        )
    assert report.outcomes(resolver) == {
        Outcome.TIMEOUT: 12,
        Outcome.NXDOMAIN: 8,
        Outcome.ANSWER: 4,
    }


@pytest.mark.behaviour
def test_sources_record() -> None:
    nameserver = Nameserver({**ROOT, "www.site.test A": (60, ["192.0.2.1"])})
    with serve_dns(nameserver):
        resolver = nameserver.resolver("local")
        report = lookup_hosts(
            ["www.site.test", "192.0.2.7"], resolvers=[resolver], timeout=5.0, max_rate=1000
        )
    assert sources_record(report) == {
        "timeout": 5.0,
        "resolvers": [
            {
                "name": "local",
                "address": "127.0.0.1",
                "port": nameserver.port,
                "outcomes": {"answer": 2, "no_data": 1},
            }
        ],
    }


@pytest.mark.behaviour
def test_parse_resolver(monkeypatch: pytest.MonkeyPatch) -> None:
    system = Resolver("system", "192.0.2.53")
    monkeypatch.setattr("hartography.dns.system_resolver", lambda: system)
    assert parse_resolver("system") == system
    assert parse_resolver("quad9") == Resolver("quad9", "9.9.9.9")
    assert parse_resolver("2001:db8::53") == Resolver("2001:db8::53", "2001:db8::53")
    with pytest.raises(ValueError, match="one of system, cloudflare, google, quad9"):
        parse_resolver("dns.example")

"""Look up the DNS records of a capture's hosts through several resolvers.

The results describe DNS only. Which addresses served the page comes from the HAR: Chromium may
have connected to an address that none of these later lookups returns.
"""

import ipaddress
import logging
import threading
import time
from collections import Counter
from collections.abc import Iterable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

import dns.exception
import dns.message
import dns.name
import dns.query
import dns.rcode
import dns.rdata
import dns.rdatatype
import dns.resolver

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 3.0
MAX_TIMEOUTS_IN_A_ROW = 8

EDNS_PAYLOAD = 1232
LOCALHOST = dns.name.from_text("localhost")
RESOLV_CONF = Path("/etc/resolv.conf")


class ResolverConfigurationError(RuntimeError):
    """Raised when the system's resolver cannot be determined."""


class Outcome(StrEnum):
    """How a lookup ended.

    Attributes
    ----------
    ANSWER
        The resolver returned records of the type asked for.
    NO_DATA
        The name exists but has no records of that type.
    NXDOMAIN
        The name, or the target of its CNAME chain, does not exist.
    SERVFAIL
        The resolver could not complete the lookup.
    TIMEOUT
        No reply arrived in time.
    ERROR
        Anything else, such as REFUSED, a malformed reply or an unreachable network.
    NOT_QUERIED
        The resolver was not asked, because too many queries to it in a row had timed out.
    """

    ANSWER = "answer"
    NO_DATA = "no_data"
    NXDOMAIN = "nxdomain"
    SERVFAIL = "servfail"
    TIMEOUT = "timeout"
    ERROR = "error"
    NOT_QUERIED = "not_queried"


class SkipReason(StrEnum):
    """Why a host was not looked up.

    Attributes
    ----------
    IP_ADDRESS
        The host is an IP address, not a name.
    INVALID_NAME
        The host cannot be written as a DNS name.
    LOCALHOST
        The host is ``localhost`` or below it, which Chromium resolves by itself.
    """

    IP_ADDRESS = "ip_address"
    INVALID_NAME = "invalid_name"
    LOCALHOST = "localhost"


CONCLUSIVE = frozenset({Outcome.ANSWER, Outcome.NO_DATA, Outcome.NXDOMAIN})


@dataclass(frozen=True)
class Resolver:
    """A recursive resolver to query.

    Attributes
    ----------
    name : str
        Label that identifies the resolver in the results.
    address : str
        IP address of the resolver.
    port : int
        UDP and TCP port of the resolver.

    Raises
    ------
    ValueError
        If ``address`` is not an IP address.
    """

    name: str
    address: str
    port: int = 53

    def __post_init__(self) -> None:
        """Reject an address that is not an IP address."""
        ipaddress.ip_address(self.address)


PUBLIC_RESOLVERS = (
    Resolver("cloudflare", "1.1.1.1"),
    Resolver("google", "8.8.8.8"),
    Resolver("quad9", "9.9.9.9"),
)


@dataclass(frozen=True)
class CnameRecord:
    """One link of a CNAME chain.

    Attributes
    ----------
    name : str
        The alias.
    target : str
        The name it points to.
    ttl : int
        Remaining TTL the resolver reported, in seconds.
    """

    name: str
    target: str
    ttl: int


@dataclass(frozen=True)
class AddressLookup:
    """Result of one A or AAAA lookup.

    Attributes
    ----------
    outcome : Outcome
        How the lookup ended.
    cname_chain : tuple of CnameRecord
        CNAME records followed from the host, in order. It can be non-empty without addresses,
        as when an alias points to a name that does not exist.
    addresses : tuple of str
        Addresses returned, sorted numerically.
    ttl : int or None
        Remaining TTL of the address records in seconds, or ``None`` without addresses.
    queried_at : datetime or None
        When the query was sent, in UTC, or ``None`` if it was not sent.
    detail : str or None
        Explanation of a timeout, an error or a query that was not sent, otherwise ``None``.
    """

    outcome: Outcome
    cname_chain: tuple[CnameRecord, ...]
    addresses: tuple[str, ...]
    ttl: int | None
    queried_at: datetime | None
    detail: str | None


@dataclass(frozen=True)
class ZoneLookup:
    """The zone that holds a host's name, found by walking up from the name.

    Attributes
    ----------
    outcome : Outcome
        How the walk ended: ``ANSWER`` when it reached the zone cut, otherwise the outcome of
        the query that stopped it.
    zone : str or None
        Name of the zone, or ``None`` if the walk did not reach a zone cut.
    nameservers : tuple of str
        Authoritative nameservers of the zone, sorted.
    ttl : int or None
        Remaining TTL of the NS records in seconds, or ``None`` without a zone.
    queried_at : datetime or None
        When the last query of the walk was sent, in UTC, or ``None`` if it was not sent.
    detail : str or None
        The name at which the walk stopped and why, or ``None`` when it reached the zone cut.
    """

    outcome: Outcome
    zone: str | None
    nameservers: tuple[str, ...]
    ttl: int | None
    queried_at: datetime | None
    detail: str | None


@dataclass(frozen=True)
class ResolverResult:
    """What one resolver answered about one host.

    Attributes
    ----------
    resolver : Resolver
        The resolver that gave these answers.
    a : AddressLookup
        IPv4 addresses.
    aaaa : AddressLookup
        IPv6 addresses.
    authority : ZoneLookup
        The zone that holds the host's name and its nameservers.
    """

    resolver: Resolver
    a: AddressLookup
    aaaa: AddressLookup
    authority: ZoneLookup


@dataclass(frozen=True)
class HostDns:
    """DNS of one host as seen by every resolver.

    Attributes
    ----------
    host : str
        The host as given.
    skipped : SkipReason or None
        Why the host was not looked up, or ``None`` if it was.
    results : tuple of ResolverResult
        One result per resolver, in the order the resolvers were given. Empty if skipped.
    a_differs : bool or None
        Whether the resolvers returned different sets of IPv4 addresses (see
        :func:`address_sets_differ`).
    aaaa_differs : bool or None
        The same for IPv6 addresses.
    """

    host: str
    skipped: SkipReason | None
    results: tuple[ResolverResult, ...]
    a_differs: bool | None
    aaaa_differs: bool | None


@dataclass(frozen=True)
class DnsReport:
    """DNS of every host of a capture.

    Attributes
    ----------
    resolvers : tuple of Resolver
        The resolvers asked, in order.
    timeout : float
        Seconds each query waited for a reply.
    hosts : dict of str to HostDns
        One result per host, in the order given.
    """

    resolvers: tuple[Resolver, ...]
    timeout: float
    hosts: dict[str, HostDns]

    def outcomes(self, resolver: Resolver) -> Counter[Outcome]:
        """Count how the lookups made through one resolver ended.

        Parameters
        ----------
        resolver : Resolver
            One of ``resolvers``.

        Returns
        -------
        Counter of Outcome
            Three lookups per host that was not skipped: A, AAAA and the zone.
        """
        return Counter(
            lookup.outcome
            for host in self.hosts.values()
            for result in host.results
            if result.resolver == resolver
            for lookup in (result.a, result.aaaa, result.authority)
        )


@dataclass(frozen=True)
class _Failure:
    """A query that got no usable response.

    Attributes
    ----------
    outcome : Outcome
        ``SERVFAIL``, ``TIMEOUT``, ``ERROR`` or ``NOT_QUERIED``.
    queried_at : datetime or None
        When the query was sent, in UTC, or ``None`` if it was not sent.
    detail : str or None
        Explanation of the failure.
    """

    outcome: Outcome
    queried_at: datetime | None
    detail: str | None


@dataclass(frozen=True)
class _Response:
    """A NOERROR or NXDOMAIN response.

    Attributes
    ----------
    message : dns.message.QueryMessage
        The response.
    queried_at : datetime
        When the query was sent, in UTC.
    """

    message: dns.message.QueryMessage
    queried_at: datetime


class _Client:
    """Queries one resolver, each name and record type once, at a limited rate.

    After ``max_timeouts`` timeouts in a row it stops sending queries, so that a resolver that
    cannot be reached costs a few timeouts and not one per name. Any reply restarts the count.

    Parameters
    ----------
    resolver : Resolver
        The resolver to query.
    timeout : float
        Seconds to wait for a reply.
    max_rate : float
        Most queries to start per second.
    max_timeouts : int
        Timeouts in a row after which no more queries are sent.
    """

    def __init__(
        self, resolver: Resolver, *, timeout: float, max_rate: float, max_timeouts: int
    ) -> None:
        self.resolver = resolver
        self._max_timeouts = max_timeouts
        self._timeouts_in_a_row = 0
        self._gave_up = False
        self._timeout = timeout
        self._interval = 1 / max_rate
        self._lock = threading.Lock()
        self._next_start = 0.0
        self._replies: dict[
            tuple[dns.name.Name, dns.rdatatype.RdataType], Future[_Failure | _Response]
        ] = {}

    def query(
        self, name: dns.name.Name, record_type: dns.rdatatype.RdataType
    ) -> _Failure | _Response:
        """Return the reply for a name and record type, querying only the first time.

        Parameters
        ----------
        name : dns.name.Name
            Absolute name to query.
        record_type : dns.rdatatype.RdataType
            Record type to query.

        Returns
        -------
        _Failure or _Response
            The reply. A thread that asks for a query already in flight waits for it.
        """
        key = (name, record_type)
        with self._lock:
            future = self._replies.get(key)
            is_first = future is None
            if future is None:
                future = self._replies[key] = Future()
        if is_first:
            try:
                reply = self._exchange(name, record_type)
                self._count_timeouts(reply)
                future.set_result(reply)
            except BaseException as error:
                future.set_exception(error)
        return future.result()

    def _count_timeouts(self, reply: _Failure | _Response) -> None:
        """Update the count of timeouts in a row, and give up when it reaches the limit.

        Parameters
        ----------
        reply : _Failure or _Response
            The latest reply.
        """
        if isinstance(reply, _Failure) and reply.outcome is Outcome.NOT_QUERIED:
            return
        with self._lock:
            timed_out = isinstance(reply, _Failure) and reply.outcome is Outcome.TIMEOUT
            self._timeouts_in_a_row = self._timeouts_in_a_row + 1 if timed_out else 0
            gives_up_now = self._timeouts_in_a_row == self._max_timeouts and not self._gave_up
            self._gave_up = self._gave_up or gives_up_now
        if gives_up_now:
            logger.warning(
                "DNS resolver %s (%s) timed out %d times in a row; it is not asked again",
                self.resolver.name,
                self.resolver.address,
                self._max_timeouts,
            )

    def _wait_for_turn(self) -> None:
        """Sleep until the next query may start."""
        with self._lock:
            now = time.monotonic()
            start = max(now, self._next_start)
            self._next_start = start + self._interval
        time.sleep(start - now)

    def _exchange(
        self, name: dns.name.Name, record_type: dns.rdatatype.RdataType
    ) -> _Failure | _Response:
        """Send one query and classify what came back.

        Parameters
        ----------
        name : dns.name.Name
            Absolute name to query.
        record_type : dns.rdatatype.RdataType
            Record type to query.

        Returns
        -------
        _Failure or _Response
            The response, or the failure and its explanation.
        """
        request = dns.message.make_query(name, record_type, use_edns=0, payload=EDNS_PAYLOAD)
        if not self._gave_up:
            self._wait_for_turn()
        if self._gave_up:
            detail = f"not sent after {self._max_timeouts} timeouts in a row from this resolver"
            return _Failure(Outcome.NOT_QUERIED, None, detail)
        queried_at = datetime.now(tz=UTC)
        try:
            response, _ = dns.query.udp_with_fallback(
                request,
                self.resolver.address,
                timeout=self._timeout,
                port=self.resolver.port,
                ignore_unexpected=True,
            )
        except dns.exception.Timeout:
            detail = f"no reply within {self._timeout:g} s"
            return _Failure(Outcome.TIMEOUT, queried_at, detail)
        except (dns.exception.DNSException, OSError, EOFError) as error:
            detail = f"{type(error).__name__}: {error}"
            return _Failure(Outcome.ERROR, queried_at, detail)
        rcode = response.rcode()
        if rcode == dns.rcode.SERVFAIL:
            return _Failure(Outcome.SERVFAIL, queried_at, None)
        if rcode not in (dns.rcode.NOERROR, dns.rcode.NXDOMAIN) or not isinstance(
            response, dns.message.QueryMessage
        ):
            detail = f"response code {dns.rcode.to_text(rcode)}"
            return _Failure(Outcome.ERROR, queried_at, detail)
        return _Response(response, queried_at)


def system_resolver(resolv_conf: Path = RESOLV_CONF) -> Resolver:
    """Return the system's resolver, labeled ``"system"``.

    Only the first configured nameserver is used: the others are the system's fallbacks, and
    an answer from one of them would hide that the first one failed.

    Parameters
    ----------
    resolv_conf : pathlib.Path, default ``/etc/resolv.conf``
        Resolver configuration to read. Ignored on Windows, which uses the registry.

    Returns
    -------
    Resolver
        The first configured nameserver.

    Raises
    ------
    ResolverConfigurationError
        If no nameserver is configured.
    """
    try:
        configured = dns.resolver.Resolver(filename=str(resolv_conf))
    except dns.resolver.NoResolverConfiguration as error:
        raise ResolverConfigurationError(
            f"no nameserver found in {resolv_conf}: add a nameserver line or pass the resolvers "
            "to use"
        ) from error
    addresses = [str(nameserver) for nameserver in configured.nameservers]
    if len(addresses) > 1:
        logger.info("using system nameserver %s, not its fallbacks %s", addresses[0], addresses[1:])
    return Resolver("system", addresses[0], configured.port)


def default_resolvers() -> tuple[Resolver, ...]:
    """Return the system's resolver followed by :data:`PUBLIC_RESOLVERS`.

    Returns
    -------
    tuple of Resolver
        The resolvers :func:`lookup_hosts` uses by default.

    Raises
    ------
    ResolverConfigurationError
        If the system has no nameserver configured.
    """
    return (system_resolver(), *PUBLIC_RESOLVERS)


def parse_resolver(text: str) -> Resolver:
    """Return the resolver that a name or an IP address stands for.

    Parameters
    ----------
    text : str
        ``"system"``, the name of one of :data:`PUBLIC_RESOLVERS`, or an IP address, which then
        also serves as the resolver's name.

    Returns
    -------
    Resolver
        The resolver.

    Raises
    ------
    ResolverConfigurationError
        If ``text`` is ``"system"`` and the system has no nameserver configured.
    ValueError
        If ``text`` is none of the above.
    """
    if text == "system":
        return system_resolver()
    known = {resolver.name: resolver for resolver in PUBLIC_RESOLVERS}
    if text in known:
        return known[text]
    try:
        return Resolver(text, text)
    except ValueError as error:
        names = ", ".join(["system", *known])
        raise ValueError(f"{text!r} is not an IP address or one of {names}") from error


def lookup_hosts(
    hosts: Iterable[str],
    *,
    resolvers: Sequence[Resolver] | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    concurrency: int = 8,
    max_rate: float = 20.0,
    max_timeouts: int = MAX_TIMEOUTS_IN_A_ROW,
) -> DnsReport:
    """Look up every host through every resolver.

    Each resolver gets each name and record type once, with no retry, and a query that fails is
    reported as such instead of being sent to another resolver.

    Parameters
    ----------
    hosts : Iterable of str
        Host names, as in :attr:`hartography.har.HostSummary.host`. Repeated hosts count once.
    resolvers : Sequence of Resolver, optional
        Resolvers to query, with distinct names. Defaults to :func:`default_resolvers`.
    timeout : float, default 3.0
        Seconds to wait for a reply. A truncated UDP reply is asked for again over TCP, with the
        same limit.
    concurrency : int, default 8
        Most queries in flight to each resolver.
    max_rate : float, default 20.0
        Most queries started per second to each resolver.
    max_timeouts : int, default 8
        Timeouts in a row after which a resolver is not asked again. Its remaining lookups get
        the outcome ``NOT_QUERIED``. With the default ``concurrency``, a resolver that never
        replies costs a little more than twice ``timeout``, however many hosts there are.

    Returns
    -------
    DnsReport
        The resolvers and one result per distinct host, in the order given.

    Raises
    ------
    ResolverConfigurationError
        If ``resolvers`` is not given and the system has no nameserver configured.
    ValueError
        If there are no resolvers, two share a name, or a limit is not positive.
    """
    chosen = default_resolvers() if resolvers is None else tuple(resolvers)
    if not chosen:
        raise ValueError("at least one resolver is needed")
    if len({resolver.name for resolver in chosen}) != len(chosen):
        raise ValueError("resolver names must be distinct")
    if timeout <= 0 or concurrency < 1 or max_rate <= 0 or max_timeouts < 1:
        raise ValueError("timeout, concurrency, max_rate and max_timeouts must be positive")
    names = {host: _parse_host(host) for host in hosts}
    clients = [
        _Client(resolver, timeout=timeout, max_rate=max_rate, max_timeouts=max_timeouts)
        for resolver in chosen
    ]
    pools = [ThreadPoolExecutor(max_workers=concurrency) for _ in clients]
    try:
        pending = {
            host: [
                (
                    client.resolver,
                    pool.submit(_lookup_addresses, client, name, dns.rdatatype.A),
                    pool.submit(_lookup_addresses, client, name, dns.rdatatype.AAAA),
                    pool.submit(_lookup_zone, client, name),
                )
                for client, pool in zip(clients, pools, strict=True)
            ]
            for host, name in names.items()
            if not isinstance(name, SkipReason)
        }
        looked_up = {
            host: tuple(
                ResolverResult(resolver, a.result(), aaaa.result(), authority.result())
                for resolver, a, aaaa, authority in futures
            )
            for host, futures in pending.items()
        }
    finally:
        for pool in pools:
            pool.shutdown(cancel_futures=True)
    return DnsReport(
        resolvers=chosen,
        timeout=timeout,
        hosts={
            host: HostDns(
                host=host,
                skipped=name if isinstance(name, SkipReason) else None,
                results=looked_up.get(host, ()),
                a_differs=address_sets_differ(result.a for result in looked_up.get(host, ())),
                aaaa_differs=address_sets_differ(result.aaaa for result in looked_up.get(host, ())),
            )
            for host, name in names.items()
        },
    )


def address_sets_differ(lookups: Iterable[AddressLookup]) -> bool | None:
    """Tell whether lookups of one name and type returned different address sets.

    "No data" and NXDOMAIN count as an empty set. The other outcomes say nothing about the
    addresses, so those lookups are left out.

    Parameters
    ----------
    lookups : Iterable of AddressLookup
        The same lookup made through several resolvers.

    Returns
    -------
    bool or None
        Whether the sets differ, or ``None`` with fewer than two sets to compare.
    """
    sets = [frozenset(lookup.addresses) for lookup in lookups if lookup.outcome in CONCLUSIVE]
    return len(set(sets)) > 1 if len(sets) > 1 else None


def dns_record(host: HostDns) -> dict[str, Any]:
    """Return one host's DNS as a JSON-ready dict.

    Parameters
    ----------
    host : HostDns
        The result to convert.

    Returns
    -------
    dict
        The fields except ``host``, with resolvers by name, lists for tuples, plain strings for
        enums and times as ISO 8601 in UTC.
    """
    record: dict[str, Any] = _json_ready(asdict(host))
    del record["host"]
    for result in record["results"]:
        result["resolver"] = result["resolver"]["name"]
    return record


def sources_record(report: DnsReport) -> dict[str, Any]:
    """Return how the lookups were made as a JSON-ready dict.

    Parameters
    ----------
    report : DnsReport
        The results.

    Returns
    -------
    dict
        ``timeout`` in seconds and ``resolvers``: the name, address and port of each, and how
        many of its lookups had each outcome.
    """
    return {
        "timeout": report.timeout,
        "resolvers": [
            asdict(resolver)
            | {
                "outcomes": {
                    outcome.value: count
                    for outcome, count in sorted(report.outcomes(resolver).items())
                }
            }
            for resolver in report.resolvers
        ],
    }


def _json_ready(value: Any) -> Any:
    """Convert nested containers, enums and times to JSON types.

    Parameters
    ----------
    value : Any
        A value from :func:`dataclasses.asdict`.

    Returns
    -------
    Any
        The converted value.
    """
    if isinstance(value, dict):
        return {key: _json_ready(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_json_ready(item) for item in value]
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, StrEnum):
        return value.value
    return value


def _parse_host(host: str) -> dns.name.Name | SkipReason:
    """Return a host as an absolute DNS name, or why it has none.

    Parameters
    ----------
    host : str
        A host name or IP address.

    Returns
    -------
    dns.name.Name or SkipReason
        The name in lower case, or the reason it cannot be looked up.
    """
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        return SkipReason.IP_ADDRESS
    try:
        name = dns.name.from_text(host).canonicalize()
    except dns.exception.DNSException:
        return SkipReason.INVALID_NAME
    if name == dns.name.root:
        return SkipReason.INVALID_NAME
    return SkipReason.LOCALHOST if name.is_subdomain(LOCALHOST) else name


def _name_text(name: dns.name.Name) -> str:
    """Return a name in lower case without the final dot.

    Parameters
    ----------
    name : dns.name.Name
        An absolute name.

    Returns
    -------
    str
        The name, or ``"."`` for the root.
    """
    return name.canonicalize().to_text(omit_final_dot=True)


def _target_text(record: dns.rdata.Rdata) -> str:
    """Return the name a CNAME or NS record points to.

    Parameters
    ----------
    record : dns.rdata.Rdata
        A CNAME or NS record.

    Returns
    -------
    str
        The target in lower case without the final dot.
    """
    return _name_text(dns.name.from_text(record.to_text()))


def _lookup_addresses(
    client: _Client, name: dns.name.Name, record_type: dns.rdatatype.RdataType
) -> AddressLookup:
    """Look up the addresses of a name and the CNAME chain that leads to them.

    Parameters
    ----------
    client : _Client
        Client of the resolver to ask.
    name : dns.name.Name
        Absolute name to look up.
    record_type : dns.rdatatype.RdataType
        ``A`` or ``AAAA``.

    Returns
    -------
    AddressLookup
        The addresses, or the reason there are none.
    """
    reply = client.query(name, record_type)
    if isinstance(reply, _Failure):
        return AddressLookup(reply.outcome, (), (), None, reply.queried_at, reply.detail)
    try:
        chaining = reply.message.resolve_chaining()
    except dns.exception.DNSException as error:
        detail = f"{type(error).__name__}: {error}"
        return AddressLookup(Outcome.ERROR, (), (), None, reply.queried_at, detail)
    chain = tuple(
        CnameRecord(_name_text(rrset.name), _target_text(rrset[0]), rrset.ttl)
        for rrset in chaining.cnames
    )
    if chaining.answer is None:
        is_missing = reply.message.rcode() == dns.rcode.NXDOMAIN
        outcome = Outcome.NXDOMAIN if is_missing else Outcome.NO_DATA
        return AddressLookup(outcome, chain, (), None, reply.queried_at, None)
    addresses = sorted(
        {ipaddress.ip_address(record.to_text()) for record in chaining.answer}, key=int
    )
    return AddressLookup(
        outcome=Outcome.ANSWER,
        cname_chain=chain,
        addresses=tuple(str(address) for address in addresses),
        ttl=chaining.answer.ttl,
        queried_at=reply.queried_at,
        detail=None,
    )


def _lookup_zone(client: _Client, name: dns.name.Name) -> ZoneLookup:
    """Walk up from a name to the first ancestor that has its own NS records.

    NS records of a CNAME's target do not count, because they belong to another zone. The walk
    stops at the first query that fails: going on could report a parent of the real zone.

    Parameters
    ----------
    client : _Client
        Client of the resolver to ask.
    name : dns.name.Name
        Absolute name to start from.

    Returns
    -------
    ZoneLookup
        The zone and its nameservers, or where and why the walk stopped.
    """
    current = name
    while True:
        reply = client.query(current, dns.rdatatype.NS)
        if isinstance(reply, _Failure):
            reason = f"NS {_name_text(current)}"
            if reply.detail is not None:
                reason = f"{reason}: {reply.detail}"
            return ZoneLookup(reply.outcome, None, (), None, reply.queried_at, reason)
        for rrset in reply.message.answer:
            if rrset.name == current and rrset.rdtype == dns.rdatatype.NS:
                return ZoneLookup(
                    outcome=Outcome.ANSWER,
                    zone=_name_text(current),
                    nameservers=tuple(sorted(_target_text(record) for record in rrset)),
                    ttl=rrset.ttl,
                    queried_at=reply.queried_at,
                    detail=None,
                )
        if current == dns.name.root:
            return ZoneLookup(
                Outcome.NO_DATA, None, (), None, reply.queried_at, "no NS records up to the root"
            )
        current = current.parent()

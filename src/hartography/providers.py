"""Say which CDN or cloud served each request, and on what evidence."""

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from hartography.dns import DnsReport
from hartography.har import Traffic, answered, request_host, server_ip, share_traffic
from hartography.routing import AddressOrigin, RoutingReport
from hartography.rules import ListedNetwork, Rules


class ProviderBasis(StrEnum):
    """What the provider of a request rests on."""

    ADDRESS = "address"
    MULTIPLE_PROVIDERS = "multiple_providers"
    SUGGESTED_ONLY = "suggested_only"
    NO_RULE = "no_rule"
    NO_PREFIX = "no_prefix"
    NO_ADDRESS = "no_address"


class EvidenceKind(StrEnum):
    """Where a piece of evidence was seen."""

    ORIGIN_AS = "origin_as"
    HOST_NAME = "host_name"
    CNAME = "cname"
    RESPONSE_HEADER = "response_header"


@dataclass(frozen=True)
class Evidence:
    """One observation that points to a provider.

    Attributes
    ----------
    kind : EvidenceKind
        Where it was seen.
    value : str
        The AS number, the host name, the CNAME target or the header's name. A header's value is
        left out: some name the provider's location nearest to the user.
    provider : ListedNetwork
        The provider it points to.
    service : str or None
        The provider's product, if the observation names one.
    """

    kind: EvidenceKind
    value: str
    provider: ListedNetwork
    service: str | None


@dataclass(frozen=True)
class ProviderMatch:
    """The provider of one request.

    Attributes
    ----------
    basis : ProviderBasis
        What the result rests on.
    providers : tuple of ListedNetwork
        Who the server's address belongs to: one for ``ADDRESS``, several for
        ``MULTIPLE_PROVIDERS``, otherwise none.
    suggested : tuple of ListedNetwork
        Providers that only names or headers point to, or that originate the prefix together with
        an AS that has no rule.
    """

    basis: ProviderBasis
    providers: tuple[ListedNetwork, ...]
    suggested: tuple[ListedNetwork, ...]

    @property
    def conflict(self) -> bool:
        """Whether the evidence points to more than the address does, or to several providers."""
        return bool(self.suggested) and (bool(self.providers) or len(self.suggested) > 1)


@dataclass(frozen=True)
class ProviderShare:
    """The part of a page, or of a host, with the same provider.

    Attributes
    ----------
    match : ProviderMatch
        The provider. In the shares of the page, ``suggested`` is empty unless the basis is
        ``SUGGESTED_ONLY``; ``suggestions`` has the rest.
    traffic : Traffic
        Requests and bytes, with their shares of the page or of the host.
    suggestions : Mapping of ListedNetwork to int
        Requests in which each provider was suggested without owning the address.
    conflicting_requests : int
        Requests with conflicting evidence.
    evidence : Mapping of Evidence to int
        Requests that carried each piece of evidence.
    """

    match: ProviderMatch
    traffic: Traffic
    suggestions: Mapping[ListedNetwork, int]
    conflicting_requests: int
    evidence: Mapping[Evidence, int]


@dataclass(frozen=True)
class ProviderReport:
    """Providers of one capture.

    Attributes
    ----------
    rules : Rules
        The rules that were applied.
    shares : list of ProviderShare
        Requests and bytes per provider, the most bytes first. Every request that got a response
        counts in exactly one.
    hosts : Mapping of str to list of ProviderShare
        The same for the requests of each host.
    """

    rules: Rules
    shares: list[ProviderShare]
    hosts: Mapping[str, list[ProviderShare]]

    def to_records(self) -> list[dict[str, Any]]:
        """Return the shares of the page, JSON-ready.

        Returns
        -------
        list of dict
            One record per share, with fractions of the page's requests and bytes.
        """
        return [
            {
                **_share_record(share),
                "request_share": share.traffic.request_share,
                "byte_share": share.traffic.byte_share,
            }
            for share in self.shares
        ]

    def host_records(self, host: str) -> list[dict[str, Any]]:
        """Return the providers of one host with their evidence, JSON-ready.

        Parameters
        ----------
        host : str
            A host of the page.

        Returns
        -------
        list of dict
            One record per distinct result; empty if the host never responded.
        """
        return [
            {
                **_share_record(share),
                "evidence": [
                    {
                        "kind": evidence.kind.value,
                        "value": evidence.value,
                        "provider": evidence.provider.network_id,
                        "service": evidence.service,
                        "requests": count,
                    }
                    for evidence, count in share.evidence.items()
                ],
            }
            for share in self.hosts.get(host, [])
        ]


def match_provider(
    entry: Mapping[str, Any],
    origin: AddressOrigin | None,
    cname_targets: Iterable[str],
    rules: Rules,
) -> tuple[ProviderMatch, tuple[Evidence, ...]]:
    """Decide which provider served one request.

    Only the address decides. It belongs to a provider when every AS that originates its prefix
    is listed as one. The host name, the CNAME chain and the response headers can suggest a
    provider and can conflict with the address, but never replace it.

    Parameters
    ----------
    entry : Mapping
        A HAR entry that got a response.
    origin : AddressOrigin or None
        Origin of the entry's server address, or ``None`` when the HAR has no address.
    cname_targets : Iterable of str
        Names in the CNAME chain of the host, as looked up after the page loaded.
    rules : Rules
        The rules to apply.

    Returns
    -------
    tuple of ProviderMatch and tuple of Evidence
        The result, and everything that points to a provider.
    """
    ases = origin.ases if origin else ()
    address_evidence = [
        Evidence(EvidenceKind.ORIGIN_AS, f"AS{system.asn}", network, None)
        for system in ases
        if (network := _provider_of(system.asn, rules))
    ]
    evidence = tuple(dict.fromkeys([*address_evidence, *_hints(entry, cname_targets, rules)]))
    owners = (
        _distinct(item.provider for item in address_evidence)
        if len(address_evidence) == len(ases)
        else ()
    )
    suggested = tuple(
        network
        for network in _distinct(item.provider for item in evidence)
        if network not in owners
    )
    if owners:
        basis = ProviderBasis.ADDRESS if len(owners) == 1 else ProviderBasis.MULTIPLE_PROVIDERS
    elif suggested:
        basis = ProviderBasis.SUGGESTED_ONLY
    elif origin is None:
        basis = ProviderBasis.NO_ADDRESS
    elif origin.prefix is None:
        basis = ProviderBasis.NO_PREFIX
    else:
        basis = ProviderBasis.NO_RULE
    return ProviderMatch(basis, owners, suggested), evidence


def identify_providers(
    entries: Iterable[Mapping[str, Any]],
    routing: RoutingReport,
    dns: DnsReport | None,
    rules: Rules,
) -> ProviderReport:
    """Find the provider of every request of a page.

    Parameters
    ----------
    entries : Iterable of Mapping
        The ``log.entries`` of a HAR document.
    routing : RoutingReport
        Origins of the server addresses in ``entries``.
    dns : DnsReport or None
        DNS of the hosts, or ``None`` when it was not looked up; CNAME evidence is then missing.
    rules : Rules
        The rules to apply.

    Returns
    -------
    ProviderReport
        Shares of the page and of each host.
    """
    results = []
    for entry in answered(entries):
        host = request_host(entry) or ""
        address = server_ip(entry)
        origin = routing.origins[address] if address is not None else None
        results.append(
            (host, entry, *match_provider(entry, origin, _cname_targets(host, dns), rules))
        )
    hosts = {}
    for host in dict.fromkeys(result[0] for result in results):
        hosts[host] = _provider_shares(
            (match, entry, match, evidence)
            for name, entry, match, evidence in results
            if name == host
        )
    page = _provider_shares(
        (_page_group(match), entry, match, evidence) for _, entry, match, evidence in results
    )
    return ProviderReport(rules=rules, shares=page, hosts=hosts)


def _page_group(match: ProviderMatch) -> ProviderMatch:
    """Return the row of the page's shares that a result belongs to.

    Parameters
    ----------
    match : ProviderMatch
        Result for one request.

    Returns
    -------
    ProviderMatch
        The result without its suggestions when the address has an owner.
    """
    return ProviderMatch(match.basis, match.providers, ()) if match.providers else match


def _provider_shares(
    results: Iterable[tuple[ProviderMatch, Mapping[str, Any], ProviderMatch, tuple[Evidence, ...]]],
) -> list[ProviderShare]:
    """Add up requests, bytes, suggestions and evidence per group.

    Parameters
    ----------
    results : Iterable of tuple
        For each request: its group, the HAR entry, its own result and its evidence.

    Returns
    -------
    list of ProviderShare
        The most bytes first.
    """
    rows = list(results)
    shares = []
    for group, traffic in share_traffic((row[0], row[1]) for row in rows).items():
        members = [(match, evidence) for key, _, match, evidence in rows if key == group]
        shares.append(
            ProviderShare(
                match=group,
                traffic=traffic,
                suggestions=Counter(network for match, _ in members for network in match.suggested),
                conflicting_requests=sum(match.conflict for match, _ in members),
                evidence=Counter(item for _, evidence in members for item in evidence),
            )
        )
    return shares


def _hints(
    entry: Mapping[str, Any], cname_targets: Iterable[str], rules: Rules
) -> Iterable[Evidence]:
    """Yield the evidence in the names and headers of one request.

    Parameters
    ----------
    entry : Mapping
        A HAR entry.
    cname_targets : Iterable of str
        Names in the CNAME chain of the host.
    rules : Rules
        The rules to apply.

    Yields
    ------
    Evidence
        One per rule that matches.
    """
    names = [(EvidenceKind.HOST_NAME, request_host(entry) or "")]
    names += [(EvidenceKind.CNAME, target) for target in cname_targets]
    for kind, name in names:
        for suffix in rules.suffixes:
            if suffix.matches(name):
                yield Evidence(kind, name, suffix.provider, suffix.service)
    for header in entry.get("response", {}).get("headers", []):
        for rule in rules.headers:
            if rule.matches(header["name"], header["value"]):
                yield Evidence(
                    EvidenceKind.RESPONSE_HEADER, rule.header, rule.provider, rule.service
                )


def _cname_targets(host: str, dns: DnsReport | None) -> list[str]:
    """Return every name that the CNAME chains of a host lead to.

    Parameters
    ----------
    host : str
        A host of the page.
    dns : DnsReport or None
        DNS of the hosts.

    Returns
    -------
    list of str
        Distinct targets over all resolvers, for A and AAAA; empty without ``dns``.
    """
    results = dns.hosts[host].results if dns else ()
    return list(
        dict.fromkeys(
            alias.target
            for result in results
            for lookup in (result.a, result.aaaa)
            for alias in lookup.cname_chain
        )
    )


def _provider_of(asn: int, rules: Rules) -> ListedNetwork | None:
    """Return the provider that runs an AS.

    Parameters
    ----------
    asn : int
        AS number.
    rules : Rules
        The rules to apply.

    Returns
    -------
    ListedNetwork or None
        ``None`` if the AS is not listed, or is listed as something other than a provider.
    """
    network = rules.networks.get(asn)
    return network if network and network.provider_kinds else None


def _distinct(networks: Iterable[ListedNetwork]) -> tuple[ListedNetwork, ...]:
    """Drop repeated networks and sort the rest by name, so that equal sets compare equal.

    Parameters
    ----------
    networks : Iterable of ListedNetwork
        The networks.

    Returns
    -------
    tuple of ListedNetwork
        Each one once.
    """
    return tuple(sorted(set(networks), key=lambda network: network.name.casefold()))


def _share_record(share: ProviderShare) -> dict[str, Any]:
    """Return the fields that the page's and the hosts' records have in common.

    Parameters
    ----------
    share : ProviderShare
        The share to convert.

    Returns
    -------
    dict
        JSON-ready fields.
    """
    return {
        "basis": share.match.basis.value,
        "providers": [_provider_record(network) for network in share.match.providers],
        "suggested": [
            {**_provider_record(network), "requests": count}
            for network, count in share.suggestions.items()
        ],
        "conflicting_requests": share.conflicting_requests,
        "requests": share.traffic.requests,
        "transfer_bytes": share.traffic.transfer_bytes,
    }


def _provider_record(network: ListedNetwork) -> dict[str, Any]:
    """Return a provider as a JSON-ready dict.

    Parameters
    ----------
    network : ListedNetwork
        The provider.

    Returns
    -------
    dict
        Its identifier, name and kinds.
    """
    return {
        "id": network.network_id,
        "name": network.name,
        "kinds": list(network.provider_kinds),
    }

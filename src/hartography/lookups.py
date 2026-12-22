"""Find the ASes of the addresses that DNS lookups and TLS probes gave, apart from the HAR."""

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

from hartography.dns import DnsReport
from hartography.routing import AddressOrigin, RoutingData
from hartography.tls import TlsReport


class LookupSource(StrEnum):
    """Which of Hartography's own lookups gave an address."""

    DNS = "dns"
    TLS_PROBE = "tls_probe"


@dataclass(frozen=True)
class LookupAddress:
    """An address of a host that Hartography found by itself.

    It is not evidence of who served a request, so it counts in no share of requests or bytes.

    Attributes
    ----------
    origin : AddressOrigin
        The address and who originates its prefix.
    sources : tuple of LookupSource
        The lookups that gave it.
    """

    origin: AddressOrigin
    sources: tuple[LookupSource, ...]


def locate_lookups(
    routing: RoutingData, hosts: Iterable[str], dns: DnsReport | None, tls: TlsReport | None
) -> dict[str, tuple[LookupAddress, ...]]:
    """Look up the origin of every address that DNS and the TLS probes gave.

    Parameters
    ----------
    routing : RoutingData
        Prefix-to-AS table and organizations.
    hosts : Iterable of str
        The hosts of the capture.
    dns : DnsReport or None
        DNS of the hosts, or ``None`` when it was not looked up.
    tls : TlsReport or None
        Hartography's own TLS handshakes, or ``None`` when they were not made.

    Returns
    -------
    dict
        The distinct addresses of each host, those of DNS first.
    """
    found: dict[str, dict[str, dict[LookupSource, None]]] = {}
    for host in hosts:
        addresses = found.setdefault(host, {})
        for result in dns.hosts[host].results if dns else ():
            for address in (*result.a.addresses, *result.aaaa.addresses):
                addresses.setdefault(address, {})[LookupSource.DNS] = None
        for probe in tls.for_host(host) if tls else ():
            if probe.ip is not None:
                addresses.setdefault(probe.ip, {})[LookupSource.TLS_PROBE] = None
    origins = routing.locate(address for addresses in found.values() for address in addresses)
    return {
        host: tuple(
            LookupAddress(origins[address], tuple(sources))
            for address, sources in addresses.items()
        )
        for host, addresses in found.items()
    }

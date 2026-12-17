"""Say who controls the network behind each request: a state, a global, a local or another firm."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from hartography.as2org import Organization
from hartography.har import Traffic, answered, request_host, server_ip, share_traffic
from hartography.routing import AddressOrigin, AutonomousSystem, RoutingReport
from hartography.rules import ListedControl, ListedNetwork, Rules


class Control(StrEnum):
    """Who controls a network, seen from the country that the site serves."""

    STATE = "state"
    GLOBAL = "global"
    LOCAL = "local"
    REGIONAL = "regional"
    FOREIGN_NOT_CLASSIFIED = "foreign_not_classified"
    UNKNOWN = "unknown"


class UnknownReason(StrEnum):
    """Why the control of a network is unknown."""

    NO_ADDRESS = "no_address"
    NO_PREFIX = "no_prefix"
    ORIGIN_ASES_DIFFER = "origin_ases_differ"
    SITE_COUNTRY_UNKNOWN = "site_country_unknown"
    REGISTRATION_COUNTRY_UNKNOWN = "registration_country_unknown"


class CountrySource(StrEnum):
    """Where the country of the site comes from, or why it has none."""

    OPTION = "option"
    CCTLD = "cctld"
    GENERIC_CCTLD = "generic_cctld"
    NOT_A_CCTLD = "not_a_cctld"


@dataclass(frozen=True)
class SiteCountry:
    """The country that a site serves.

    Attributes
    ----------
    country : str or None
        ISO 3166-1 alpha-2 code, or ``None`` when it is unknown.
    source : CountrySource
        Where it comes from, or why it is unknown.
    tld : str or None
        Last label of the page's host name, or ``None`` if the page has no host name.
    """

    country: str | None
    source: CountrySource
    tld: str | None


@dataclass(frozen=True)
class ControlVerdict:
    """A control category with what is needed to read it.

    Attributes
    ----------
    control : Control
        The category.
    state : str or None
        Country whose state controls the network, for ``STATE``; otherwise ``None``.
    reason : UnknownReason or None
        Why the category is unknown, for ``UNKNOWN``; otherwise ``None``.
    """

    control: Control
    state: str | None = None
    reason: UnknownReason | None = None


@dataclass(frozen=True)
class AsControl:
    """Control of one AS.

    Attributes
    ----------
    asn : int
        AS number.
    name : str or None
        Name in the rules file, else the organization's name in AS2Org, else ``None``.
    verdict : ControlVerdict
        The category.
    listed : ListedNetwork or None
        Entry of the rules file that decided the category, or ``None`` if none did.
    registration_country : str or None
        Country where AS2Org says the organization is registered.
    """

    asn: int
    name: str | None
    verdict: ControlVerdict
    listed: ListedNetwork | None
    registration_country: str | None


@dataclass(frozen=True)
class ControlShare:
    """The part of a page, or of a host, under the same control.

    Attributes
    ----------
    verdict : ControlVerdict
        The category.
    ases : tuple of AsControl
        ASes of the addresses that answered, sorted by number.
    traffic : Traffic
        Requests and bytes, with their shares of the page or of the host.
    """

    verdict: ControlVerdict
    ases: tuple[AsControl, ...]
    traffic: Traffic


@dataclass(frozen=True)
class ControlReport:
    """Control of the networks of one capture.

    Attributes
    ----------
    site : SiteCountry
        The country that ``local`` refers to.
    shares : list of ControlShare
        Requests and bytes per category, the most bytes first. Every request that got a response
        counts in exactly one.
    hosts : Mapping of str to list of ControlShare
        The same for the requests of each host.
    """

    site: SiteCountry
    shares: list[ControlShare]
    hosts: Mapping[str, list[ControlShare]]

    def site_record(self) -> dict[str, str | None]:
        """Return the country of the site, JSON-ready.

        Returns
        -------
        dict
            ``country``, ``source`` and ``tld``.
        """
        return {
            "country": self.site.country,
            "source": self.site.source.value,
            "tld": self.site.tld,
        }

    def to_records(self) -> list[dict[str, Any]]:
        """Return the shares of the page, JSON-ready.

        Returns
        -------
        list of dict
            One record per category, with fractions of the page's requests and bytes.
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
        """Return who controls the networks of one host, JSON-ready.

        Parameters
        ----------
        host : str
            A host of the page.

        Returns
        -------
        list of dict
            One record per category; empty if the host never responded.
        """
        return [_share_record(share) for share in self.hosts.get(host, [])]


def parse_country(text: str, rules: Rules) -> str:
    """Read a country given by the user.

    Parameters
    ----------
    text : str
        ISO 3166-1 alpha-2 code, in any case.
    rules : Rules
        The rules, which hold the valid codes.

    Returns
    -------
    str
        The code in upper case.

    Raises
    ------
    ValueError
        If it is not an ISO code.
    """
    code = text.strip().upper()
    if code in rules.country_codes:
        return code
    meant = rules.cctld_exceptions.get(code.lower())
    hint = f"; did you mean {meant}?" if meant else ""
    raise ValueError(f"{text!r} is not a two-letter ISO 3166-1 country code{hint}")


def site_country(host: str | None, rules: Rules, *, chosen: str | None = None) -> SiteCountry:
    """Decide which country a site serves.

    Parameters
    ----------
    host : str or None
        Host name of the page, or ``None`` if it has none.
    rules : Rules
        The rules, which say which country-code domains are used generically.
    chosen : str or None, default None
        Country given by the user, which takes precedence.

    Returns
    -------
    SiteCountry
        The country, or why the host name does not tell it.
    """
    tld = host.rstrip(".").rpartition(".")[2].lower() if host else None
    if chosen is not None:
        return SiteCountry(chosen, CountrySource.OPTION, tld)
    if tld in rules.generic_cctlds:
        return SiteCountry(None, CountrySource.GENERIC_CCTLD, tld)
    country = rules.cctld_exceptions.get(tld, tld.upper()) if tld else None
    if country not in rules.country_codes:
        return SiteCountry(None, CountrySource.NOT_A_CCTLD, tld)
    return SiteCountry(country, CountrySource.CCTLD, tld)


def control_of_as(
    system: AutonomousSystem, organization: Organization | None, site: SiteCountry, rules: Rules
) -> AsControl:
    """Decide who controls one AS.

    The order is state, global, local, regional: a global network is global even where it is
    registered, and a network that a state runs is never local.

    Parameters
    ----------
    system : AutonomousSystem
        The AS.
    organization : Organization or None
        Its organization in AS2Org, if it has one.
    site : SiteCountry
        The country that the site serves.
    rules : Rules
        The lists of state, global and regional networks.

    Returns
    -------
    AsControl
        The category and what it rests on.
    """
    entry = rules.networks.get(system.asn)
    registered = organization.registration_country if organization else None
    if registered not in rules.country_codes:
        registered = None
    used: ListedNetwork | None = None
    if entry and entry.control is ListedControl.STATE:
        verdict, used = ControlVerdict(Control.STATE, state=entry.country), entry
    elif entry and entry.control is ListedControl.GLOBAL:
        verdict, used = ControlVerdict(Control.GLOBAL), entry
    elif registered is None:
        verdict = _unknown(UnknownReason.REGISTRATION_COUNTRY_UNKNOWN)
    elif site.country is None:
        verdict = _unknown(UnknownReason.SITE_COUNTRY_UNKNOWN)
    elif registered == site.country:
        verdict = ControlVerdict(Control.LOCAL)
    elif entry:
        verdict, used = ControlVerdict(Control.REGIONAL), entry
    else:
        verdict = ControlVerdict(Control.FOREIGN_NOT_CLASSIFIED)
    return AsControl(
        asn=system.asn,
        name=entry.name if entry else organization.name if organization else None,
        verdict=verdict,
        listed=used,
        registration_country=registered,
    )


def classify_control(
    entries: Iterable[Mapping[str, Any]], routing: RoutingReport, site: SiteCountry, rules: Rules
) -> ControlReport:
    """Find who controls the network behind every request of a page.

    Parameters
    ----------
    entries : Iterable of Mapping
        The ``log.entries`` of a HAR document.
    routing : RoutingReport
        Origins of the server addresses in ``entries``, and the organizations of their ASes.
    site : SiteCountry
        The country that the site serves.
    rules : Rules
        The lists of state, global and regional networks.

    Returns
    -------
    ControlReport
        Shares of the page and of each host.
    """
    results = []
    for entry in answered(entries):
        address = server_ip(entry)
        origin = routing.origins[address] if address is not None else None
        ases = tuple(
            control_of_as(system, routing.as_organizations.get(system.asn), site, rules)
            for system in (origin.ases if origin else ())
        )
        results.append((request_host(entry) or "", entry, _combine(origin, ases), ases))
    hosts = {
        host: _control_shares(result for result in results if result[0] == host)
        for host in dict.fromkeys(result[0] for result in results)
    }
    return ControlReport(site=site, shares=_control_shares(results), hosts=hosts)


def _combine(origin: AddressOrigin | None, ases: tuple[AsControl, ...]) -> ControlVerdict:
    """Return the control of an address from that of every AS that originates its prefix.

    Parameters
    ----------
    origin : AddressOrigin or None
        Origin of the address, or ``None`` when the HAR has no address.
    ases : tuple of AsControl
        Control of each origin AS.

    Returns
    -------
    ControlVerdict
        The category that all the ASes share, or unknown: CAIDA does not rank them.
    """
    if origin is None:
        return _unknown(UnknownReason.NO_ADDRESS)
    if not ases:
        return _unknown(UnknownReason.NO_PREFIX)
    verdicts = {system.verdict for system in ases}
    return verdicts.pop() if len(verdicts) == 1 else _unknown(UnknownReason.ORIGIN_ASES_DIFFER)


def _unknown(reason: UnknownReason) -> ControlVerdict:
    """Return the verdict for a network whose control is unknown.

    Parameters
    ----------
    reason : UnknownReason
        Why it is unknown.

    Returns
    -------
    ControlVerdict
        ``UNKNOWN`` with the reason.
    """
    return ControlVerdict(Control.UNKNOWN, reason=reason)


def _control_shares(
    results: Iterable[tuple[str, Mapping[str, Any], ControlVerdict, tuple[AsControl, ...]]],
) -> list[ControlShare]:
    """Add up requests and bytes per category.

    Parameters
    ----------
    results : Iterable of tuple
        For each request: its host, the HAR entry, its category and its origin ASes.

    Returns
    -------
    list of ControlShare
        The most bytes first.
    """
    rows = list(results)
    return [
        ControlShare(
            verdict=verdict,
            ases=tuple(
                sorted(
                    {system for _, _, key, ases in rows if key == verdict for system in ases},
                    key=lambda system: system.asn,
                )
            ),
            traffic=traffic,
        )
        for verdict, traffic in share_traffic((row[2], row[1]) for row in rows).items()
    ]


def _share_record(share: ControlShare) -> dict[str, Any]:
    """Return the fields that the page's and the hosts' records have in common.

    Parameters
    ----------
    share : ControlShare
        The share to convert.

    Returns
    -------
    dict
        JSON-ready fields.
    """
    return {
        "control": share.verdict.control.value,
        "state": share.verdict.state,
        "unknown_reason": share.verdict.reason.value if share.verdict.reason else None,
        "requests": share.traffic.requests,
        "transfer_bytes": share.traffic.transfer_bytes,
        "ases": [
            {
                "asn": system.asn,
                "name": system.name,
                "control": system.verdict.control.value,
                "registration_country": system.registration_country,
                "list_entry": system.listed.network_id if system.listed else None,
                "list_source": system.listed.control_source if system.listed else None,
                "list_checked": system.listed.checked.isoformat() if system.listed else None,
            }
            for system in share.ases
        ],
    }

"""Map server addresses to AS numbers and organizations, and share traffic among them."""

import logging
import os
import re
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from originet import Table

from hartography.as2org import (
    INDEX_MAX_AGE_SECONDS,
    AsOrganizations,
    Organization,
    OrgSource,
    RoutingDataError,
    UpdateCheck,
    load_as_organizations,
)
from hartography.borges import load_borges
from hartography.har import answered, entry_bytes, server_ip

logger = logging.getLogger(__name__)

DATASETS = ("routeviews-prefix2as", "routeviews6-prefix2as")

_SNAPSHOT_FILE = re.compile(r"routeviews-rv[26]-(\d{8})-\d{4}\.pfx2as\.gz")


@dataclass(frozen=True)
class AutonomousSystem:
    """An AS number and its name.

    Attributes
    ----------
    asn : int
        AS number.
    name : str or None
        Name in AS2Org, such as ``"CLOUDFLARENET"``, or ``None`` when it has none.
    """

    asn: int
    name: str | None


@dataclass(frozen=True)
class AddressOrigin:
    """Who originates the prefix that covers one server address.

    Attributes
    ----------
    address : str
        The IP address.
    prefix : str or None
        Longest matching prefix, or ``None`` when no prefix covers the address.
    origins : str or None
        Origin field of that prefix as CAIDA writes it: one AS number, several joined with
        ``_`` (the prefix is announced by several ASes) or several joined with ``,`` (an AS
        set). ``None`` when no prefix covers the address.
    ases : tuple of AutonomousSystem
        The ASes in ``origins``.
    organizations : tuple of Organization
        Distinct known organizations of ``ases``, in the same order.
    asns_without_organization : tuple of int
        AS numbers in ``ases`` for which the chosen dataset has no named organization.
    """

    address: str
    prefix: str | None
    origins: str | None
    ases: tuple[AutonomousSystem, ...]
    organizations: tuple[Organization, ...]
    asns_without_organization: tuple[int, ...]


class Attribution(StrEnum):
    """What a request can be attributed to, from the address that answered it."""

    ORGANIZATION = "organization"
    MULTIPLE_ORGANIZATIONS = "multiple_organizations"
    UNKNOWN_ORGANIZATION = "unknown_organization"
    NO_PREFIX = "no_prefix"
    NO_ADDRESS = "no_address"


@dataclass(frozen=True)
class OrganizationShare:
    """The part of a page that one organization served.

    Attributes
    ----------
    attribution : Attribution
        What the row stands for; every request counts in exactly one row. With
        ``UNKNOWN_ORGANIZATION``, there is one row per set of origin ASes.
    organizations : tuple of Organization
        The organization, or all of them for ``MULTIPLE_ORGANIZATIONS``; otherwise empty.
    ases : tuple of AutonomousSystem
        ASes of the addresses in the row, sorted by number.
    requests : int
        Requests that got a response.
    transfer_bytes : int
        Bytes received, as counted per host.
    request_share : float or None
        Fraction of all requests that got a response, or ``None`` when there are none.
    byte_share : float or None
        Fraction of all bytes, or ``None`` when no bytes were received.
    """

    attribution: Attribution
    organizations: tuple[Organization, ...]
    ases: tuple[AutonomousSystem, ...]
    requests: int
    transfer_bytes: int
    request_share: float | None
    byte_share: float | None


@dataclass(frozen=True)
class RoutingReport:
    """Routing results for one capture.

    Attributes
    ----------
    sources : dict
        The datasets used, JSON-ready.
    origins : Mapping of str to AddressOrigin
        Origin of every server address in the capture.
    shares : list of OrganizationShare
        Requests and bytes per organization, the most bytes first.
    as_organizations : Mapping of int to Organization
        Organization that registered each origin AS, from AS2Org whatever dataset the shares
        use, for the ASes that have one.
    """

    sources: dict[str, Any]
    origins: Mapping[str, AddressOrigin]
    shares: list[OrganizationShare]
    as_organizations: Mapping[int, Organization]


class RoutingData:
    """A prefix-to-AS table and an AS-to-organization mapping, loaded in memory.

    Parameters
    ----------
    table : originet.Table
        Prefix-to-AS table.
    registrations : AsOrganizations
        AS2Org release: AS names, and who registered each AS and in which country.
    prefix_check : UpdateCheck
        Whether newer prefix-to-AS snapshots were looked for.
    organizations : AsOrganizations or None, default None
        Dataset that traffic is shared out by, or ``None`` for ``registrations``. An AS that it
        lacks has no organization, even if ``registrations`` has one.
    """

    def __init__(
        self,
        table: Table,
        registrations: AsOrganizations,
        prefix_check: UpdateCheck = UpdateCheck.OK,
        organizations: AsOrganizations | None = None,
    ) -> None:
        self._table = table
        self._registrations = registrations
        self._prefix_check = prefix_check
        self._organizations = organizations or registrations

    def sources(self) -> dict[str, Any]:
        """Describe the snapshots in use, so that a lookup can be repeated.

        Returns
        -------
        dict
            ``prefix_to_as``, one record per address family, ``as_to_organization``, the dataset
            that names the organizations, ``as_registration``, the AS2Org release that gives AS
            names and registration countries, and ``update_check``, which says for each of them
            whether a newer one was looked for (``"ok"``, ``"failed"`` or ``"skipped"``).
        """
        return {
            "prefix_to_as": [dict(snapshot) for snapshot in self._table.snapshots],
            "as_to_organization": _release_record(self._organizations),
            "as_registration": _release_record(self._registrations),
            "update_check": {
                "prefix_to_as": self._prefix_check.value,
                "as_to_organization": self._organizations.update_check.value,
                "as_registration": self._registrations.update_check.value,
            },
        }

    def locate(self, addresses: Iterable[str]) -> dict[str, AddressOrigin]:
        """Look up the origin of each address.

        Parameters
        ----------
        addresses : Iterable of str
            IP addresses; duplicates are looked up once.

        Returns
        -------
        dict
            One :class:`AddressOrigin` per distinct address.
        """
        distinct = list(dict.fromkeys(addresses))
        matches = self._table.lookup_many([address.partition("%")[0] for address in distinct])
        known = self._organizations.organizations
        origins = {}
        for address, match in zip(distinct, matches, strict=True):
            asns = tuple(match.asns()) if match else ()
            origins[address] = AddressOrigin(
                address=address,
                prefix=match.prefix if match else None,
                origins=match.origins if match else None,
                ases=tuple(
                    AutonomousSystem(asn, self._registrations.as_names.get(asn)) for asn in asns
                ),
                organizations=tuple(dict.fromkeys(known[asn] for asn in asns if asn in known)),
                asns_without_organization=tuple(asn for asn in asns if asn not in known),
            )
        return origins

    def report(self, entries: Iterable[Mapping[str, Any]]) -> RoutingReport:
        """Look up every server address of a HAR and share its traffic per organization.

        Parameters
        ----------
        entries : Iterable of Mapping
            The ``log.entries`` of a HAR document.

        Returns
        -------
        RoutingReport
            Sources, origins and shares.
        """
        responses = answered(entries)
        addresses = [address for entry in responses if (address := server_ip(entry)) is not None]
        origins = self.locate(addresses)
        registered = self._registrations.organizations
        return RoutingReport(
            sources=self.sources(),
            origins=origins,
            shares=_shares(responses, origins),
            as_organizations={
                system.asn: registered[system.asn]
                for origin in origins.values()
                for system in origin.ases
                if system.asn in registered
            },
        )


def _release_record(release: AsOrganizations) -> dict[str, Any]:
    """Return which release of a dataset is in use as a JSON-ready dict.

    Parameters
    ----------
    release : AsOrganizations
        The release.

    Returns
    -------
    dict
        The dataset, its date, where the file comes from and its digest, and the registries that
        the release mostly lacks.
    """
    registries = release.incomplete_registries
    return {
        "source": release.source.value,
        "date": release.release.isoformat(),
        "file": release.file,
        "location": release.location,
        "sha256": release.sha256,
        "incomplete_registries": None if registries is None else list(registries),
    }


def attribute(origin: AddressOrigin | None) -> Attribution:
    """Decide what traffic from an address is attributed to.

    Parameters
    ----------
    origin : AddressOrigin or None
        Origin of the address, or ``None`` when the HAR has no address for the request.

    Returns
    -------
    Attribution
        ``ORGANIZATION`` only when every origin AS belongs to the same known organization.
    """
    if origin is None:
        return Attribution.NO_ADDRESS
    if origin.prefix is None:
        return Attribution.NO_PREFIX
    if origin.asns_without_organization:
        return Attribution.UNKNOWN_ORGANIZATION
    if len(origin.organizations) > 1:
        return Attribution.MULTIPLE_ORGANIZATIONS
    return Attribution.ORGANIZATION


def _shares(
    responses: Iterable[Mapping[str, Any]], origins: Mapping[str, AddressOrigin]
) -> list[OrganizationShare]:
    """Add up requests and bytes per organization, each entry by its own server address.

    Parameters
    ----------
    responses : Iterable of Mapping
        HAR entries for HTTP(S) requests that got a response.
    origins : Mapping of str to AddressOrigin
        Origin of every server address in ``responses``.

    Returns
    -------
    list of OrganizationShare
        The most bytes first, then the most requests, then by attribution and name.
    """
    type Key = tuple[Attribution, tuple[Organization, ...], tuple[int, ...]]
    requests: dict[Key, int] = {}
    sizes: dict[Key, int] = {}
    ases: dict[Key, set[AutonomousSystem]] = {}
    for entry in responses:
        address = server_ip(entry)
        origin = origins[address] if address is not None else None
        attribution = attribute(origin)
        named = origin is not None and attribution in (
            Attribution.ORGANIZATION,
            Attribution.MULTIPLE_ORGANIZATIONS,
        )
        organizations = (
            tuple(sorted(origin.organizations, key=lambda organization: organization.org_id))
            if origin is not None and named
            else ()
        )
        unnamed = (
            tuple(sorted(system.asn for system in origin.ases))
            if origin is not None and attribution is Attribution.UNKNOWN_ORGANIZATION
            else ()
        )
        key = (attribution, organizations, unnamed)
        requests[key] = requests.get(key, 0) + 1
        sizes[key] = sizes.get(key, 0) + entry_bytes(entry)
        ases.setdefault(key, set()).update(origin.ases if origin is not None else ())
    total_requests = sum(requests.values())
    total_bytes = sum(sizes.values())
    shares = [
        OrganizationShare(
            attribution=key[0],
            organizations=key[1],
            ases=tuple(sorted(ases[key], key=lambda system: system.asn)),
            requests=count,
            transfer_bytes=sizes[key],
            request_share=count / total_requests if total_requests else None,
            byte_share=sizes[key] / total_bytes if total_bytes else None,
        )
        for key, count in requests.items()
    ]
    return sorted(
        shares,
        key=lambda share: (
            -share.transfer_bytes,
            -share.requests,
            share.attribution,
            tuple(organization.name for organization in share.organizations),
            tuple(system.asn for system in share.ases),
        ),
    )


def default_cache_dir() -> Path:
    """Return the cache directory used when none is given.

    Returns
    -------
    pathlib.Path
        ``$XDG_CACHE_HOME/hartography``, or ``~/.cache/hartography`` when the variable is unset.
    """
    base = os.environ.get("XDG_CACHE_HOME")
    return (Path(base) if base else Path.home() / ".cache") / "hartography"


def load_routing(
    cache_dir: Path,
    *,
    day: date | None = None,
    offline: bool = False,
    org_source: OrgSource = OrgSource.AS2ORG,
) -> RoutingData:
    """Load the newest prefix-to-AS and AS-to-organization snapshots, or those of an earlier day.

    Snapshots are downloaded once into ``cache_dir`` and read from there afterwards. When their
    publisher cannot be reached, the newest cached snapshots are used, with a warning. No dataset
    replaces another.

    Parameters
    ----------
    cache_dir : pathlib.Path
        Cache directory; created if missing.
    day : date or None, default None
        Take the newest snapshots on or before this day; ``None`` takes the newest ones.
    offline : bool, default False
        Use only what is in the cache.
    org_source : OrgSource, default OrgSource.AS2ORG
        Dataset that names the organizations. AS2Org is loaded in any case, for AS names and
        registration countries.

    Returns
    -------
    RoutingData
        The datasets.

    Raises
    ------
    RoutingDataError
        If a dataset is neither in the cache nor can be downloaded, or cannot be read.
    """
    table, check = _load_prefixes(cache_dir / "pfx2as", day, offline=offline)
    registrations = load_as_organizations(cache_dir / "as2org", day=day, offline=offline)
    organizations = (
        load_borges(cache_dir / "borges", day=day, offline=offline)
        if org_source is OrgSource.BORGES
        else None
    )
    return RoutingData(table, registrations, check, organizations)


def _load_prefixes(
    cache_dir: Path, day: date | None, *, offline: bool
) -> tuple[Table, UpdateCheck]:
    """Load the prefix-to-AS snapshots, from the cache alone when CAIDA cannot be reached.

    Parameters
    ----------
    cache_dir : pathlib.Path
        Cache directory, in originet's layout.
    day : date or None
        Take the newest snapshots on or before this day; ``None`` takes the newest ones.
    offline : bool
        Use only what is in the cache.

    Returns
    -------
    tuple of Table and UpdateCheck
        The table, and whether newer snapshots were looked for.

    Raises
    ------
    RoutingDataError
        If the snapshots are neither in the cache nor can be downloaded, or cannot be read.
    """
    wanted = day.isoformat() if day else None
    started = time.time()
    try:
        table = Table.from_caida(wanted, cache_dir=cache_dir, offline=offline)
    except (OSError, ValueError) as error:
        raise RoutingDataError(f"could not load CAIDA's prefix-to-AS data: {error}") from error
    except RuntimeError as error:
        cached = _newest_cached_prefixes(cache_dir, day)
        if cached is None:
            raise RoutingDataError(f"could not load CAIDA's prefix-to-AS data: {error}") from error
        try:
            table = Table.from_caida(cached.isoformat(), cache_dir=cache_dir, offline=True)
        except (OSError, RuntimeError, ValueError) as cache_error:
            raise RoutingDataError(
                f"could not load CAIDA's prefix-to-AS data: {error}; "
                f"the cache cannot replace it: {cache_error}"
            ) from error
        logger.warning(
            "could not check for newer prefix-to-AS data, using the cached data of %s: %s",
            cached,
            error,
        )
        return table, UpdateCheck.FAILED
    if offline:
        return table, UpdateCheck.SKIPPED
    if _index_is_stale(cache_dir, day, started):
        logger.warning(
            "could not check for newer prefix-to-AS data, using the cached data of %s",
            ", ".join(f"{snapshot['date']} ({snapshot['family']})" for snapshot in table.snapshots),
        )
        return table, UpdateCheck.FAILED
    return table, UpdateCheck.OK


def _index_is_stale(cache_dir: Path, day: date | None, started: float) -> bool:
    """Tell whether originet fell back to an old list of snapshots.

    originet refreshes a list older than six hours, and keeps using the old one, without raising,
    when the download fails. The age of the file after loading tells the two apart.

    Parameters
    ----------
    cache_dir : pathlib.Path
        Cache directory, in originet's layout.
    day : date or None
        The day that was asked for; a list written after that day is complete for it.
    started : float
        When loading started, in seconds since the epoch.

    Returns
    -------
    bool
        True when a list was due for a refresh, did not get it, and may miss a newer snapshot.
    """
    for dataset in DATASETS:
        written = (cache_dir / dataset / "pfx2as-creation.log").stat().st_mtime
        complete = day is not None and datetime.fromtimestamp(written, tz=UTC).date() > day
        if started - written >= INDEX_MAX_AGE_SECONDS and not complete:
            return True
    return False


def _newest_cached_prefixes(cache_dir: Path, day: date | None) -> date | None:
    """Return the newest day for which both address families have a snapshot in the cache.

    Parameters
    ----------
    cache_dir : pathlib.Path
        Cache directory, in originet's layout.
    day : date or None
        Leave out the snapshots after this day.

    Returns
    -------
    date or None
        The older of the newest IPv4 and the newest IPv6 snapshot, or ``None`` when a family has
        none.
    """
    newest = []
    for dataset in DATASETS:
        days = [
            datetime.strptime(match.group(1), "%Y%m%d").replace(tzinfo=UTC).date()
            for path in (cache_dir / dataset).glob("*/*/*.pfx2as.gz")
            if (match := _SNAPSHOT_FILE.fullmatch(path.name))
        ]
        days = [snapshot for snapshot in days if day is None or snapshot <= day]
        if not days:
            return None
        newest.append(max(days))
    return min(newest)

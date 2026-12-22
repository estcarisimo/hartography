"""Map AS numbers to organizations with CAIDA's AS Organizations dataset (AS2Org)."""

import gzip
import hashlib
import json
import logging
import os
import re
import time
import zlib
from collections import Counter
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from http.client import HTTPException
from pathlib import Path
from urllib.request import urlopen

logger = logging.getLogger(__name__)

AS2ORG_URL = "https://publicdata.caida.org/datasets/as-organizations/"
INDEX_MAX_AGE_SECONDS = 6 * 3600
DOWNLOAD_TIMEOUT_SECONDS = 60.0
INCOMPLETE_REGISTRY_SHARE = 0.5
OLD_RELEASE = timedelta(days=120)

_RELEASE_LINK = re.compile(r'href="(\d{8})\.as-org2info\.jsonl\.gz"')
_RELEASE_FILE = re.compile(r"(\d{8})\.as-org2info\.jsonl\.gz")


class RoutingDataError(RuntimeError):
    """Raised when the routing data cannot be downloaded, read or understood."""


class DownloadError(RoutingDataError):
    """Raised when a dataset's server cannot be reached or does not send the expected file."""


class OrgSource(StrEnum):
    """The dataset that says which organization runs an AS."""

    AS2ORG = "as2org"
    BORGES = "borges"


class UpdateCheck(StrEnum):
    """Whether the cached data was compared with what its publisher offers."""

    OK = "ok"
    FAILED = "failed"
    SKIPPED = "skipped"


@dataclass(frozen=True, slots=True)
class Organization:
    """An organization of the dataset that maps ASes to organizations.

    Attributes
    ----------
    org_id : str
        Identifier within one release of the dataset. Identifiers made by CAIDA's scripts, which
        start with ``@``, can change from one release to the next.
    name : str
        Organization name.
    registration_country : str or None
        Two-letter code of the country the organization is registered in, which says nothing
        about where its servers are. ``None`` when the dataset has none, as in all of Borges.
    other_names : tuple of str
        Names of the other registered organizations that Borges merged into this one; empty in
        AS2Org.
    """

    org_id: str
    name: str
    registration_country: str | None
    other_names: tuple[str, ...] = ()


@dataclass(frozen=True)
class AsOrganizations:
    """One release of a dataset that maps ASes to organizations, loaded in memory.

    Attributes
    ----------
    release : date
        Date of the AS2Org release, or day of the Borges run.
    file : str
        File name of the release.
    location : str
        URL the file comes from.
    sha256 : str
        SHA-256 digest of the file, as downloaded.
    organizations : Mapping of int to Organization
        Organization of each AS number. AS numbers whose organization has no name in the
        release are left out, so they read as unknown.
    as_names : Mapping of int to str
        Name of each AS number that has one. LACNIC does not publish them, and Borges has none.
    incomplete_registries : tuple of str or None
        Registries for which at least half of the AS numbers have no named organization, or
        ``None`` when the dataset does not say the registry of an AS number, as in Borges.
    update_check : UpdateCheck
        Whether a newer release was looked for: ``FAILED`` when the publisher could not be
        reached and the newest cached release is used instead, ``SKIPPED`` when offline.
    source : OrgSource
        The dataset.
    """

    release: date
    file: str
    location: str
    sha256: str
    organizations: Mapping[int, Organization]
    as_names: Mapping[int, str]
    incomplete_registries: tuple[str, ...] | None
    update_check: UpdateCheck = UpdateCheck.OK
    source: OrgSource = OrgSource.AS2ORG


def load_as_organizations(
    cache_dir: Path, *, day: date | None = None, offline: bool = False
) -> AsOrganizations:
    """Load the newest AS2Org release, or the newest one on or before ``day``.

    The list of releases is reused for six hours, or for as long as it is needed when it already
    has a release on or after ``day``. A release is downloaded once and then read from the cache;
    a cached release that cannot be read is downloaded again. When CAIDA cannot be reached, the
    newest cached release is used, with a warning and ``UpdateCheck.FAILED``. A published release
    more than 120 days older than ``day`` is used with a warning: CAIDA has gaps of several years.

    Parameters
    ----------
    cache_dir : pathlib.Path
        Directory for the list of releases and the releases; created if missing.
    day : date or None, default None
        Take the newest release on or before this day; ``None`` takes the newest one.
    offline : bool, default False
        Use the newest release in the cache, without contacting CAIDA.

    Returns
    -------
    AsOrganizations
        The release.

    Raises
    ------
    RoutingDataError
        If no release is in the cache and none can be downloaded, there is no release on or
        before ``day``, or the cache cannot be read or written.
    """
    if offline:
        cached = _newest_cached(cache_dir, day)
        if cached is None:
            raise RoutingDataError(
                f"offline and no AS2Org release is cached in {cache_dir}; run once online"
            )
        return replace(_read_release(cache_dir, cached), update_check=UpdateCheck.SKIPPED)
    try:
        return _load_published(cache_dir, day)
    except DownloadError as error:
        cached = _newest_cached(cache_dir, day)
        if cached is None:
            raise
        logger.warning(
            "could not check for a newer AS2Org release, using the cached one of %s: %s",
            cached,
            error,
        )
        return replace(_read_release(cache_dir, cached), update_check=UpdateCheck.FAILED)


def _load_published(cache_dir: Path, day: date | None) -> AsOrganizations:
    """Load the newest published release on or before ``day``, downloading it if needed.

    Parameters
    ----------
    cache_dir : pathlib.Path
        Directory for the list of releases and the releases.
    day : date or None
        Take the newest release on or before this day; ``None`` takes the newest one.

    Returns
    -------
    AsOrganizations
        The release.

    Raises
    ------
    RoutingDataError
        If the release cannot be found, downloaded or stored.
    """
    candidates = [
        release
        for release in _releases(cache_dir / "index.html", day)
        if day is None or release <= day
    ]
    if not candidates:
        raise RoutingDataError(f"AS2Org has no release on or before {day}")
    release = max(candidates)
    if day is not None and day - release > OLD_RELEASE:
        logger.warning(
            "the newest AS2Org release on or before %s is from %s, %d days earlier; organizations "
            "may have changed in between",
            day,
            release,
            (day - release).days,
        )
    path = cache_dir / _file_name(release)
    if path.exists():
        try:
            return _read_release(cache_dir, release)
        except RoutingDataError as error:
            logger.warning("downloading the AS2Org release of %s again: %s", release, error)
    url = f"{AS2ORG_URL}{path.name}"
    data = download(url)
    try:
        parsed = parse_release(data, release, source=url)
    except RoutingDataError as error:
        raise DownloadError(str(error)) from error
    store(data, path)
    return parsed


def _file_name(release: date) -> str:
    """Return the file name of a release.

    Parameters
    ----------
    release : date
        Date of the release.

    Returns
    -------
    str
        For example ``20261201.as-org2info.jsonl.gz``.
    """
    return f"{release:%Y%m%d}.as-org2info.jsonl.gz"


def _newest_cached(cache_dir: Path, day: date | None) -> date | None:
    """Return the newest release in the cache, on or before ``day`` if given.

    Parameters
    ----------
    cache_dir : pathlib.Path
        Directory with the releases.
    day : date or None
        Leave out the releases after this day.

    Returns
    -------
    date or None
        Date of the release, or ``None`` when there is none.
    """
    releases = [
        _release_date(match.group(1))
        for path in cache_dir.glob("*.jsonl.gz")
        if (match := _RELEASE_FILE.fullmatch(path.name))
    ]
    return max((release for release in releases if day is None or release <= day), default=None)


def _read_release(cache_dir: Path, release: date) -> AsOrganizations:
    """Read a release from the cache.

    Parameters
    ----------
    cache_dir : pathlib.Path
        Directory with the releases.
    release : date
        Date of the release.

    Returns
    -------
    AsOrganizations
        The release.

    Raises
    ------
    RoutingDataError
        If the file cannot be read or is not a valid release.
    """
    path = cache_dir / _file_name(release)
    try:
        data = path.read_bytes()
    except OSError as error:
        raise RoutingDataError(f"could not read {path}: {error}") from error
    return parse_release(data, release, source=str(path))


def _release_date(stamp: str) -> date:
    """Return the date written as ``YYYYMMDD``.

    Parameters
    ----------
    stamp : str
        Eight digits from a file name.

    Returns
    -------
    date
        The day.
    """
    return datetime.strptime(stamp, "%Y%m%d").replace(tzinfo=UTC).date()


def parse_release(data: bytes, release: date, *, source: str) -> AsOrganizations:
    """Parse a gzip-compressed AS2Org release in JSON Lines format.

    Parameters
    ----------
    data : bytes
        The compressed file.
    release : date
        Date of the release.
    source : str
        Path or URL of the file, for error messages.

    Returns
    -------
    AsOrganizations
        The release.

    Raises
    ------
    RoutingDataError
        If the file is corrupt, is not in the expected format or has no AS numbers.
    """
    organizations: dict[str, Organization] = {}
    members: dict[int, tuple[str, str]] = {}
    as_names: dict[int, str] = {}
    try:
        for line in gzip.decompress(data).decode("utf-8").splitlines():
            record = json.loads(line)
            org_id = record["organizationId"]
            if record["type"] == "ASN":
                asn = int(record["asn"])
                members[asn] = (org_id, record["source"])
                if record.get("name"):
                    as_names[asn] = record["name"]
            elif record.get("name"):
                organizations[org_id] = Organization(
                    org_id, record["name"], record.get("country") or None
                )
    except (OSError, EOFError, ValueError, KeyError, TypeError, zlib.error) as error:
        raise RoutingDataError(
            f"{source} is not a valid AS2Org release ({type(error).__name__}: {error})"
        ) from error
    if not members:
        raise RoutingDataError(f"{source} has no AS numbers")
    file = _file_name(release)
    incomplete = _incomplete_registries(members, organizations)
    if incomplete:
        logger.warning(
            "AS2Org release %s has no organization for most AS numbers of %s; what it says of them "
            "will read as unknown. Another release can be chosen with --routing-date.",
            release,
            ", ".join(incomplete),
        )
    return AsOrganizations(
        release=release,
        file=file,
        location=f"{AS2ORG_URL}{file}",
        sha256=hashlib.sha256(data).hexdigest(),
        organizations={
            asn: organizations[org_id]
            for asn, (org_id, _) in members.items()
            if org_id in organizations
        },
        as_names=as_names,
        incomplete_registries=incomplete,
    )


def _incomplete_registries(
    members: Mapping[int, tuple[str, str]], organizations: Mapping[str, Organization]
) -> tuple[str, ...]:
    """Return the registries whose AS numbers mostly lack a named organization.

    CAIDA's README lists releases built without the WHOIS data of a registry, such as 20260801
    without LACNIC.

    Parameters
    ----------
    members : Mapping of int to tuple of str
        Organization identifier and registry of each AS number.
    organizations : Mapping of str to Organization
        The named organizations by identifier.

    Returns
    -------
    tuple of str
        Registry names, sorted.
    """
    totals = Counter(registry for _, registry in members.values())
    unnamed = Counter(
        registry for org_id, registry in members.values() if org_id not in organizations
    )
    return tuple(
        sorted(
            registry
            for registry, total in totals.items()
            if unnamed[registry] / total >= INCOMPLETE_REGISTRY_SHARE
        )
    )


def _releases(index: Path, day: date | None) -> list[date]:
    """Return the dates of the published releases, from the cache when it is recent enough.

    Parameters
    ----------
    index : pathlib.Path
        Where the dataset's directory listing is cached.
    day : date or None
        The day a release is wanted for.

    Returns
    -------
    list of date
        Release dates, in the order of the listing.

    Raises
    ------
    RoutingDataError
        If the listing cannot be read, downloaded or stored.
    """
    if index.exists():
        try:
            data = index.read_bytes()
        except OSError as error:
            raise RoutingDataError(f"could not read {index}: {error}") from error
        releases = _parse_index(data)
        age = time.time() - index.stat().st_mtime
        if releases and (
            age < INDEX_MAX_AGE_SECONDS
            or (day is not None and any(release >= day for release in releases))
        ):
            return releases
    data = download(AS2ORG_URL)
    releases = _parse_index(data)
    if not releases:
        raise DownloadError(f"no AS2Org release is listed in {AS2ORG_URL}")
    store(data, index)
    return releases


def _parse_index(data: bytes) -> list[date]:
    """Return the release dates named in the dataset's directory listing.

    Parameters
    ----------
    data : bytes
        The HTML listing.

    Returns
    -------
    list of date
        Release dates, in the order of the listing; empty when it names no release.
    """
    return [
        _release_date(stamp)
        for stamp in _RELEASE_LINK.findall(data.decode("utf-8", errors="replace"))
    ]


def download(url: str) -> bytes:
    """Return the body of ``url``.

    Parameters
    ----------
    url : str
        What to download.

    Returns
    -------
    bytes
        The whole body.

    Raises
    ------
    DownloadError
        If the download fails or is shorter than the server announced.
    """
    logger.debug("downloading %s", url)
    try:
        with urlopen(url, timeout=DOWNLOAD_TIMEOUT_SECONDS) as response:
            body: bytes = response.read()
    except (OSError, HTTPException) as error:
        raise DownloadError(f"could not download {url}: {error}") from error
    return body


def store(data: bytes, path: Path) -> None:
    """Write a file into the cache in one step, so that it is never seen half written.

    Parameters
    ----------
    data : bytes
        The content.
    path : pathlib.Path
        Where to write it; its directory is created if missing.

    Raises
    ------
    RoutingDataError
        If the cache cannot be written.
    """
    partial = path.with_name(f"{path.name}.{os.getpid()}.partial")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        partial.write_bytes(data)
        partial.replace(path)
    except OSError as error:
        with suppress(OSError):
            partial.unlink(missing_ok=True)
        raise RoutingDataError(f"could not write {path}: {error}") from error

"""Map server IP addresses to their origin AS, AS name and organization.

IP addresses are matched to BGP prefixes with originet on CAIDA's RouteViews prefix-to-AS
snapshots, and ASes to names and organizations with CAIDA's AS Organizations dataset. Both are
downloaded on first use and kept in a cache directory.
"""

import gzip
import http.client
import json
import logging
import os
import re
import tempfile
import time
import urllib.request
import zlib
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import IO, Any

from originet import Table

from hartography import __version__
from hartography.har import AddressSummary

logger = logging.getLogger(__name__)

AS2ORG_BASE_URL = "https://publicdata.caida.org/datasets/as-organizations/"
AS2ORG_FILE = re.compile(r"(\d{8})\.as-org2info\.jsonl\.gz")
AS2ORG_FRESH_SECONDS = 7 * 24 * 3600
DOWNLOAD_TIMEOUT = 60.0
USER_AGENT = f"hartography/{__version__}"

Opener = Callable[[str], IO[bytes]]


class RoutingError(RuntimeError):
    """The routing data could not be downloaded, found in the cache or read."""


@dataclass(frozen=True)
class AsInfo:
    """Name and organization of one AS, from CAIDA's AS Organizations dataset.

    Attributes
    ----------
    asn : int
        AS number.
    name : str or None
        Short AS name, such as ``"CLOUDFLARENET"``.
    org_id : str or None
        CAIDA's identifier of the organization that holds the AS.
    organization : str or None
        Name of that organization.
    country : str or None
        Country where the organization is registered, as an ISO 3166 alpha-2 code. It is not
        where the servers are.
    """

    asn: int
    name: str | None
    org_id: str | None
    organization: str | None
    country: str | None


@dataclass(frozen=True)
class AddressOrigin:
    """Where one server IP address is announced from.

    Attributes
    ----------
    ip : str
        IP address in canonical form.
    prefix : str or None
        Longest BGP prefix that covers the address, or ``None`` when no prefix does.
    asn : int or None
        Origin AS of the prefix, the first one when several ASes announce it.
    origins : tuple of int
        Every origin AS of the prefix; more than one means a multi-origin prefix or an AS set.
    as_info : AsInfo or None
        Name and organization of ``asn``, or ``None`` when the AS Organizations dataset does not
        list it.
    """

    ip: str
    prefix: str | None
    asn: int | None
    origins: tuple[int, ...]
    as_info: AsInfo | None


@dataclass(frozen=True)
class Snapshot:
    """One dataset file that a lookup used.

    Attributes
    ----------
    dataset : str
        ``"pfx2as-ipv4"``, ``"pfx2as-ipv6"`` or ``"as2org"``.
    date : str or None
        Day of the snapshot as ``YYYY-MM-DD``, or ``None`` when unknown.
    file : str or None
        File name of the snapshot.
    """

    dataset: str
    date: str | None
    file: str | None


@dataclass(frozen=True)
class OrganizationShare:
    """What one organization served while the page loaded.

    Attributes
    ----------
    org_id : str or None
        CAIDA's organization identifier, ``"AS<n>"`` for an AS without an organization, or
        ``None`` for addresses with no origin AS and responses without an address.
    organization : str or None
        Organization name, falling back to the AS name, or ``None`` when unknown.
    country : str or None
        Country where the organization is registered.
    asns : tuple of int
        Origin ASes of the addresses, sorted.
    hosts : tuple of str
        Host names served, sorted.
    requests : int
        Number of requests answered.
    transfer_bytes : int
        Bytes received.
    """

    org_id: str | None
    organization: str | None
    country: str | None
    asns: tuple[int, ...]
    hosts: tuple[str, ...]
    requests: int
    transfer_bytes: int


@dataclass(frozen=True)
class RoutingResult:
    """Origins and organization shares for one capture.

    Attributes
    ----------
    snapshots : tuple of Snapshot
        The dataset files used.
    origins : Mapping of str to AddressOrigin
        Origin of every server address in the HAR.
    organizations : list of OrganizationShare
        What each organization served, the most bytes first.
    """

    snapshots: tuple[Snapshot, ...]
    origins: Mapping[str, AddressOrigin]
    organizations: list[OrganizationShare]


@dataclass(frozen=True)
class RoutingData:
    """Loaded routing tables and the snapshots they came from.

    Attributes
    ----------
    table : originet.Table
        Prefix-to-AS table for longest-prefix matching.
    as2org : Mapping of int to AsInfo
        AS name and organization by AS number.
    snapshots : tuple of Snapshot
        The dataset files in use.
    """

    table: Table
    as2org: Mapping[int, AsInfo]
    snapshots: tuple[Snapshot, ...]


def default_cache_dir() -> Path:
    """Return the directory where routing data is kept by default.

    Returns
    -------
    pathlib.Path
        ``$XDG_CACHE_HOME/hartography`` when ``XDG_CACHE_HOME`` is set, otherwise
        ``~/.cache/hartography``.
    """
    base = os.environ.get("XDG_CACHE_HOME")
    root = Path(base) if base else Path.home() / ".cache"
    return root / "hartography"


def parse_as2org(lines: Iterable[str]) -> dict[int, AsInfo]:
    """Parse CAIDA's AS Organizations dataset in its JSON Lines format.

    The file mixes ``"type": "ASN"`` records (``asn``, ``name``, ``organizationId``) and
    organization records (``organizationId``, ``name``, ``country``). Lines that are blank,
    comments, not JSON objects or without a usable AS number are skipped.

    Parameters
    ----------
    lines : Iterable of str
        Lines of the decompressed file.

    Returns
    -------
    dict of int to AsInfo
        Every AS in the file, with its organization's name and country when the file has them.
    """
    ases: dict[int, tuple[str | None, str | None]] = {}
    organizations: dict[str, tuple[str | None, str | None]] = {}
    skipped = 0
    for line in lines:
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        try:
            record = json.loads(text)
        except json.JSONDecodeError:
            skipped += 1
            continue
        if not isinstance(record, dict):
            skipped += 1
            continue
        org_id = _field(record, "organizationId", "org_id")
        if record.get("type") == "ASN":
            asn = _asn(record.get("asn"))
            if asn is None:
                skipped += 1
                continue
            ases[asn] = (_field(record, "name"), org_id)
        elif org_id is not None:
            organizations[org_id] = (_field(record, "name"), _field(record, "country"))
        else:
            skipped += 1
    if skipped:
        logger.debug("skipped %d unusable AS Organizations records", skipped)
    table: dict[int, AsInfo] = {}
    for asn, (name, org_id) in ases.items():
        organization, country = organizations.get(org_id, (None, None)) if org_id else (None, None)
        table[asn] = AsInfo(asn, name, org_id, organization, country)
    return table


def _field(record: Mapping[str, Any], *keys: str) -> str | None:
    """Return the first of ``keys`` that holds a non-empty string.

    Parameters
    ----------
    record : Mapping
        One JSON record.
    *keys : str
        Field names to try, in order.

    Returns
    -------
    str or None
        The stripped string, or ``None`` when no key holds one.
    """
    for key in keys:
        value = record.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _asn(value: object) -> int | None:
    """Return an AS number from an integer or a decimal string.

    Parameters
    ----------
    value : object
        The ``asn`` field of a record.

    Returns
    -------
    int or None
        The AS number, or ``None`` unless it is a whole number from 0 to 4294967295.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, str) and value.strip().isdecimal():
        value = int(value.strip())
    if isinstance(value, int) and 0 <= value <= 0xFFFFFFFF:
        return value
    return None


def read_as2org(path: Path) -> dict[int, AsInfo]:
    """Read an AS Organizations file, gzip-compressed or not.

    Parameters
    ----------
    path : pathlib.Path
        A ``.jsonl.gz`` or ``.jsonl`` file.

    Returns
    -------
    dict of int to AsInfo
        See :func:`parse_as2org`.

    Raises
    ------
    RoutingError
        If the file cannot be read or decompressed, or holds no AS records.
    """
    try:
        if path.suffix == ".gz":
            with gzip.open(path, mode="rt", encoding="utf-8") as stream:
                table = parse_as2org(stream)
        else:
            with path.open(encoding="utf-8") as stream:
                table = parse_as2org(stream)
    except (OSError, EOFError, UnicodeDecodeError, zlib.error) as error:
        raise RoutingError(f"could not read the AS Organizations file {path}: {error}") from error
    if not table:
        raise RoutingError(f"the AS Organizations file {path} holds no AS records")
    return table


def as2org_date(path: Path) -> str | None:
    """Return the snapshot day encoded in an AS Organizations file name.

    Parameters
    ----------
    path : pathlib.Path
        A file such as ``20261001.as-org2info.jsonl.gz``.

    Returns
    -------
    str or None
        The day as ``YYYY-MM-DD``, or ``None`` when the name holds no valid date.
    """
    match = AS2ORG_FILE.fullmatch(path.name)
    if match is None:
        return None
    digits = match.group(1)
    try:
        return date(int(digits[:4]), int(digits[4:6]), int(digits[6:])).isoformat()
    except ValueError:
        return None


def _open_url(url: str) -> IO[bytes]:
    """Open an HTTPS URL with the package's user agent and timeout.

    Parameters
    ----------
    url : str
        The URL to fetch.

    Returns
    -------
    IO of bytes
        The response body.
    """
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    response: IO[bytes] = urllib.request.urlopen(request, timeout=DOWNLOAD_TIMEOUT)
    return response


def _cached_as2org(directory: Path) -> list[Path]:
    """Return the cached AS Organizations snapshots, oldest first.

    Parameters
    ----------
    directory : pathlib.Path
        The ``as2org`` cache directory.

    Returns
    -------
    list of pathlib.Path
        Files whose names carry a valid snapshot date.
    """
    if not directory.is_dir():
        return []
    files = [path for path in directory.iterdir() if as2org_date(path) is not None]
    return sorted(files, key=lambda path: path.name)


def fetch_as2org(cache_dir: Path, *, offline: bool = False, opener: Opener = _open_url) -> Path:
    """Return the newest AS Organizations snapshot, downloading it when needed.

    A cached snapshot checked in the last seven days is used without going online. Otherwise
    CAIDA's directory listing is read and the newest snapshot is downloaded unless it is already
    cached. When CAIDA cannot be reached, the newest cached snapshot is used with a warning.

    Parameters
    ----------
    cache_dir : pathlib.Path
        Cache directory; snapshots go in its ``as2org`` subdirectory.
    offline : bool
        Never go online; use the newest cached snapshot.
    opener : callable
        Opens a URL and returns its body; replaced in tests.

    Returns
    -------
    pathlib.Path
        Path of the snapshot file.

    Raises
    ------
    RoutingError
        If no snapshot is cached and none can be downloaded.
    """
    directory = cache_dir / "as2org"
    cached = _cached_as2org(directory)
    newest = cached[-1] if cached else None
    if offline:
        if newest is None:
            raise RoutingError(
                f"no AS Organizations snapshot is cached in {directory}; "
                "run once without --offline to download it"
            )
        return newest
    checked = directory / ".checked"
    if (
        newest is not None
        and checked.exists()
        and time.time() - checked.stat().st_mtime < AS2ORG_FRESH_SECONDS
    ):
        return newest
    try:
        with opener(AS2ORG_BASE_URL) as response:
            listing = response.read().decode("utf-8", errors="replace")
        names = sorted(_valid_names(listing))
        if not names:
            raise RoutingError(f"no AS Organizations snapshot is listed at {AS2ORG_BASE_URL}")
        target = directory / names[-1]
        if not target.exists():
            _download(AS2ORG_BASE_URL + names[-1], target, opener)
        checked.touch()
        return target
    except (OSError, http.client.HTTPException, RoutingError) as error:
        if newest is None:
            raise RoutingError(
                f"could not download the AS Organizations dataset: {error}; "
                "check the connection or pass --no-asn"
            ) from error
        logger.warning("using the cached %s; could not check for a newer one: %s", newest, error)
        return newest


def _valid_names(listing: str) -> set[str]:
    """Return the snapshot file names in a listing whose dates are real days.

    Parameters
    ----------
    listing : str
        HTML of CAIDA's directory listing.

    Returns
    -------
    set of str
        File names such as ``20261001.as-org2info.jsonl.gz``.
    """
    return {
        match.group(0)
        for match in AS2ORG_FILE.finditer(listing)
        if as2org_date(Path(match.group(0))) is not None
    }


def _download(url: str, target: Path, opener: Opener) -> None:
    """Download a file next to ``target`` and move it into place once it is complete and readable.

    Parameters
    ----------
    url : str
        Where to download from.
    target : pathlib.Path
        Final path of the file.
    opener : callable
        Opens a URL and returns its body.

    Raises
    ------
    OSError
        If the download or the write fails.
    RoutingError
        If the download is shorter than announced or is not a readable AS Organizations file.

    Notes
    -----
    Each download goes to its own temporary file, so captures sharing a cache never write over
    each other, and no partial file is left behind.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=target.parent, prefix=".download-", suffix=".jsonl.gz", delete=False
    ) as output:
        partial = Path(output.name)
    try:
        partial.chmod(0o666 & ~_umask())
        received = 0
        with opener(url) as response, partial.open("wb") as stream:
            expected = _content_length(response)
            while chunk := response.read(1 << 20):
                stream.write(chunk)
                received += len(chunk)
        if expected is not None and received != expected:
            raise RoutingError(f"downloaded {received} of {expected} bytes from {url}")
        read_as2org(partial)
        partial.replace(target)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    logger.debug("downloaded %s to %s", url, target)


def _umask() -> int:
    """Return the process umask without changing it.

    Returns
    -------
    int
        The current umask.
    """
    mask = os.umask(0)
    os.umask(mask)
    return mask


def _content_length(response: IO[bytes]) -> int | None:
    """Return the size a response announces, if it announces a valid one.

    Parameters
    ----------
    response : file-like
        An open response; HTTP responses carry ``headers``.

    Returns
    -------
    int or None
        The ``Content-Length`` in bytes, or ``None``.
    """
    headers = getattr(response, "headers", None)
    value = headers.get("Content-Length") if headers is not None else None
    if value is None or not str(value).isdecimal():
        return None
    return int(value)


def _read_cached_as2org(path: Path, *, offline: bool = False) -> dict[int, AsInfo]:
    """Read a cached AS Organizations file, dropping it from the cache when it is damaged.

    Parameters
    ----------
    path : pathlib.Path
        A cached snapshot.
    offline : bool
        Whether this run stays offline; it changes the advice in the error.

    Returns
    -------
    dict of int to AsInfo
        See :func:`parse_as2org`.

    Raises
    ------
    RoutingError
        If the file cannot be read. A damaged file and the weekly check mark are deleted so the
        next online capture downloads a fresh copy; a file this user may not read is kept.
    """
    try:
        return read_as2org(path)
    except RoutingError as error:
        if isinstance(error.__cause__, PermissionError):
            raise RoutingError(f"{error}; check the permissions of {path.parent}") from error
        try:
            path.unlink(missing_ok=True)
            (path.parent / ".checked").unlink(missing_ok=True)
        except OSError as unlink_error:
            raise RoutingError(
                f"{error}; could not delete it ({unlink_error}), delete it by hand"
            ) from error
        again = "run again without --offline" if offline else "run again"
        raise RoutingError(f"{error}; deleted it, {again} to download a fresh copy") from error


def load_routing(cache_dir: Path, *, offline: bool = False) -> RoutingData:
    """Load the newest prefix-to-AS table and AS Organizations dataset.

    Parameters
    ----------
    cache_dir : pathlib.Path
        Cache directory for both datasets.
    offline : bool
        Never go online; use only cached data.

    Returns
    -------
    RoutingData
        The tables and the snapshots they came from.

    Raises
    ------
    RoutingError
        If either dataset cannot be downloaded, found in the cache or read.
    """
    try:
        table = Table.from_caida(cache_dir=cache_dir / "pfx2as", offline=offline)
    except (RuntimeError, OSError, ValueError) as error:
        first = (
            "run once without --offline to download it"
            if offline
            else "check the connection or pass --no-asn"
        )
        raise RoutingError(
            f"could not load CAIDA's prefix-to-AS snapshot: {error}; {first}, "
            f"or delete {cache_dir / 'pfx2as'} if a cached file is damaged"
        ) from error
    as2org_path = fetch_as2org(cache_dir, offline=offline)
    snapshots = (
        *pfx2as_snapshots(table),
        Snapshot("as2org", as2org_date(as2org_path), as2org_path.name),
    )
    return RoutingData(
        table=table, as2org=_read_cached_as2org(as2org_path, offline=offline), snapshots=snapshots
    )


def pfx2as_snapshots(table: Table) -> tuple[Snapshot, ...]:
    """Describe the prefix-to-AS files behind a table.

    Parameters
    ----------
    table : originet.Table
        A loaded table.

    Returns
    -------
    tuple of Snapshot
        One per address family, without local paths.
    """
    snapshots = []
    for item in table.snapshots:
        family = item.get("family")
        day = item.get("date")
        file = item.get("file")
        snapshots.append(
            Snapshot(
                dataset=f"pfx2as-{family}",
                date=str(day) if day else None,
                file=Path(str(file)).name if file else None,
            )
        )
    return tuple(snapshots)


def resolve(data: RoutingData, ips: Iterable[str]) -> dict[str, AddressOrigin]:
    """Find the origin AS, AS name and organization of each address.

    Parameters
    ----------
    data : RoutingData
        Loaded routing tables.
    ips : Iterable of str
        IP addresses in canonical form; duplicates are looked up once.

    Returns
    -------
    dict of str to AddressOrigin
        One entry per distinct address, including addresses that no prefix covers.
    """
    unique = list(dict.fromkeys(ips))
    origins: dict[str, AddressOrigin] = {}
    for ip, match in zip(unique, data.table.lookup_many(unique, strict=False), strict=True):
        if match is None:
            origins[ip] = AddressOrigin(ip, None, None, (), None)
            continue
        origins[ip] = AddressOrigin(
            ip=ip,
            prefix=match.prefix,
            asn=match.asn,
            origins=tuple(match.asns()),
            as_info=data.as2org.get(match.asn),
        )
    return origins


def by_organization(
    addresses: Iterable[AddressSummary], origins: Mapping[str, AddressOrigin]
) -> list[OrganizationShare]:
    """Add up what each organization served.

    An address counts toward the organization of its first origin AS; an AS that the AS
    Organizations dataset does not list counts as its own group ``"AS<n>"``. Addresses with no
    origin AS and responses without an address form one group with ``org_id=None``.

    Parameters
    ----------
    addresses : Iterable of AddressSummary
        Per-address summary of the HAR.
    origins : Mapping of str to AddressOrigin
        Origins of the addresses, from :func:`resolve`.

    Returns
    -------
    list of OrganizationShare
        One per group, the most bytes first, then by organization name, unknown last.
    """
    groups: dict[str | None, dict[str, Any]] = {}
    for address in addresses:
        origin = origins.get(address.ip) if address.ip is not None else None
        key, organization, country = _group(origin)
        group = groups.setdefault(
            key,
            {
                "organization": organization,
                "country": country,
                "asns": set(),
                "hosts": set(),
                "requests": 0,
                "transfer_bytes": 0,
            },
        )
        if origin is not None and origin.asn is not None:
            group["asns"].add(origin.asn)
        group["hosts"].update(address.hosts)
        group["requests"] += address.requests
        group["transfer_bytes"] += address.transfer_bytes
    shares = [
        OrganizationShare(
            org_id=key,
            organization=group["organization"],
            country=group["country"],
            asns=tuple(sorted(group["asns"])),
            hosts=tuple(sorted(group["hosts"])),
            requests=group["requests"],
            transfer_bytes=group["transfer_bytes"],
        )
        for key, group in groups.items()
    ]
    return sorted(
        shares,
        key=lambda share: (
            share.org_id is None,
            -share.transfer_bytes,
            share.organization or "",
            share.org_id or "",
        ),
    )


def _group(origin: AddressOrigin | None) -> tuple[str | None, str | None, str | None]:
    """Return the group key, display name and country for one address.

    Parameters
    ----------
    origin : AddressOrigin or None
        The address's origin, or ``None`` for a response without an address.

    Returns
    -------
    tuple
        Organization id (or ``"AS<n>"``, or ``None``), name, and country.
    """
    if origin is None or origin.asn is None:
        return None, None, None
    info = origin.as_info
    if info is None:
        return f"AS{origin.asn}", None, None
    if info.org_id is None:
        return f"AS{origin.asn}", info.name, None
    return info.org_id, info.organization or info.name, info.country


def annotate(data: RoutingData, addresses: list[AddressSummary]) -> RoutingResult:
    """Resolve the server addresses of a capture and add up what each organization served.

    Parameters
    ----------
    data : RoutingData
        Loaded routing tables.
    addresses : list of AddressSummary
        Per-address summary of the HAR.

    Returns
    -------
    RoutingResult
        Snapshots, origins and organization shares.
    """
    origins = resolve(data, [address.ip for address in addresses if address.ip is not None])
    return RoutingResult(data.snapshots, origins, by_organization(addresses, origins))

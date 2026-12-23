"""Map AS numbers to organizations with the Borges run archive, which merges sibling ASes."""

import hashlib
import json
import logging
import re
import time
from dataclasses import dataclass, replace
from datetime import date, datetime
from io import BytesIO
from pathlib import Path

from arro3.io import read_parquet

from hartography.as2org import (
    INDEX_MAX_AGE_SECONDS,
    OLD_RELEASE,
    AsOrganizations,
    DownloadError,
    Organization,
    OrgSource,
    RoutingDataError,
    UpdateCheck,
    download,
    store,
)

logger = logging.getLogger(__name__)

HUB_URL = "https://huggingface.co/"
DATASET = "datasets/estcarisimo/borges"
MAPPING_FILE = "consolidated_groups_summary.parquet"
RUN_FILE = "export_summary.json"
COLUMNS = ("group_id", "group_name", "primary_name", "asns")

_FOLDER = re.compile(r"\d{4}-\d{2}")
_DIGEST = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_PLACEHOLDER = re.compile(r"Multi-Source Group \(.*\)")


class RunFormatError(RoutingDataError):
    """A run whose files are not in the expected format."""


@dataclass(frozen=True, slots=True)
class Snapshot:
    """One Borges run of the archive.

    Attributes
    ----------
    folder : str
        Its folder, named after the month of the run, such as ``"2026-12"``.
    revision : str
        Commit of the archive that was listed.
    mapping_digest : str
        SHA-256 of the file with the mapping.
    run_digest : str
        Git blob identifier of the file with the date of the run.
    """

    folder: str
    revision: str
    mapping_digest: str
    run_digest: str

    def url(self, name: str) -> str:
        """Return the address of a file of the run, at the listed commit.

        Parameters
        ----------
        name : str
            File name.

        Returns
        -------
        str
            The URL.
        """
        return f"{HUB_URL}{DATASET}/resolve/{self.revision}/{self.folder}/{name}"


@dataclass(frozen=True, slots=True)
class Index:
    """The list of runs.

    Attributes
    ----------
    snapshots : list of Snapshot
        The runs, the newest month first.
    downloaded : bytes or None
        The document they come from, or ``None`` when it was already in the cache.
    """

    snapshots: list[Snapshot]
    downloaded: bytes | None


def load_borges(
    cache_dir: Path, *, day: date | None = None, offline: bool = False
) -> AsOrganizations:
    """Load the newest Borges run of the archive, or the newest one on or before ``day``.

    The list of runs is reused for six hours. A run is downloaded once and then read from the
    cache. Every file is checked against the digest that the archive lists, and downloaded again
    if the cached one does not match. When the archive cannot be reached, or its newest
    run cannot be read, the newest cached run that matches its digests is used, with a warning and
    ``UpdateCheck.FAILED``. A new list replaces the cached one only once a run of it loads, and a
    new version of a file never overwrites the old one, so the cached run stays usable. AS2Org
    never replaces Borges.

    Parameters
    ----------
    cache_dir : pathlib.Path
        Directory for the list of runs and the runs; created if missing.
    day : date or None, default None
        Take the newest run on or before this day; ``None`` takes the newest one.
    offline : bool, default False
        Use the newest run in the cache, without contacting the archive.

    Returns
    -------
    AsOrganizations
        The run.

    Raises
    ------
    RoutingDataError
        If no run is in the cache and none can be downloaded, there is no run on or before
        ``day``, or the cache cannot be read or written.
    """
    if offline:
        return replace(_load_cached(cache_dir, day), update_check=UpdateCheck.SKIPPED)
    try:
        index = _published(cache_dir / "index.json")
        run = _newest_run(cache_dir, index.snapshots, day, offline=False)
    except (DownloadError, RunFormatError) as error:
        try:
            run = _load_cached(cache_dir, day)
        except RoutingDataError:
            raise error from None
        logger.warning(
            "could not get the newest Borges run, using the cached one of %s: %s",
            run.release,
            error,
        )
        return replace(run, update_check=UpdateCheck.FAILED)
    if run is None:
        raise RoutingDataError(f"Borges has no run on or before {day}")
    if index.downloaded is not None:
        store(index.downloaded, cache_dir / "index.json")
    if day is not None and day - run.release > OLD_RELEASE:
        logger.warning(
            "the newest Borges run on or before %s is from %s, %d days earlier; organizations may "
            "have changed in between",
            day,
            run.release,
            (day - run.release).days,
        )
    return run


def _load_cached(cache_dir: Path, day: date | None) -> AsOrganizations:
    """Load the newest run in the cache.

    Parameters
    ----------
    cache_dir : pathlib.Path
        Directory with the list of runs and the runs.
    day : date or None
        Leave out the runs after this day.

    Returns
    -------
    AsOrganizations
        The run.

    Raises
    ------
    RoutingDataError
        If the cache has no such run that matches its digests, or cannot be read.
    """
    index = cache_dir / "index.json"
    snapshots = parse_index(_read(index), str(index)) if index.exists() else []
    run = _newest_run(cache_dir, snapshots, day, offline=True)
    if run is None:
        raise RoutingDataError(
            f"offline and no usable Borges run is cached in {cache_dir}; run once online"
        )
    return run


def _published(index: Path) -> Index:
    """Return the runs of the archive, from the cached list when it is recent enough.

    Parameters
    ----------
    index : pathlib.Path
        Where the list is cached.

    Returns
    -------
    Index
        The runs, and the document to store if it was downloaded.

    Raises
    ------
    RoutingDataError
        If the list cannot be downloaded or read.
    """
    if index.exists() and time.time() - index.stat().st_mtime < INDEX_MAX_AGE_SECONDS:
        cached = _read(index)
        try:
            return Index(parse_index(cached, str(index)), None)
        except RoutingDataError as error:
            logger.warning("downloading the list of Borges runs again: %s", error)
    url = f"{HUB_URL}api/{DATASET}?blobs=true"
    data = download(url)
    try:
        return Index(parse_index(data, url), data)
    except RoutingDataError as error:
        raise DownloadError(str(error)) from error


def parse_index(data: bytes, source: str) -> list[Snapshot]:
    """Parse the archive's description, as Hugging Face's API returns it.

    Parameters
    ----------
    data : bytes
        The JSON document.
    source : str
        Path or URL of the document, for error messages.

    Returns
    -------
    list of Snapshot
        The runs that have a mapping, the newest month first.

    Raises
    ------
    RoutingDataError
        If the document is not in the expected format or lists no run.
    """
    try:
        document = json.loads(data)
        files = {file["rfilename"]: file for file in document["siblings"]}
        snapshots = [
            Snapshot(
                folder=folder,
                revision=document["sha"],
                mapping_digest=file["lfs"]["sha256"],
                run_digest=files[f"{folder}/{RUN_FILE}"]["blobId"],
            )
            for path, file in files.items()
            for folder, _, name in [path.partition("/")]
            if name == MAPPING_FILE and _FOLDER.fullmatch(folder)
        ]
        if not all(
            _DIGEST.fullmatch(digest)
            for snapshot in snapshots
            for digest in (snapshot.mapping_digest, snapshot.run_digest)
        ):
            raise ValueError("a digest is not hexadecimal")
    except (ValueError, LookupError, TypeError) as error:
        raise RoutingDataError(
            f"{source} does not describe the Borges archive ({type(error).__name__}: {error})"
        ) from error
    if not snapshots:
        raise RoutingDataError(f"{source} lists no Borges run")
    return sorted(snapshots, key=lambda snapshot: snapshot.folder, reverse=True)


def _newest_run(
    cache_dir: Path, snapshots: list[Snapshot], day: date | None, *, offline: bool
) -> AsOrganizations | None:
    """Load the newest run on or before a day.

    Parameters
    ----------
    cache_dir : pathlib.Path
        Directory with the runs.
    snapshots : list of Snapshot
        The runs, the newest first.
    day : date or None
        Leave out the runs after this day.
    offline : bool
        Leave out the runs that are not in the cache, instead of downloading them.

    Returns
    -------
    AsOrganizations or None
        The run, or ``None`` when there is none.

    Raises
    ------
    RoutingDataError
        If a file cannot be read, downloaded or stored.
    """
    for snapshot in snapshots:
        if day is not None and snapshot.folder > f"{day:%Y-%m}":
            continue
        record = _file(cache_dir, snapshot, RUN_FILE, snapshot.run_digest, offline=offline)
        if record is None:
            continue
        run_day = _run_day(record, snapshot.url(RUN_FILE))
        if day is not None and run_day > day:
            continue
        mapping = _file(cache_dir, snapshot, MAPPING_FILE, snapshot.mapping_digest, offline=offline)
        if mapping is not None:
            return parse_run(mapping, run_day, snapshot)
    return None


def _file(
    cache_dir: Path, snapshot: Snapshot, name: str, digest: str, *, offline: bool
) -> bytes | None:
    """Return a file of a run whose content matches its digest.

    The cache keeps each version of a file in a folder named after its digest.

    Parameters
    ----------
    cache_dir : pathlib.Path
        Directory with the runs.
    snapshot : Snapshot
        The run.
    name : str
        File name.
    digest : str
        Digest that the archive lists for the file.
    offline : bool
        Do not download a file that is missing.

    Returns
    -------
    bytes or None
        The content, or ``None`` when ``offline`` and the cache has no file with that digest.

    Raises
    ------
    RoutingDataError
        If the file cannot be read, downloaded or stored, or the download does not match its
        digest.
    """
    path = cache_dir / snapshot.folder / digest / name
    if path.exists():
        data = _read(path)
        if _matches(data, digest):
            return data
        logger.warning(
            "%s %s: it does not match its digest",
            "leaving out" if offline else "downloading again",
            path,
        )
    if offline:
        return None
    url = snapshot.url(name)
    data = download(url)
    if not _matches(data, digest):
        raise DownloadError(f"{url} does not match the digest that the archive lists")
    store(data, path)
    return data


def _matches(data: bytes, digest: str) -> bool:
    """Compare a file with its digest.

    Parameters
    ----------
    data : bytes
        The content.
    digest : str
        SHA-256 of a large file, or the Git blob identifier of a small one.

    Returns
    -------
    bool
        Whether they match.
    """
    if len(digest) == hashlib.sha256().digest_size * 2:
        return hashlib.sha256(data).hexdigest() == digest
    blob = b"blob %d\0" % len(data) + data
    return hashlib.sha1(blob, usedforsecurity=False).hexdigest() == digest


def _read(path: Path) -> bytes:
    """Read a file of the cache.

    Parameters
    ----------
    path : pathlib.Path
        The file.

    Returns
    -------
    bytes
        Its content.

    Raises
    ------
    RoutingDataError
        If it cannot be read.
    """
    try:
        return path.read_bytes()
    except OSError as error:
        raise RoutingDataError(f"could not read {path}: {error}") from error


def _run_day(data: bytes, source: str) -> date:
    """Return the day of a run.

    Parameters
    ----------
    data : bytes
        The run's ``export_summary.json``.
    source : str
        URL of the file, for error messages.

    Returns
    -------
    date
        The day of ``generated_at``, whose time zone Borges does not record.

    Raises
    ------
    RunFormatError
        If the file does not say it.
    """
    try:
        return datetime.fromisoformat(json.loads(data)["generated_at"]).date()
    except (ValueError, LookupError, TypeError) as error:
        raise RunFormatError(f"{source} has no date ({type(error).__name__}: {error})") from error


def parse_run(data: bytes, run_day: date, snapshot: Snapshot) -> AsOrganizations:
    """Parse the mapping of a Borges run.

    Parameters
    ----------
    data : bytes
        The Parquet file, one row per organization.
    run_day : date
        Day of the run.
    snapshot : Snapshot
        The run.

    Returns
    -------
    AsOrganizations
        The run. An AS number in more than one organization, or in one that Borges did not name,
        is left out with a warning, so it reads as unknown.

    Raises
    ------
    RunFormatError
        If the file is not in the expected format or has no AS numbers.
    """
    location = snapshot.url(MAPPING_FILE)
    organizations: dict[int, Organization] = {}
    repeated: set[int] = set()
    unnamed: set[int] = set()
    for group_ids, group_names, name, asns in _rows(data, location):
        if not name or _PLACEHOLDER.fullmatch(name):
            unnamed.update(asns)
            continue
        organization = Organization(
            org_id=group_ids[0],
            name=name,
            registration_country=None,
            other_names=tuple(
                other
                for other in group_names
                if other != name and not _PLACEHOLDER.fullmatch(other)
            ),
        )
        for asn in asns:
            if asn in organizations:
                repeated.add(asn)
            organizations[asn] = organization
    if not organizations:
        raise RunFormatError(f"{location} has no AS numbers")
    if repeated:
        logger.warning(
            "the Borges run of %s has %d AS numbers in more than one organization; they will read "
            "as unknown",
            run_day,
            len(repeated),
        )
    if unnamed:
        logger.warning(
            "the Borges run of %s has %d AS numbers in organizations without a name; they will "
            "read as unknown",
            run_day,
            len(unnamed),
        )
    return AsOrganizations(
        release=run_day,
        file=f"{snapshot.folder}/{MAPPING_FILE}",
        location=location,
        sha256=hashlib.sha256(data).hexdigest(),
        organizations={
            asn: organization
            for asn, organization in organizations.items()
            if asn not in repeated | unnamed
        },
        as_names={},
        incomplete_registries=None,
        source=OrgSource.BORGES,
    )


def _rows(data: bytes, source: str) -> list[tuple[list[str], list[str], str, list[int]]]:
    """Read the columns of the mapping that Hartography uses.

    On a damaged file the reader raises a plain ``Exception`` or a Rust panic, which Python sees as
    a ``BaseException`` of a class that cannot be imported.

    Parameters
    ----------
    data : bytes
        The Parquet file.
    source : str
        URL of the file, for error messages.

    Returns
    -------
    list of tuple
        For each organization, the identifiers and names that Borges merged, the name that it
        chose and the AS numbers.

    Raises
    ------
    RunFormatError
        If the file is not Parquet, or lacks a column or an identifier.
    """
    try:
        table = read_parquet(BytesIO(data)).read_all()
        rows = list(zip(*(table[name].to_pylist() for name in COLUMNS), strict=True))
    except (KeyboardInterrupt, SystemExit):
        raise
    except BaseException as error:
        raise RunFormatError(
            f"{source} is not a valid Borges mapping ({type(error).__name__}: {error})"
        ) from error
    if any(None in row[:2] or None in row[3:] or not row[0] for row in rows):
        raise RunFormatError(f"{source} has organizations without an identifier or AS numbers")
    return rows

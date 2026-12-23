"""Synthetic CAIDA and Borges files for routing tests, so tests never reach the Internet.

Nothing here comes from a real file: CAIDA's terms do not grant redistribution, and Borges holds
names from CAIDA and PeeringDB. The Borges files have the columns of its dataset card and the fields
of Hugging Face's API, both read on 2026-12-22. The other formats follow CAIDA's
own READMEs (``routeviews-prefix2as/README.txt`` and ``as-organizations/README.txt``, read on
2026-12-16). Prefixes are the documentation ranges of
RFC 5737 and RFC 3849, AS numbers those of RFC 5398, and the organizations are invented.
"""

import gzip
import hashlib
import json
from collections.abc import Mapping
from datetime import date
from io import BytesIO
from pathlib import Path
from typing import Any

from arro3.core import DataType, Field, Schema
from arro3.io import read_json, write_parquet
from originet import Table

from hartography.as2org import OrgSource, parse_release
from hartography.borges import DATASET, MAPPING_FILE, RUN_FILE, Snapshot, parse_index, parse_run
from hartography.routing import RoutingData

RELEASE_DAY = date(2026, 12, 1)
PREFIXES_V4 = (
    ("192.0.2.0", 24, "64496"),
    ("192.0.2.128", 25, "64497"),
    ("198.51.100.0", 24, "64498_64499"),
    ("203.0.113.0", 25, "64496_64500"),
    ("203.0.113.128", 26, "64501"),
    ("203.0.113.192", 27, "64496,64501"),
)
PREFIXES_V6 = (("2001:db8::", 32, "64498"), ("2001:db8:1::", 48, "64500"))
ORGANIZATIONS = {
    "EXCDN-TEST": ("Example CDN, Inc.", "US"),
    "EXHOST-TEST": ("Example Hosting S.A.", "AR"),
    "@family-1": ("Organización de Ejemplo", ""),
    "@del-64501": (None, "BR"),
}
AS_NAMES = {64496: "EXAMPLE-CDN", 64498: "EXAMPLE-ORG"}
MEMBERS = {
    64496: ("EXCDN-TEST", "ARIN"),
    64497: ("EXHOST-TEST", "LACNIC"),
    64498: ("@family-1", "LACNIC"),
    64499: ("@family-1", "LACNIC"),
    64500: ("EXHOST-TEST", "LACNIC"),
    64501: ("@del-64501", "LACNIC"),
}
INCOMPLETE_MEMBERS = {
    64496: ("EXCDN-TEST", "ARIN"),
    64498: ("@del-64498", "LACNIC"),
    64499: ("@del-64499", "LACNIC"),
    64500: ("EXHOST-TEST", "LACNIC"),
}
BORGES_DAY = date(2026, 12, 18)
BORGES_REVISION = "0" * 40
BORGES_GROUPS: tuple[tuple[list[str], list[str], str, list[int]], ...] = (
    (
        ["org_EXCDN-TEST", "org_EXHOST-TEST"],
        ["Example CDN, Inc.", "Example Hosting S.A."],
        "Example CDN, Inc.",
        [64496, 64497, 64500],
    ),
    (["org_@family-1"], ["Organización de Ejemplo"], "Organización de Ejemplo", [64498]),
    (["org_NEW-TEST"], ["Example New Ltd."], "Example New Ltd.", [64501]),
)


def as2org_release(members: dict[int, tuple[str, str]] = MEMBERS) -> bytes:
    """Return a gzip-compressed AS2Org release in CAIDA's JSON Lines format."""
    records: list[dict[str, str]] = []
    for org_id, (name, country) in ORGANIZATIONS.items():
        record = {"country": country, "organizationId": org_id, "source": "TEST"}
        if name is not None:
            record["name"] = name
        records.append({**record, "type": "Organization"})
    for asn, (org_id, registry) in members.items():
        record = {"asn": str(asn), "organizationId": org_id, "source": registry, "type": "ASN"}
        if asn in AS_NAMES:
            record["name"] = AS_NAMES[asn]
        records.append(record)
    lines = "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records)
    return gzip.compress(lines.encode("utf-8"))


def write_pfx2as(path: Path, prefixes: tuple[tuple[str, int, str], ...]) -> Path:
    """Write a gzip-compressed pfx2as file: prefix, length and origins, tab-separated."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = "".join(f"{prefix}\t{length}\t{origins}\n" for prefix, length, origins in prefixes)
    path.write_bytes(gzip.compress(lines.encode("ascii")))
    return path


def write_pfx2as_cache(cache_dir: Path) -> None:
    """Lay out one snapshot per family as originet caches them after a download."""
    for dataset, family, prefixes in (
        ("routeviews-prefix2as", "rv2", PREFIXES_V4),
        ("routeviews6-prefix2as", "rv6", PREFIXES_V6),
    ):
        name = f"2026/12/routeviews-{family}-20261215-0000.pfx2as.gz"
        write_pfx2as(cache_dir / dataset / name, prefixes)
        index = cache_dir / dataset / "pfx2as-creation.log"
        index.write_text(f"# Format: 1\n# Fields: seqnum timestamp path\n1\t1797441479\t{name}\n")


def borges_mapping(
    groups: tuple[tuple[list[str], list[str], str, list[int]], ...] = BORGES_GROUPS,
) -> bytes:
    """Return a Borges mapping in Parquet, with the columns of the real one that are read."""
    strings, numbers = DataType.list(DataType.string()), DataType.list(DataType.int64())
    schema = Schema(
        [
            Field("group_id", strings),
            Field("group_name", strings),
            Field("primary_name", DataType.string()),
            Field("asns", numbers),
        ]
    )
    rows = (json.dumps(dict(zip(schema.names, group, strict=True))) for group in groups)
    buffer = BytesIO()
    write_parquet(read_json(BytesIO("\n".join(rows).encode()), schema), buffer)
    return buffer.getvalue()


def borges_run(day: str = "2026-12-18") -> bytes:
    """Return the file that dates a Borges run."""
    return json.dumps({"generated_at": f"{day}T23:21:03.230127"}).encode()


def borges_index(runs: Mapping[str, tuple[bytes, bytes]]) -> bytes:
    """Describe an archive as Hugging Face's API does, from the two files of each folder."""
    files: list[dict[str, Any]] = [{"rfilename": "README.md", "blobId": "1" * 40}]
    for folder, (mapping, run) in runs.items():
        blob = hashlib.sha1(b"blob %d\0" % len(run) + run).hexdigest()
        digest = hashlib.sha256(mapping).hexdigest()
        files += [
            {"rfilename": f"{folder}/{MAPPING_FILE}", "blobId": "2", "lfs": {"sha256": digest}},
            {"rfilename": f"{folder}/{RUN_FILE}", "blobId": blob},
            {"rfilename": f"{folder}/organizations.parquet", "blobId": "3" * 40},
        ]
    return json.dumps({"sha": BORGES_REVISION, "siblings": files}).encode()


def write_borges_archive(root: Path, runs: Mapping[str, tuple[bytes, bytes]]) -> None:
    """Lay out an archive below ``root`` with the paths of Hugging Face."""
    index = root / "api" / DATASET
    index.parent.mkdir(parents=True, exist_ok=True)
    index.write_bytes(borges_index(runs))
    write_borges_runs(root / DATASET / "resolve" / BORGES_REVISION, runs)


def write_borges_cache(cache: Path, runs: Mapping[str, tuple[bytes, bytes]]) -> None:
    """Fill a cache with the list of runs and the files of each run."""
    cache.mkdir(parents=True)
    (cache / "index.json").write_bytes(borges_index(runs))
    for snapshot in parse_index(borges_index(runs), "synthetic"):
        mapping, run = runs[snapshot.folder]
        for name, digest, data in (
            (MAPPING_FILE, snapshot.mapping_digest, mapping),
            (RUN_FILE, snapshot.run_digest, run),
        ):
            path = cache / snapshot.folder / digest / name
            path.parent.mkdir(parents=True)
            path.write_bytes(data)


def write_borges_runs(directory: Path, runs: Mapping[str, tuple[bytes, bytes]]) -> None:
    """Write the two files of each run into its folder."""
    for folder, (mapping, run) in runs.items():
        (directory / folder).mkdir(parents=True, exist_ok=True)
        (directory / folder / MAPPING_FILE).write_bytes(mapping)
        (directory / folder / RUN_FILE).write_bytes(run)


def synthetic_routing(directory: Path, org_source: OrgSource = OrgSource.AS2ORG) -> RoutingData:
    """Build routing data from the synthetic tables, reading them through originet."""
    table = Table.from_files(
        ipv4=write_pfx2as(directory / "v4.pfx2as.gz", PREFIXES_V4),
        ipv6=write_pfx2as(directory / "v6.pfx2as.gz", PREFIXES_V6),
    )
    release = parse_release(as2org_release(), RELEASE_DAY, source="synthetic")
    if org_source is OrgSource.AS2ORG:
        return RoutingData(table, release)
    snapshot = Snapshot("2026-12", BORGES_REVISION, "", "")
    return RoutingData(
        table, release, organizations=parse_run(borges_mapping(), BORGES_DAY, snapshot)
    )

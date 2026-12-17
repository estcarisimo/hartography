"""Synthetic CAIDA files for routing tests, so tests never reach the Internet.

Nothing here comes from a real CAIDA file: CAIDA's terms do not grant redistribution. The formats
follow CAIDA's own READMEs (``routeviews-prefix2as/README.txt`` and
``as-organizations/README.txt``, read on 2026-12-16). Prefixes are the documentation ranges of
RFC 5737 and RFC 3849, AS numbers those of RFC 5398, and the organizations are invented.
"""

import gzip
import json
from datetime import date
from pathlib import Path

from originet import Table

from hartography.as2org import parse_release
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


def synthetic_routing(directory: Path) -> RoutingData:
    """Build routing data from the synthetic tables, reading them through originet."""
    table = Table.from_files(
        ipv4=write_pfx2as(directory / "v4.pfx2as.gz", PREFIXES_V4),
        ipv6=write_pfx2as(directory / "v6.pfx2as.gz", PREFIXES_V6),
    )
    release = parse_release(as2org_release(), RELEASE_DAY, source="synthetic")
    return RoutingData(table, release)

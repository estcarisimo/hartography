"""Small routing datasets for tests, in the formats CAIDA publishes."""

import gzip
import json
from pathlib import Path

from originet import Table

from hartography.routing import RoutingData, Snapshot, parse_as2org

PFX2AS_V4 = "192.0.2.0\t24\t64500\n198.51.100.0\t24\t64510_64511\n203.0.113.0\t25\t64520\n"
PFX2AS_V6 = "2001:db8::\t32\t64510\n"
AS2ORG_RECORDS: list[dict[str, object]] = [
    {
        "type": "Organization",
        "organizationId": "ORG-EX",
        "name": "Example Hosting",
        "country": "AR",
    },
    {"type": "Organization", "organizationId": "ORG-CDN", "name": "Example CDN", "country": "US"},
    {"type": "ASN", "asn": "64500", "name": "EXAMPLE-HOST", "organizationId": "ORG-EX"},
    {"type": "ASN", "asn": "64510", "name": "EXAMPLE-CDN", "organizationId": "ORG-CDN"},
    {"type": "ASN", "asn": "64511", "name": "EXAMPLE-CDN-2", "organizationId": "ORG-CDN"},
]


def as2org_text(records: list[dict[str, object]] | None = None) -> str:
    """Return AS Organizations records as JSON Lines."""
    return "".join(json.dumps(record) + "\n" for record in records or AS2ORG_RECORDS)


def write_as2org(path: Path, records: list[dict[str, object]] | None = None) -> Path:
    """Write a gzip-compressed AS Organizations file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress(as2org_text(records).encode()))
    return path


def make_table(directory: Path) -> Table:
    """Return an originet table over the test prefixes."""
    directory.mkdir(parents=True, exist_ok=True)
    v4 = directory / "test-v4.pfx2as"
    v6 = directory / "test-v6.pfx2as"
    v4.write_text(PFX2AS_V4)
    v6.write_text(PFX2AS_V6)
    return Table.from_files(ipv4=v4, ipv6=v6)


def make_routing(directory: Path) -> RoutingData:
    """Return routing data over the test prefixes and organizations."""
    return RoutingData(
        table=make_table(directory),
        as2org=parse_as2org(as2org_text().splitlines()),
        snapshots=(
            Snapshot("pfx2as-ipv4", "2026-12-01", "routeviews-rv2-20261201-1200.pfx2as.gz"),
            Snapshot("as2org", "2026-10-01", "20261001.as-org2info.jsonl.gz"),
        ),
    )

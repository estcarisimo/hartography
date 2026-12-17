import gzip
import io
import logging
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import IO, Any

import pytest
from routing_data import as2org_text, make_routing, make_table, write_as2org

from hartography import routing
from hartography.har import AddressSummary
from hartography.routing import (
    AS2ORG_BASE_URL,
    AddressOrigin,
    AsInfo,
    OrganizationShare,
    RoutingError,
    Snapshot,
    annotate,
    as2org_date,
    by_organization,
    default_cache_dir,
    fetch_as2org,
    load_routing,
    parse_as2org,
    pfx2as_snapshots,
    read_as2org,
    resolve,
)

CDN = AsInfo(64510, "EXAMPLE-CDN", "ORG-CDN", "Example CDN", "US")
HOST = AsInfo(64500, "EXAMPLE-HOST", "ORG-EX", "Example Hosting", "AR")


@pytest.mark.behaviour
def test_parse_as2org_joins_ases_to_their_organizations() -> None:
    table = parse_as2org(as2org_text().splitlines())
    assert table[64500] == HOST
    assert table[64510] == CDN
    assert table[64511] == AsInfo(64511, "EXAMPLE-CDN-2", "ORG-CDN", "Example CDN", "US")
    assert set(table) == {64500, 64510, 64511}


@pytest.mark.behaviour
def test_parse_as2org_skips_unusable_lines(caplog: pytest.LogCaptureFixture) -> None:
    lines = [
        "",
        "# comment",
        "not json",
        "[1, 2]",
        '{"type": "ASN", "asn": "x", "name": "BAD"}',
        '{"type": "ASN", "asn": true, "name": "BOOL"}',
        '{"type": "ASN", "asn": 4294967296, "name": "TOO-BIG"}',
        '{"type": "Organization", "name": "No id"}',
        '{"type": "ASN", "asn": 65000, "name": " NO-ORG "}',
        '{"type": "ASN", "asn": "65001", "org_id": "ORG-MISSING"}',
        '{"type": "ASN", "asn": "65002", "name": "", "organizationId": "ORG-A"}',
        '{"type": "Organization", "org_id": "ORG-A", "name": "Alias Org", "country": ""}',
    ]
    with caplog.at_level(logging.DEBUG, logger="hartography.routing"):
        table = parse_as2org(lines)
    assert table == {
        65000: AsInfo(65000, "NO-ORG", None, None, None),
        65001: AsInfo(65001, None, "ORG-MISSING", None, None),
        65002: AsInfo(65002, None, "ORG-A", "Alias Org", None),
    }
    assert "skipped 6 unusable AS Organizations records" in caplog.text


@pytest.mark.behaviour
def test_read_as2org_reads_gzip_and_plain_files(tmp_path: Path) -> None:
    compressed = write_as2org(tmp_path / "20261001.as-org2info.jsonl.gz")
    plain = tmp_path / "plain.jsonl"
    plain.write_text(as2org_text())
    assert read_as2org(compressed) == read_as2org(plain)
    assert len(read_as2org(plain)) == 3


@pytest.mark.behaviour
def test_read_as2org_reports_a_corrupt_file(tmp_path: Path) -> None:
    broken = tmp_path / "20261001.as-org2info.jsonl.gz"
    broken.write_bytes(gzip.compress(as2org_text().encode())[:40])
    with pytest.raises(RoutingError, match="could not read the AS Organizations file"):
        read_as2org(broken)


@pytest.mark.behaviour
def test_read_as2org_reports_a_corrupted_deflate_body(tmp_path: Path) -> None:
    payload = bytearray(gzip.compress(as2org_text().encode()))
    payload[30:60] = bytes(byte ^ 0xFF for byte in payload[30:60])
    broken = tmp_path / "20261001.as-org2info.jsonl.gz"
    broken.write_bytes(bytes(payload))
    with pytest.raises(RoutingError, match="could not read the AS Organizations file"):
        read_as2org(broken)


@pytest.mark.behaviour
def test_read_as2org_rejects_a_file_without_as_records(tmp_path: Path) -> None:
    page = tmp_path / "20261001.as-org2info.jsonl.gz"
    page.write_bytes(gzip.compress(b"<html>Service unavailable</html>\n"))
    with pytest.raises(RoutingError, match="holds no AS records"):
        read_as2org(page)


@pytest.mark.behaviour
@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("20261001.as-org2info.jsonl.gz", "2026-10-01"),
        ("20261301.as-org2info.jsonl.gz", None),
        ("20261001.as-org2info.txt.gz", None),
        ("x20261001.as-org2info.jsonl.gz", None),
    ],
)
def test_as2org_date(name: str, expected: str | None) -> None:
    assert as2org_date(Path(name)) == expected


@pytest.mark.behaviour
def test_default_cache_dir_follows_xdg(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    assert default_cache_dir() == tmp_path / "hartography"
    monkeypatch.delenv("XDG_CACHE_HOME")
    assert default_cache_dir() == Path.home() / ".cache" / "hartography"


LISTING = (
    '<a href="20260701.as-org2info.jsonl.gz">x</a>'
    '<a href="20261001.as-org2info.jsonl.gz">x</a>'
    '<a href="20261001.as-org2info.txt.gz">x</a>'
    '<a href="20269901.as-org2info.jsonl.gz">x</a>'
)


class FakeServer:
    def __init__(self, files: dict[str, bytes], fail: set[str] | None = None) -> None:
        self.files = files
        self.fail = fail or set()
        self.requests: list[str] = []

    def __call__(self, url: str) -> IO[bytes]:
        self.requests.append(url)
        if url in self.fail:
            raise OSError(f"cannot reach {url}")
        return io.BytesIO(self.files[url])


class SizedResponse(io.BytesIO):
    def __init__(self, body: bytes, length: int) -> None:
        super().__init__(body)
        self.headers = {"Content-Length": str(length)}


def _server(fail: set[str] | None = None) -> FakeServer:
    payload = gzip.compress(as2org_text().encode())
    return FakeServer(
        {
            AS2ORG_BASE_URL: LISTING.encode(),
            AS2ORG_BASE_URL + "20261001.as-org2info.jsonl.gz": payload,
        },
        fail,
    )


@pytest.mark.behaviour
def test_fetch_as2org_downloads_the_newest_listed_snapshot(tmp_path: Path) -> None:
    server = _server()
    path = fetch_as2org(tmp_path, opener=server)
    assert path == tmp_path / "as2org" / "20261001.as-org2info.jsonl.gz"
    assert read_as2org(path)[64500] == HOST
    assert server.requests == [AS2ORG_BASE_URL, AS2ORG_BASE_URL + "20261001.as-org2info.jsonl.gz"]
    assert sorted(item.name for item in (tmp_path / "as2org").iterdir()) == [
        ".checked",
        "20261001.as-org2info.jsonl.gz",
    ]


@pytest.mark.behaviour
def test_fetch_as2org_uses_a_recently_checked_cache_without_going_online(tmp_path: Path) -> None:
    fetch_as2org(tmp_path, opener=_server())
    server = _server()
    assert fetch_as2org(tmp_path, opener=server).name == "20261001.as-org2info.jsonl.gz"
    assert server.requests == []


@pytest.mark.behaviour
def test_fetch_as2org_checks_again_after_a_week(tmp_path: Path) -> None:
    fetch_as2org(tmp_path, opener=_server())
    week_ago = time.time() - 8 * 24 * 3600
    os.utime(tmp_path / "as2org" / ".checked", (week_ago, week_ago))
    server = _server()
    fetch_as2org(tmp_path, opener=server)
    assert server.requests == [AS2ORG_BASE_URL]


@pytest.mark.behaviour
def test_fetch_as2org_falls_back_to_the_cache_when_offline_or_unreachable(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    cached = write_as2org(tmp_path / "as2org" / "20260401.as-org2info.jsonl.gz")
    assert fetch_as2org(tmp_path, offline=True, opener=_server({AS2ORG_BASE_URL})) == cached
    with caplog.at_level(logging.WARNING, logger="hartography.routing"):
        assert fetch_as2org(tmp_path, opener=_server({AS2ORG_BASE_URL})) == cached
    assert "could not check for a newer one" in caplog.text


@pytest.mark.behaviour
def test_fetch_as2org_without_a_cache_reports_why(tmp_path: Path) -> None:
    with pytest.raises(RoutingError, match="cached .*; run once without --offline"):
        fetch_as2org(tmp_path, offline=True, opener=_server())
    with pytest.raises(RoutingError, match="could not download .*; check the connection or pass"):
        fetch_as2org(tmp_path, opener=_server({AS2ORG_BASE_URL}))
    empty = FakeServer({AS2ORG_BASE_URL: b"<html></html>"})
    with pytest.raises(RoutingError, match="no AS Organizations snapshot is listed"):
        fetch_as2org(tmp_path, opener=empty)


class BrokenStream(io.BytesIO):
    def read(self, size: int | None = -1) -> bytes:
        raise OSError("connection reset")


@pytest.mark.behaviour
def test_a_failed_download_leaves_no_partial_file(tmp_path: Path) -> None:
    server = _server()

    def opener(url: str) -> IO[bytes]:
        if url.endswith(".jsonl.gz"):
            return BrokenStream()
        return server(url)

    with pytest.raises(RoutingError, match="connection reset"):
        fetch_as2org(tmp_path, opener=opener)
    assert list((tmp_path / "as2org").iterdir()) == []


@pytest.mark.behaviour
def test_a_short_download_is_not_cached(tmp_path: Path) -> None:
    server = _server()
    payload = gzip.compress(as2org_text().encode())

    def opener(url: str) -> IO[bytes]:
        if url.endswith(".jsonl.gz"):
            return SizedResponse(payload[: len(payload) // 2], len(payload))
        return server(url)

    with pytest.raises(RoutingError, match=f"downloaded {len(payload) // 2} of {len(payload)}"):
        fetch_as2org(tmp_path, opener=opener)
    assert list((tmp_path / "as2org").iterdir()) == []


@pytest.mark.behaviour
def test_an_unreadable_download_is_not_cached(tmp_path: Path) -> None:
    server = _server()
    payload = gzip.compress(as2org_text().encode())

    def opener(url: str) -> IO[bytes]:
        if url.endswith(".jsonl.gz"):
            return io.BytesIO(payload[: len(payload) // 2])
        return server(url)

    with pytest.raises(RoutingError, match="could not read the AS Organizations file"):
        fetch_as2org(tmp_path, opener=opener)
    assert list((tmp_path / "as2org").iterdir()) == []


@pytest.mark.behaviour
def test_resolve_finds_prefix_origins_and_names(tmp_path: Path) -> None:
    data = make_routing(tmp_path)
    origins = resolve(data, ["192.0.2.10", "198.51.100.7", "2001:db8::7", "10.0.0.1", "192.0.2.10"])
    assert list(origins) == ["192.0.2.10", "198.51.100.7", "2001:db8::7", "10.0.0.1"]
    assert origins["192.0.2.10"] == AddressOrigin(
        "192.0.2.10", "192.0.2.0/24", 64500, (64500,), HOST
    )
    assert origins["198.51.100.7"] == AddressOrigin(
        "198.51.100.7", "198.51.100.0/24", 64510, (64510, 64511), CDN
    )
    assert origins["2001:db8::7"].asn == 64510
    assert origins["10.0.0.1"] == AddressOrigin("10.0.0.1", None, None, (), None)


@pytest.mark.behaviour
def test_resolve_keeps_an_as_missing_from_as2org(tmp_path: Path) -> None:
    origins = resolve(make_routing(tmp_path), ["203.0.113.9"])
    assert origins["203.0.113.9"] == AddressOrigin(
        "203.0.113.9", "203.0.113.0/25", 64520, (64520,), None
    )


ADDRESSES = [
    AddressSummary("198.51.100.7", ("cdn.example.test",), 4, 9000),
    AddressSummary("2001:db8::7", ("cdn.example.test", "img.example.test"), 2, 1000),
    AddressSummary("192.0.2.10", ("www.example.test",), 3, 3000),
    AddressSummary("203.0.113.9", ("ads.example.test",), 1, 500),
    AddressSummary("10.0.0.1", ("intranet.example.test",), 1, 200),
    AddressSummary(None, ("www.example.test",), 2, 300),
]


@pytest.mark.math
def test_by_organization_matches_a_hand_count(tmp_path: Path) -> None:
    data = make_routing(tmp_path)
    origins = resolve(data, [address.ip for address in ADDRESSES if address.ip])
    assert by_organization(ADDRESSES, origins) == [
        OrganizationShare(
            "ORG-CDN",
            "Example CDN",
            "US",
            (64510,),
            ("cdn.example.test", "img.example.test"),
            6,
            10000,
        ),
        OrganizationShare(
            "ORG-EX", "Example Hosting", "AR", (64500,), ("www.example.test",), 3, 3000
        ),
        OrganizationShare("AS64520", None, None, (64520,), ("ads.example.test",), 1, 500),
        OrganizationShare(
            None, None, None, (), ("intranet.example.test", "www.example.test"), 3, 500
        ),
    ]


@pytest.mark.math
def test_by_organization_adds_up_to_the_address_totals(tmp_path: Path) -> None:
    origins = resolve(make_routing(tmp_path), [a.ip for a in ADDRESSES if a.ip])
    shares = by_organization(ADDRESSES, origins)
    assert sum(share.transfer_bytes for share in shares) == sum(a.transfer_bytes for a in ADDRESSES)
    assert sum(share.requests for share in shares) == sum(a.requests for a in ADDRESSES)


@pytest.mark.behaviour
def test_by_organization_names_an_as_without_an_organization() -> None:
    nameless = AsInfo(65000, "LONELY-AS", None, None, None)
    origins = {"192.0.2.1": AddressOrigin("192.0.2.1", "192.0.2.0/24", 65000, (65000,), nameless)}
    shares = by_organization([AddressSummary("192.0.2.1", ("a.test",), 1, 10)], origins)
    assert shares == [OrganizationShare("AS65000", "LONELY-AS", None, (65000,), ("a.test",), 1, 10)]


@pytest.mark.behaviour
def test_annotate_resolves_and_groups(tmp_path: Path) -> None:
    data = make_routing(tmp_path)
    result = annotate(data, ADDRESSES)
    assert result.snapshots == data.snapshots
    assert set(result.origins) == {a.ip for a in ADDRESSES if a.ip}
    assert result.organizations[0].org_id == "ORG-CDN"


class FakeTable:
    snapshots: list[dict[str, Any]] = [
        {
            "family": "ipv4",
            "source": "caida",
            "date": "2026-12-01",
            "file": "routeviews-rv2-20261201-1200.pfx2as.gz",
            "location": "/home/someone/.cache/x/routeviews-rv2-20261201-1200.pfx2as.gz",
            "prefixes": 1000,
        },
        {"family": "ipv6", "source": "local", "date": None, "file": None, "location": None},
    ]


@pytest.mark.behaviour
def test_pfx2as_snapshots_drop_local_paths() -> None:
    assert pfx2as_snapshots(FakeTable()) == (  # type: ignore[arg-type]
        Snapshot("pfx2as-ipv4", "2026-12-01", "routeviews-rv2-20261201-1200.pfx2as.gz"),
        Snapshot("pfx2as-ipv6", None, None),
    )


@contextmanager
def _patched_from_caida(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, error: Exception | None = None
) -> Iterator[dict[str, Any]]:
    seen: dict[str, Any] = {}

    def from_caida(**options: Any) -> Any:
        seen.update(options)
        if error is not None:
            raise error
        return make_table(tmp_path / "tables")

    monkeypatch.setattr("hartography.routing.Table.from_caida", staticmethod(from_caida))
    yield seen


@pytest.mark.behaviour
def test_load_routing_uses_the_cache_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    write_as2org(tmp_path / "cache" / "as2org" / "20261001.as-org2info.jsonl.gz")
    with _patched_from_caida(monkeypatch, tmp_path) as seen:
        data = load_routing(tmp_path / "cache", offline=True)
    assert seen == {"cache_dir": tmp_path / "cache" / "pfx2as", "offline": True}
    assert data.as2org[64500] == HOST
    assert data.snapshots[-1] == Snapshot("as2org", "2026-10-01", "20261001.as-org2info.jsonl.gz")
    assert [snapshot.dataset for snapshot in data.snapshots[:-1]] == ["pfx2as-ipv4", "pfx2as-ipv6"]


@pytest.mark.behaviour
@pytest.mark.parametrize(
    ("offline", "hint"),
    [
        (False, "check the connection or pass --no-asn"),
        (True, "run once without --offline to download it"),
    ],
)
def test_load_routing_reports_a_prefix_table_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, offline: bool, hint: str
) -> None:
    with (
        _patched_from_caida(monkeypatch, tmp_path, RuntimeError("proxy said no")),
        pytest.raises(
            RoutingError, match=f"prefix-to-AS snapshot: proxy said no; {hint}, "
        ) as caught,
    ):
        load_routing(tmp_path, offline=offline)
    assert str(caught.value).endswith(f"delete {tmp_path / 'pfx2as'} if a cached file is damaged")


@pytest.mark.behaviour
def test_load_routing_drops_an_unreadable_cached_snapshot(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    directory = tmp_path / "cache" / "as2org"
    directory.mkdir(parents=True)
    broken = directory / "20261001.as-org2info.jsonl.gz"
    broken.write_bytes(gzip.compress(as2org_text().encode())[:40])
    (directory / ".checked").touch()
    with (
        _patched_from_caida(monkeypatch, tmp_path),
        pytest.raises(RoutingError, match="deleted it, run again without --offline to download"),
    ):
        load_routing(tmp_path / "cache", offline=True)
    assert list(directory.iterdir()) == []


@pytest.mark.behaviour
def test_load_routing_keeps_a_cached_snapshot_it_may_not_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cached = write_as2org(tmp_path / "cache" / "as2org" / "20261001.as-org2info.jsonl.gz")

    def denied(path: Path) -> dict[int, AsInfo]:
        raise RoutingError("could not read it") from PermissionError(13, "Permission denied")

    monkeypatch.setattr("hartography.routing.read_as2org", denied)
    with (
        _patched_from_caida(monkeypatch, tmp_path),
        pytest.raises(RoutingError, match="check the permissions of"),
    ):
        load_routing(tmp_path / "cache", offline=True)
    assert cached.exists()


@pytest.mark.behaviour
def test_load_routing_reports_a_damaged_snapshot_it_cannot_delete(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cached = write_as2org(tmp_path / "cache" / "as2org" / "20261001.as-org2info.jsonl.gz")

    def damaged(path: Path) -> dict[int, AsInfo]:
        raise RoutingError("could not read it")

    def refuse(self: Path, missing_ok: bool = False) -> None:
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr("hartography.routing.read_as2org", damaged)
    monkeypatch.setattr(Path, "unlink", refuse)
    with (
        _patched_from_caida(monkeypatch, tmp_path),
        pytest.raises(RoutingError, match="could not delete it .*delete it by hand"),
    ):
        load_routing(tmp_path / "cache", offline=True)
    assert cached.exists()


@pytest.mark.behaviour
def test_a_downloaded_snapshot_is_readable_by_other_users(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr("hartography.routing._umask", lambda: 0o022)
    path = fetch_as2org(tmp_path, opener=_server())
    assert path.stat().st_mode & 0o777 == 0o644


@pytest.mark.behaviour
def test_open_url_sends_the_user_agent_and_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def urlopen(request: Any, timeout: float) -> IO[bytes]:
        seen["agent"] = request.get_header("User-agent")
        seen["url"] = request.full_url
        seen["timeout"] = timeout
        return io.BytesIO(b"ok")

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    assert routing._open_url(AS2ORG_BASE_URL).read() == b"ok"
    assert seen == {
        "agent": routing.USER_AGENT,
        "url": AS2ORG_BASE_URL,
        "timeout": routing.DOWNLOAD_TIMEOUT,
    }

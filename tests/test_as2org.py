import gzip
import hashlib
import logging
import os
import time
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest
from routing_data import INCOMPLETE_MEMBERS, RELEASE_DAY, as2org_release
from sites import serve_directory, serve_truncated

from hartography.as2org import (
    INDEX_MAX_AGE_SECONDS,
    DownloadError,
    Organization,
    RoutingDataError,
    UpdateCheck,
    load_as_organizations,
    parse_release,
)


@pytest.fixture
def caida(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Directory behind a local stand-in for CAIDA's AS2Org directory."""
    root = tmp_path / "caida"
    root.mkdir()
    for stamp in ("20261101", "20261201"):
        (root / f"{stamp}.as-org2info.jsonl.gz").write_bytes(as2org_release())
        (root / f"{stamp}.as-org2info.txt.gz").write_bytes(b"not read")
    with serve_directory(root) as url:
        monkeypatch.setattr("hartography.as2org.AS2ORG_URL", url)
        yield root


def _age_index(cache: Path, seconds: float) -> None:
    moment = time.time() - seconds
    os.utime(cache / "index.html", (moment, moment))


@pytest.mark.behaviour
def test_parse_release_maps_as_numbers_to_named_organizations() -> None:
    data = as2org_release()
    release = parse_release(data, RELEASE_DAY, source="test")
    assert release.organizations == {
        64496: Organization("EXCDN-TEST", "Example CDN, Inc.", "US"),
        64497: Organization("EXHOST-TEST", "Example Hosting S.A.", "AR"),
        64498: Organization("@family-1", "Organización de Ejemplo", None),
        64499: Organization("@family-1", "Organización de Ejemplo", None),
        64500: Organization("EXHOST-TEST", "Example Hosting S.A.", "AR"),
    }
    assert release.as_names == {64496: "EXAMPLE-CDN", 64498: "EXAMPLE-ORG"}
    assert release.file == "20261201.as-org2info.jsonl.gz"
    assert release.sha256 == hashlib.sha256(data).hexdigest()
    assert release.incomplete_registries == ()


@pytest.mark.behaviour
def test_parse_release_warns_about_a_registry_without_organizations(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(logging.getLogger("hartography"), "propagate", True)
    release = parse_release(as2org_release(INCOMPLETE_MEMBERS), RELEASE_DAY, source="test")
    assert release.incomplete_registries == ("LACNIC",)
    assert "no organization for most AS numbers of LACNIC" in caplog.text


@pytest.mark.behaviour
@pytest.mark.parametrize(
    "data",
    [
        b"<html>login</html>",
        as2org_release()[:-20],
        as2org_release()[:10] + b"\xff" * 40,
        gzip.compress(b"not json\n"),
        gzip.compress(b'{"type": "ASN", "asn": "64496"}\n'),
        gzip.compress(b"[]\n"),
        gzip.compress(b""),
    ],
)
def test_parse_release_rejects_other_content(data: bytes) -> None:
    with pytest.raises(RoutingDataError, match="somewhere"):
        parse_release(data, RELEASE_DAY, source="somewhere")


def _take_down(caida: Path) -> None:
    for path in caida.iterdir():
        path.unlink()


@pytest.mark.behaviour
def test_load_downloads_the_newest_release_once(caida: Path, tmp_path: Path) -> None:
    cache = tmp_path / "cache" / "as2org"
    first = load_as_organizations(cache)
    assert (first.release, first.update_check) == (date(2026, 12, 1), UpdateCheck.OK)
    assert sorted(path.name for path in cache.iterdir()) == [
        "20261201.as-org2info.jsonl.gz",
        "index.html",
    ]
    _take_down(caida)
    assert load_as_organizations(cache) == first


@pytest.mark.behaviour
def test_load_sees_a_new_release_when_the_list_is_old(caida: Path, tmp_path: Path) -> None:
    load_as_organizations(tmp_path / "cache")
    (caida / "20270101.as-org2info.jsonl.gz").write_bytes(as2org_release())
    assert load_as_organizations(tmp_path / "cache").release == date(2026, 12, 1)
    _age_index(tmp_path / "cache", INDEX_MAX_AGE_SECONDS + 60)
    assert load_as_organizations(tmp_path / "cache").release == date(2027, 1, 1)


@pytest.mark.behaviour
def test_load_takes_the_newest_release_on_or_before_a_day(caida: Path, tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    assert load_as_organizations(cache, day=date(2026, 11, 30)).release == date(2026, 11, 1)
    _take_down(caida)
    _age_index(cache, 100 * INDEX_MAX_AGE_SECONDS)
    again = load_as_organizations(cache, day=date(2026, 11, 30))
    assert (again.release, again.update_check) == (date(2026, 11, 1), UpdateCheck.OK)
    with pytest.raises(RoutingDataError, match="no release on or before 2026-10-31"):
        load_as_organizations(cache, day=date(2026, 10, 31))


@pytest.mark.behaviour
@pytest.mark.parametrize(("day", "warned"), [(date(2027, 3, 31), False), (date(2027, 4, 1), True)])
def test_load_warns_about_a_release_much_older_than_the_day(
    caida: Path,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    day: date,
    warned: bool,
) -> None:
    monkeypatch.setattr(logging.getLogger("hartography"), "propagate", True)
    assert load_as_organizations(tmp_path / "cache", day=day).release == date(2026, 12, 1)
    assert ("is from 2026-12-01, 121 days earlier" in caplog.text) is warned


@pytest.mark.behaviour
def test_an_outage_uses_the_cached_release_and_says_so(
    caida: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(logging.getLogger("hartography"), "propagate", True)
    cache = tmp_path / "cache"
    load_as_organizations(cache)
    _age_index(cache, INDEX_MAX_AGE_SECONDS + 60)
    monkeypatch.setattr("hartography.as2org.AS2ORG_URL", "http://127.0.0.1:9/")
    release = load_as_organizations(cache)
    assert (release.release, release.update_check) == (date(2026, 12, 1), UpdateCheck.FAILED)
    assert "using the cached one of 2026-12-01" in caplog.text


@pytest.mark.behaviour
@pytest.mark.parametrize("body", [None, b"<html>maintenance</html>"])
def test_a_new_release_that_fails_to_download_leaves_the_cached_one(
    caida: Path, tmp_path: Path, body: bytes | None
) -> None:
    cache = tmp_path / "cache"
    load_as_organizations(cache)
    name = "20270101.as-org2info.jsonl.gz"
    (cache / "index.html").write_text(f'<a href="{name}">')
    if body is not None:
        (caida / name).write_bytes(body)
    release = load_as_organizations(cache)
    assert (release.release, release.update_check) == (date(2026, 12, 1), UpdateCheck.FAILED)
    assert not (cache / name).exists()


@pytest.mark.behaviour
def test_load_downloads_an_unreadable_cached_release_again(caida: Path, tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    load_as_organizations(cache)
    path = cache / "20261201.as-org2info.jsonl.gz"
    path.write_bytes(b"broken")
    with pytest.raises(RoutingDataError, match="not a valid AS2Org release"):
        load_as_organizations(cache, offline=True)
    assert load_as_organizations(cache).update_check is UpdateCheck.OK
    assert path.read_bytes() == as2org_release_in(caida)


def as2org_release_in(caida: Path) -> bytes:
    """Content of the newest release on the stand-in server."""
    return (caida / "20261201.as-org2info.jsonl.gz").read_bytes()


@pytest.mark.behaviour
def test_load_offline_uses_the_newest_cached_release(caida: Path, tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    with pytest.raises(RoutingDataError, match="offline and no AS2Org release is cached"):
        load_as_organizations(cache, offline=True)
    load_as_organizations(cache)
    _take_down(caida)
    _age_index(cache, 100 * INDEX_MAX_AGE_SECONDS)
    release = load_as_organizations(cache, offline=True)
    assert (release.release, release.update_check) == (date(2026, 12, 1), UpdateCheck.SKIPPED)
    with pytest.raises(RoutingDataError, match="offline and no AS2Org release is cached"):
        load_as_organizations(cache, day=date(2026, 11, 30), offline=True)


@pytest.mark.behaviour
def test_load_does_not_cache_what_is_not_a_release(caida: Path, tmp_path: Path) -> None:
    (caida / "20261201.as-org2info.jsonl.gz").write_bytes(b"<html>maintenance</html>")
    with pytest.raises(DownloadError, match="not a valid AS2Org release"):
        load_as_organizations(tmp_path / "cache")
    assert not (tmp_path / "cache" / "20261201.as-org2info.jsonl.gz").exists()
    _take_down(caida)
    (tmp_path / "cache" / "index.html").unlink()
    with pytest.raises(DownloadError, match="no AS2Org release is listed"):
        load_as_organizations(tmp_path / "cache")
    assert list((tmp_path / "cache").iterdir()) == []


@pytest.mark.behaviour
def test_load_rejects_a_download_shorter_than_announced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with serve_truncated() as url:
        monkeypatch.setattr("hartography.as2org.AS2ORG_URL", url)
        with pytest.raises(DownloadError, match="IncompleteRead"):
            load_as_organizations(tmp_path / "cache")


@pytest.mark.behaviour
def test_load_reports_a_cache_it_cannot_use(caida: Path, tmp_path: Path) -> None:
    (tmp_path / "file").write_text("")
    with pytest.raises(RoutingDataError, match="could not write"):
        load_as_organizations(tmp_path / "file" / "as2org")
    cache = tmp_path / "cache"
    (cache / "index.html").mkdir(parents=True)
    with pytest.raises(RoutingDataError, match="could not read"):
        load_as_organizations(cache)
    (cache / "20261201.as-org2info.jsonl.gz").mkdir()
    with pytest.raises(RoutingDataError, match="could not read"):
        load_as_organizations(cache, offline=True)

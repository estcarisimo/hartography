import hashlib
import logging
import os
import time
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest
from routing_data import (
    BORGES_DAY,
    BORGES_GROUPS,
    BORGES_REVISION,
    borges_index,
    borges_mapping,
    borges_run,
    write_borges_archive,
)
from sites import serve_directory

from hartography.as2org import (
    INDEX_MAX_AGE_SECONDS,
    DownloadError,
    Organization,
    OrgSource,
    RoutingDataError,
    UpdateCheck,
)
from hartography.borges import DATASET, MAPPING_FILE, Snapshot, load_borges, parse_index, parse_run

RUNS = {
    "2025-09": (borges_mapping(BORGES_GROUPS[:2]), borges_run("2025-09-29")),
    "2026-12": (borges_mapping(), borges_run()),
}
SNAPSHOT = Snapshot("2026-12", BORGES_REVISION, "", "")
NOWHERE = "http://127.0.0.1:9/"


@pytest.fixture
def archive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Directory behind a local stand-in for Hugging Face."""
    root = tmp_path / "hub"
    write_borges_archive(root, RUNS)
    with serve_directory(root) as url:
        monkeypatch.setattr("hartography.borges.HUB_URL", url)
        yield root


def _cached(cache: Path, folder: str) -> Path:
    digest = hashlib.sha256(RUNS[folder][0]).hexdigest()
    return cache / folder / digest / MAPPING_FILE


def _age_index(cache: Path) -> None:
    moment = time.time() - INDEX_MAX_AGE_SECONDS - 60
    os.utime(cache / "index.json", (moment, moment))


@pytest.mark.behaviour
def test_parse_run_maps_as_numbers_to_merged_organizations() -> None:
    data = borges_mapping()
    run = parse_run(data, BORGES_DAY, SNAPSHOT)
    merged = Organization("org_EXCDN-TEST", "Example CDN, Inc.", None, ("Example Hosting S.A.",))
    assert run.organizations == {
        64496: merged,
        64497: merged,
        64500: merged,
        64498: Organization("org_@family-1", "Organización de Ejemplo", None),
        64501: Organization("org_NEW-TEST", "Example New Ltd.", None),
    }
    assert (run.source, run.release) == (OrgSource.BORGES, BORGES_DAY)
    assert run.sha256 == hashlib.sha256(data).hexdigest()
    assert run.as_names == {}
    assert run.incomplete_registries is None


@pytest.mark.behaviour
def test_an_as_in_two_organizations_reads_as_unknown(caplog: pytest.LogCaptureFixture) -> None:
    groups = (*BORGES_GROUPS, (["org_OTHER"], ["Other"], "Other", [64498, 64502]))
    with caplog.at_level(logging.WARNING, logger="hartography"):
        run = parse_run(borges_mapping(groups), BORGES_DAY, SNAPSHOT)
    assert 64498 not in run.organizations
    assert run.organizations[64502].name == "Other"
    assert "1 AS numbers in more than one organization" in caplog.text


@pytest.mark.behaviour
def test_an_organization_without_a_name_reads_as_unknown() -> None:
    groups = (*BORGES_GROUPS, (["org_NAMELESS"], [], "", [64502]))
    assert 64502 not in parse_run(borges_mapping(groups), BORGES_DAY, SNAPSHOT).organizations


@pytest.mark.behaviour
def test_a_placeholder_of_the_pipeline_is_not_a_name(caplog: pytest.LogCaptureFixture) -> None:
    placeholder = "Multi-Source Group (llm_detected, sibling_as)"
    groups = (
        (["org_A", "multisource_1"], ["Example A", placeholder], "Example A", [64496]),
        (["multisource_2"], [placeholder], placeholder, [64496, 64497, 64498]),
        (["org_B"], ["Multi-Source Group"], "Multi-Source Group", [64500]),
    )
    with caplog.at_level(logging.WARNING, logger="hartography"):
        run = parse_run(borges_mapping(groups[:1]), BORGES_DAY, SNAPSHOT)
        assert run.organizations == {64496: Organization("org_A", "Example A", None)}
        assert not caplog.records
        run = parse_run(borges_mapping(groups), BORGES_DAY, SNAPSHOT)
    assert run.organizations == {64500: Organization("org_B", "Multi-Source Group", None)}
    assert "3 AS numbers in organizations without a name" in caplog.text


@pytest.mark.behaviour
@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"", "is not a valid Borges mapping"),
        (b"<html>maintenance</html>", "is not a valid Borges mapping"),
        (borges_mapping()[:8] + b"\xff" * 40 + borges_mapping()[48:], "is not a valid"),
        (borges_mapping()[:60] + borges_mapping()[-300:], "is not a valid Borges mapping"),
        (borges_mapping((([], ["A"], "A", [64496]),)), "without an identifier"),
        (borges_mapping(((["org_A"], ["A"], "A", []),)), "has no AS numbers"),
    ],
)
def test_parse_run_rejects_what_is_not_a_mapping(data: bytes, message: str) -> None:
    with pytest.raises(RoutingDataError, match=message):
        parse_run(data, BORGES_DAY, SNAPSHOT)


@pytest.mark.behaviour
def test_parse_index_lists_the_runs_newest_first() -> None:
    snapshots = parse_index(borges_index(RUNS), "test")
    assert [snapshot.folder for snapshot in snapshots] == ["2026-12", "2025-09"]
    assert snapshots[0].mapping_digest == hashlib.sha256(RUNS["2026-12"][0]).hexdigest()


@pytest.mark.behaviour
@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"<html>", "does not describe"),
        (b"[]", "does not describe"),
        (b'{"siblings": []}', "lists no Borges run"),
        (
            b'{"sha": "0", "siblings": [{"rfilename": "2026-12/%s"}]}' % MAPPING_FILE.encode(),
            "does not describe",
        ),
        (
            borges_index(RUNS).replace(
                hashlib.sha256(RUNS["2026-12"][0]).hexdigest().encode(), b"../../outside"
            ),
            "a digest is not hexadecimal",
        ),
    ],
)
def test_parse_index_rejects_what_is_not_the_archive(data: bytes, message: str) -> None:
    with pytest.raises(RoutingDataError, match=message):
        parse_index(data, "test")


@pytest.mark.behaviour
def test_load_downloads_the_newest_run_once(
    archive: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = tmp_path / "cache" / "borges"
    run = load_borges(cache)
    assert (run.release, run.update_check) == (BORGES_DAY, UpdateCheck.OK)
    assert run.location.endswith(f"/resolve/{BORGES_REVISION}/2026-12/{MAPPING_FILE}")
    assert not (cache / "2025-09").exists()
    monkeypatch.setattr("hartography.borges.HUB_URL", NOWHERE)
    assert load_borges(cache).organizations == run.organizations


@pytest.mark.behaviour
def test_load_takes_the_newest_run_on_or_before_a_day(
    archive: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    cache = tmp_path / "cache"
    assert load_borges(cache, day=BORGES_DAY).release == BORGES_DAY
    with caplog.at_level(logging.WARNING, logger="hartography"):
        assert load_borges(cache, day=date(2025, 10, 1)).release == date(2025, 9, 29)
        assert not caplog.records
        assert load_borges(cache, day=date(2026, 12, 17)).release == date(2025, 9, 29)
    assert "444 days earlier" in caplog.text
    with pytest.raises(RoutingDataError, match="no run on or before 2025-09-28"):
        load_borges(cache, day=date(2025, 9, 28))


@pytest.mark.behaviour
def test_load_uses_the_cached_run_when_the_archive_is_down(
    archive: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    cache = tmp_path / "cache"
    load_borges(cache)
    _age_index(cache)
    monkeypatch.setattr("hartography.borges.HUB_URL", NOWHERE)
    with caplog.at_level(logging.WARNING, logger="hartography"):
        run = load_borges(cache)
    assert (run.release, run.update_check) == (BORGES_DAY, UpdateCheck.FAILED)
    assert "could not get the newest Borges run" in caplog.text
    with pytest.raises(DownloadError):
        load_borges(tmp_path / "empty")


@pytest.mark.behaviour
def test_load_offline_uses_only_the_cache(archive: Path, tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    with pytest.raises(RoutingDataError, match="offline and no usable Borges run is cached"):
        load_borges(cache, offline=True)
    load_borges(cache, day=date(2025, 10, 1))
    run = load_borges(cache, offline=True)
    assert (run.release, run.update_check) == (date(2025, 9, 29), UpdateCheck.SKIPPED)


@pytest.mark.behaviour
def test_load_checks_the_cache_against_the_listed_digest(
    archive: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    cache = tmp_path / "cache"
    load_borges(cache)
    path = _cached(cache, "2026-12")
    path.write_bytes(RUNS["2025-09"][0])
    with pytest.raises(RoutingDataError, match="no usable Borges run"):
        load_borges(cache, offline=True)
    assert "leaving out" in caplog.text
    with caplog.at_level(logging.WARNING, logger="hartography"):
        load_borges(cache)
    assert path.read_bytes() == RUNS["2026-12"][0]
    assert "downloading again" in caplog.text


@pytest.mark.behaviour
def test_a_damaged_run_does_not_hide_an_older_one(
    archive: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = tmp_path / "cache"
    load_borges(cache)
    load_borges(cache, day=date(2025, 10, 1))
    _cached(cache, "2026-12").write_bytes(b"damaged")
    assert load_borges(cache, offline=True).release == date(2025, 9, 29)
    monkeypatch.setattr("hartography.borges.HUB_URL", NOWHERE)
    run = load_borges(cache)
    assert (run.release, run.update_check) == (date(2025, 9, 29), UpdateCheck.FAILED)


@pytest.mark.behaviour
@pytest.mark.parametrize("mapping", [None, b"not Parquet"])
def test_a_bad_new_version_leaves_the_cached_run_usable(
    archive: Path, tmp_path: Path, mapping: bytes | None
) -> None:
    cache = tmp_path / "cache"
    run = load_borges(cache)
    listed = (cache / "index.json").read_bytes()
    republished = {**RUNS, "2026-12": (mapping or RUNS["2025-09"][0], borges_run("2026-12-20"))}
    write_borges_archive(archive, republished)
    if mapping is None:
        (archive / DATASET / "resolve" / BORGES_REVISION / "2026-12" / MAPPING_FILE).unlink()
    _age_index(cache)
    after = load_borges(cache)
    assert (after.organizations, after.update_check) == (run.organizations, UpdateCheck.FAILED)
    assert (cache / "index.json").read_bytes() == listed
    assert load_borges(cache, offline=True).organizations == run.organizations


@pytest.mark.behaviour
def test_load_rejects_a_download_that_does_not_match_its_digest(
    archive: Path, tmp_path: Path
) -> None:
    served = archive / DATASET / "resolve" / BORGES_REVISION / "2026-12" / MAPPING_FILE
    served.write_bytes(RUNS["2025-09"][0])
    with pytest.raises(DownloadError, match="does not match the digest"):
        load_borges(tmp_path / "cache")
    assert not list((tmp_path / "cache").rglob(MAPPING_FILE))


@pytest.mark.behaviour
@pytest.mark.parametrize("run", [b"{}", b"<html>", b'{"generated_at": 5}'])
def test_load_needs_the_date_of_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, run: bytes
) -> None:
    write_borges_archive(tmp_path / "hub", {"2026-12": (borges_mapping(), run)})
    with serve_directory(tmp_path / "hub") as url:
        monkeypatch.setattr("hartography.borges.HUB_URL", url)
        with pytest.raises(RoutingDataError, match="has no date"):
            load_borges(tmp_path / "cache")


@pytest.mark.behaviour
def test_load_does_not_cache_what_is_not_the_archive(archive: Path, tmp_path: Path) -> None:
    (archive / "api" / DATASET).write_text("<html>maintenance</html>")
    with pytest.raises(DownloadError, match="does not describe the Borges archive"):
        load_borges(tmp_path / "cache")
    assert not (tmp_path / "cache" / "index.json").exists()


@pytest.mark.behaviour
def test_load_downloads_a_damaged_list_again(archive: Path, tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    run = load_borges(cache)
    (cache / "index.json").write_bytes(b"{")
    assert load_borges(cache) == run
    assert (cache / "index.json").read_bytes() == borges_index(RUNS)


@pytest.mark.behaviour
def test_load_reports_a_cache_it_cannot_read(archive: Path, tmp_path: Path) -> None:
    (tmp_path / "cache" / "index.json").mkdir(parents=True)
    with pytest.raises(RoutingDataError, match="could not read"):
        load_borges(tmp_path / "cache")

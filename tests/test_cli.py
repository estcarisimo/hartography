import json
import re
import subprocess
import sys
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fakes import FakeBrowser, FakeContext, fake_playwright
from routing_data import make_routing
from typer.testing import CliRunner

from hartography import __version__
from hartography.browser import BrowserInfo, BrowserUnavailableError
from hartography.capture import CaptureError, CaptureResult
from hartography.cli import app
from hartography.routing import RoutingData, RoutingError

runner = CliRunner()


@pytest.fixture(autouse=True)
def routing_calls(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[dict[str, object]]:
    calls: list[dict[str, object]] = []

    def load_routing(cache_dir: Path, *, offline: bool = False) -> RoutingData:
        calls.append({"cache_dir": cache_dir, "offline": offline})
        return make_routing(tmp_path / "routing")

    monkeypatch.setattr("hartography.cli.load_routing", load_routing)
    monkeypatch.delenv("HARTOGRAPHY_CACHE_DIR", raising=False)
    monkeypatch.setattr("hartography.cli.default_cache_dir", lambda: tmp_path / "default")
    return calls


@pytest.mark.behaviour
def test_version_flag_prints_the_package_version() -> None:
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert result.stdout == f"hartography {__version__}\n"


@pytest.mark.behaviour
def test_no_arguments_shows_help() -> None:
    result = runner.invoke(app, [])
    assert result.exit_code == 2
    assert "doctor" in result.stdout


@pytest.mark.behaviour
def test_doctor_launches_chromium() -> None:
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    assert lines[0] == f"hartography {__version__}"
    assert re.fullmatch(r"chromium \d+\.\d+\.\d+\.\d+", lines[1])
    assert Path(lines[2]).is_file()


@pytest.mark.behaviour
def test_doctor_exits_1_when_chromium_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing() -> None:
        raise BrowserUnavailableError("Chromium for Playwright is not installed.")

    monkeypatch.setattr("hartography.cli.inspect_chromium", missing)
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 1
    assert "not installed" in result.stderr


@pytest.mark.behaviour
def test_module_entry_point_prints_the_version() -> None:
    completed = subprocess.run(
        [sys.executable, "-m", "hartography", "--version"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert completed.stdout == f"hartography {__version__}\n"


def _fake_chromium() -> BrowserInfo:
    return BrowserInfo(name="chromium", version="1.2.3.4", executable="/opt/chrome")


@pytest.mark.behaviour
def test_verbose_flag_logs_debug_messages(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("hartography.cli.inspect_chromium", _fake_chromium)
    result = runner.invoke(app, ["-v", "doctor"])
    assert result.exit_code == 0, result.output
    assert "DEBUG hartography.cli: launching headless Chromium" in result.stderr


@pytest.mark.behaviour
def test_without_verbose_no_debug_messages(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("hartography.cli.inspect_chromium", _fake_chromium)
    assert runner.invoke(app, ["-v", "doctor"]).exit_code == 0
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 0, result.output
    assert "DEBUG" not in result.stderr
    assert result.stdout.splitlines()[1:] == ["chromium 1.2.3.4", "/opt/chrome"]


def _fake_capture(
    har: Mapping[str, object], seen: dict[str, object] | None = None
) -> Callable[..., CaptureResult]:
    def run(url: str, har_path: Path, **options: object) -> CaptureResult:
        if seen is not None:
            seen.update(options)
        har_path.write_text(json.dumps(har))
        return CaptureResult(
            url=url,
            final_url=url,
            browser_version="1.2.3.4",
            started_at=datetime(2026, 12, 16, tzinfo=UTC),
            har_path=har_path,
        )

    return run


FAKE_HAR: dict[str, object] = {
    "log": {
        "entries": [
            {
                "request": {"url": "https://www.example.test/"},
                "response": {"status": 200, "_transferSize": 1200},
                "serverIPAddress": "192.0.2.10",
            },
            {
                "request": {"url": "https://cdn.example.test/a.js"},
                "response": {"status": 200, "_transferSize": 3400},
                "serverIPAddress": "198.51.100.7",
            },
        ]
    }
}


@pytest.mark.behaviour
def test_capture_writes_har_and_summary(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("hartography.cli.capture", _fake_capture(FAKE_HAR))
    out = tmp_path / "out"
    result = runner.invoke(app, ["capture", "www.example.test", "-o", str(out)])
    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    assert lines[0] == "https://www.example.test/ -> https://www.example.test/"
    assert lines[1] == "chromium 1.2.3.4, 2 hosts, 2 requests, 0 failed, 4600 bytes"
    assert lines[3].startswith("HOST")
    assert lines[4].startswith("cdn.example.test")
    assert lines[-2] == f"HAR:     {out / 'www.example.test.har'}"
    assert lines[-1] == f"Summary: {out / 'www.example.test.summary.json'}"
    summary = json.loads((out / "www.example.test.summary.json").read_text())
    assert [host["host"] for host in summary["hosts"]] == ["cdn.example.test", "www.example.test"]
    assert summary["har"] == "www.example.test.har"


@pytest.mark.behaviour
def test_capture_names_files_with_the_port(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("hartography.cli.capture", _fake_capture(FAKE_HAR))
    result = runner.invoke(app, ["capture", "http://localhost:8080/x", "-o", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert (tmp_path / "localhost_8080.har").is_file()


@pytest.mark.behaviour
def test_capture_refuses_to_overwrite_without_force(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr("hartography.cli.capture", _fake_capture(FAKE_HAR))
    (tmp_path / "www.example.test.har").write_text("{}")
    result = runner.invoke(app, ["capture", "www.example.test", "-o", str(tmp_path)])
    assert result.exit_code == 1
    assert "already exists; pass --force" in result.stderr
    forced = runner.invoke(app, ["capture", "www.example.test", "-o", str(tmp_path), "--force"])
    assert forced.exit_code == 0, forced.output


@pytest.mark.behaviour
def test_capture_rejects_other_schemes(tmp_path: Path) -> None:
    result = runner.invoke(app, ["capture", "ftp://example.test/", "-o", str(tmp_path)])
    assert result.exit_code == 2
    assert "only http and https" in result.stderr


@pytest.mark.behaviour
def test_capture_exits_1_when_the_page_does_not_load(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def fail(url: str, har_path: Path, **options: object) -> CaptureResult:
        raise CaptureError(f"could not load {url}: net::ERR_NAME_NOT_RESOLVED")

    monkeypatch.setattr("hartography.cli.capture", fail)
    result = runner.invoke(app, ["capture", "nonexistent.example.test", "-o", str(tmp_path)])
    assert result.exit_code == 1
    assert "ERR_NAME_NOT_RESOLVED" in result.stderr
    assert not (tmp_path / "nonexistent.example.test.summary.json").exists()


@pytest.mark.behaviour
def test_capture_end_to_end(http_site: str, tmp_path: Path) -> None:
    result = runner.invoke(app, ["capture", http_site, "-o", str(tmp_path), "--settle", "0.5"])
    assert result.exit_code == 0, result.output
    summary = json.loads(next(tmp_path.glob("localhost_*.summary.json")).read_text())
    assert summary["hosts"][0]["host"] == "localhost"
    assert summary["hosts"][0]["server_ips"] == ["127.0.0.1"]


@pytest.mark.behaviour
def test_capture_passes_its_options_through(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: dict[str, object] = {}
    monkeypatch.setattr("hartography.cli.capture", _fake_capture(FAKE_HAR, seen))
    defaults = runner.invoke(app, ["capture", "a.example.test", "-o", str(tmp_path)])
    assert defaults.exit_code == 0, defaults.output
    assert seen == {"timeout": 30.0, "settle": 2.0, "ignore_https_errors": False}
    seen.clear()
    result = runner.invoke(
        app,
        [
            "capture",
            "b.example.test",
            "-o",
            str(tmp_path),
            "--timeout",
            "60",
            "--settle",
            "5",
            "--ignore-https-errors",
        ],
    )
    assert result.exit_code == 0, result.output
    assert seen == {"timeout": 60.0, "settle": 5.0, "ignore_https_errors": True}


@pytest.mark.behaviour
@pytest.mark.parametrize("url", ["example.test:abc", "example.test:99999"])
def test_capture_rejects_a_bad_port(url: str, tmp_path: Path) -> None:
    result = runner.invoke(app, ["capture", url, "-o", str(tmp_path)])
    assert result.exit_code == 2
    assert "invalid port" in result.stderr


@pytest.mark.behaviour
def test_a_failed_forced_capture_keeps_the_earlier_files(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    browser = FakeBrowser(FakeContext(goto_error="net::ERR_CONNECTION_REFUSED"))
    monkeypatch.setattr("hartography.capture.sync_playwright", fake_playwright)
    monkeypatch.setattr("hartography.capture.launch_chromium", lambda _: browser)
    (tmp_path / "example.com.har").write_text("old har")
    (tmp_path / "example.com.summary.json").write_text("old summary")
    result = runner.invoke(app, ["capture", "example.com", "-o", str(tmp_path), "--force"])
    assert result.exit_code == 1
    assert "ERR_CONNECTION_REFUSED" in result.stderr
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        "example.com.har",
        "example.com.summary.json",
    ]
    assert (tmp_path / "example.com.har").read_text() == "old har"
    assert (tmp_path / "example.com.summary.json").read_text() == "old summary"


@pytest.mark.behaviour
@pytest.mark.parametrize(
    ("requests", "expected"),
    [(1, "1 host, 1 request, 0 failed, 1 byte"), (0, "0 hosts, 0 requests, 0 failed, 0 bytes")],
)
def test_capture_totals_use_the_singular_for_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, requests: int, expected: str
) -> None:
    entries = [
        {
            "request": {"url": "https://a.example.test/"},
            "response": {"status": 200, "_transferSize": 1},
        }
    ][:requests]
    har = {"log": {"entries": entries}}
    monkeypatch.setattr("hartography.cli.capture", _fake_capture(har))
    result = runner.invoke(app, ["capture", "a.example.test", "-o", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines()[1] == f"chromium 1.2.3.4, {expected}"


@pytest.mark.behaviour
def test_capture_reports_a_missing_browser(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def missing(_: object) -> None:
        raise BrowserUnavailableError("Chromium is not installed")

    monkeypatch.setattr("hartography.capture.sync_playwright", fake_playwright)
    monkeypatch.setattr("hartography.capture.launch_chromium", missing)
    result = runner.invoke(app, ["capture", "example.com", "-o", str(tmp_path)])
    assert result.exit_code == 1
    assert "Chromium is not installed" in result.stderr
    assert list(tmp_path.iterdir()) == []


@pytest.mark.behaviour
@pytest.mark.parametrize("command", [[], ["capture"], ["doctor"]])
def test_help_leaves_out_the_docstring_sections(command: list[str]) -> None:
    result = runner.invoke(app, [*command, "--help"])
    assert result.exit_code == 0
    assert "Parameters" not in result.stdout
    assert "Raises" not in result.stdout


@pytest.mark.behaviour
def test_capture_reports_origins_and_organizations(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, routing_calls: list[dict[str, object]]
) -> None:
    monkeypatch.setattr("hartography.cli.capture", _fake_capture(FAKE_HAR))
    out = tmp_path / "out"
    result = runner.invoke(app, ["capture", "www.example.test", "-o", str(out)])
    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    assert lines[3].split() == [
        "HOST",
        "IPS",
        "ASN",
        "REQUESTS",
        "FAILED",
        "BYTES",
        "TLS",
        "ISSUER",
    ]
    assert lines[4].split()[:3] == ["cdn.example.test", "198.51.100.7", "AS64510"]
    assert lines[7].split() == ["ORGANIZATION", "CC", "ASN", "HOSTS", "REQUESTS", "BYTES", "SHARE"]
    assert lines[8].split() == ["Example", "CDN", "US", "AS64510", "1", "1", "3400", "73.9%"]
    assert lines[9].split() == ["Example", "Hosting", "AR", "AS64500", "1", "1", "1200", "26.1%"]
    assert routing_calls == [{"cache_dir": tmp_path / "default", "offline": False}]
    summary = json.loads((out / "www.example.test.summary.json").read_text())
    assert summary["routing"]["snapshots"][-1]["dataset"] == "as2org"
    assert [org["org_id"] for org in summary["organizations"]] == ["ORG-CDN", "ORG-EX"]
    assert summary["addresses"][0]["asn"] == 64510


@pytest.mark.behaviour
def test_capture_without_asn_skips_the_lookup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, routing_calls: list[dict[str, object]]
) -> None:
    monkeypatch.setattr("hartography.cli.capture", _fake_capture(FAKE_HAR))
    out = tmp_path / "out"
    result = runner.invoke(app, ["capture", "www.example.test", "-o", str(out), "--no-asn"])
    assert result.exit_code == 0, result.output
    assert routing_calls == []
    assert "ASN" not in result.stdout
    assert "ORGANIZATION" not in result.stdout
    summary = json.loads((out / "www.example.test.summary.json").read_text())
    assert summary["routing"] is None
    assert summary["organizations"] == []


@pytest.mark.behaviour
def test_capture_keeps_going_when_routing_data_is_unavailable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def unavailable(cache_dir: Path, *, offline: bool = False) -> RoutingData:
        raise RoutingError("no AS Organizations snapshot is cached in /c/as2org")

    monkeypatch.setattr("hartography.cli.capture", _fake_capture(FAKE_HAR))
    monkeypatch.setattr("hartography.cli.load_routing", unavailable)
    out = tmp_path / "out"
    result = runner.invoke(app, ["capture", "www.example.test", "-o", str(out)])
    assert result.exit_code == 0, result.output
    assert result.stderr == (
        "ASN lookup skipped: no AS Organizations snapshot is cached in /c/as2org\n"
    )
    assert "ORGANIZATION" not in result.stdout
    assert result.stdout.splitlines()[3].split()[2] == "REQUESTS"
    summary = json.loads((out / "www.example.test.summary.json").read_text())
    assert summary["routing"] == {"error": "no AS Organizations snapshot is cached in /c/as2org"}


@pytest.mark.behaviour
def test_capture_passes_the_cache_options(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, routing_calls: list[dict[str, object]]
) -> None:
    monkeypatch.setattr("hartography.cli.capture", _fake_capture(FAKE_HAR))
    out = tmp_path / "out"
    args = ["capture", "www.example.test", "-o", str(out), "--force"]
    assert (
        runner.invoke(app, [*args, "--cache-dir", str(tmp_path / "c"), "--offline"]).exit_code == 0
    )
    monkeypatch.setenv("HARTOGRAPHY_CACHE_DIR", str(tmp_path / "env"))
    assert runner.invoke(app, args).exit_code == 0
    assert routing_calls == [
        {"cache_dir": tmp_path / "c", "offline": True},
        {"cache_dir": tmp_path / "env", "offline": False},
    ]

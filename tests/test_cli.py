import json
import re
import socket
import subprocess
import sys
from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from fakes import FakeBrowser, FakeContext, fake_playwright
from nameservers import Nameserver, serve_dns
from sites import LocalServer, Page, serve, serve_pages
from typer.testing import CliRunner

from hartography import __version__
from hartography.as2org import OrgSource, RoutingDataError
from hartography.browser import BrowserInfo, BrowserUnavailableError
from hartography.capture import CaptureError, CaptureResult
from hartography.cli import app
from hartography.dns import Resolver, ResolverConfigurationError
from hartography.tls import TrustStoreError

runner = CliRunner()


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
    har: Mapping[str, object],
    seen: dict[str, object] | None = None,
    page_status: int | None = 200,
) -> Callable[..., CaptureResult]:
    def run(url: str, har_path: Path, **options: object) -> CaptureResult:
        if seen is not None:
            seen.update(options)
        har_path.write_text(json.dumps(har))
        return CaptureResult(
            url=url,
            final_url=url,
            page_status=page_status,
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
    assert lines[1] == "page status: HTTP 200"
    assert lines[2] == "chromium 1.2.3.4, 2 hosts, 2 requests, 0 failed, 4600 bytes"
    assert lines[4].startswith("HOST")
    assert lines[5].startswith("cdn.example.test")
    assert lines[-2] == f"HAR:     {out / 'www.example.test.har'}"
    assert lines[-1] == f"Summary: {out / 'www.example.test.summary.json'}"
    summary = json.loads((out / "www.example.test.summary.json").read_text())
    assert [host["host"] for host in summary["hosts"]] == ["cdn.example.test", "www.example.test"]
    assert summary["har"] == "www.example.test.har"


@pytest.mark.behaviour
@pytest.mark.parametrize("page_status", [400, 403, 503])
def test_capture_warns_that_the_tables_describe_an_error_page(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, page_status: int
) -> None:
    monkeypatch.setattr("hartography.cli.capture", _fake_capture(FAKE_HAR, page_status=page_status))
    result = runner.invoke(app, ["capture", "www.example.test", "-o", str(tmp_path)])
    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    assert lines[1:3] == [
        f"page status: HTTP {page_status}",
        "WARNING: the server returned an error page. The tables below describe that page, not the "
        "site's normal page.",
    ]
    assert any(line.startswith("HOST") for line in lines[3:])
    summary = json.loads((tmp_path / "www.example.test.summary.json").read_text())
    assert summary["page_status"] == page_status
    assert (tmp_path / "www.example.test.har").is_file()


@pytest.mark.behaviour
@pytest.mark.parametrize(
    ("page_status", "line"),
    [(None, "page status: not reported by Chromium"), (399, "page status: HTTP 399")],
)
def test_capture_shows_a_status_below_400_or_missing_without_a_warning(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, page_status: int | None, line: str
) -> None:
    monkeypatch.setattr("hartography.cli.capture", _fake_capture(FAKE_HAR, page_status=page_status))
    result = runner.invoke(app, ["capture", "www.example.test", "-o", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines()[1] == line
    assert "WARNING" not in result.output
    summary = json.loads((tmp_path / "www.example.test.summary.json").read_text())
    assert summary["page_status"] == page_status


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
    assert summary["page_status"] == 200


@pytest.mark.behaviour
def test_capture_of_an_error_page_end_to_end(tmp_path: Path) -> None:
    pages = {"/": Page(403, '<link rel="stylesheet" href="ok.css">blocked'), "/ok.css": Page(200)}
    with serve_pages(pages) as url:
        result = runner.invoke(app, ["capture", url, "-o", str(tmp_path), "--settle", "0.5"])
    assert result.exit_code == 0, result.output
    assert "page status: HTTP 403\nWARNING: " in result.stdout
    assert ", 0 failed, " in result.stdout
    summary = json.loads(next(tmp_path.glob("*.summary.json")).read_text())
    assert summary["page_status"] == 403
    assert summary["hosts"][0]["requests"] >= 2
    assert summary["hosts"][0]["failed_requests"] == 0
    (har_path,) = tmp_path.glob("*.har")
    statuses = {
        entry["request"]["url"]: entry["response"]["status"]
        for entry in json.loads(har_path.read_text())["log"]["entries"]
    }
    assert (statuses[url], statuses[f"{url}ok.css"]) == (403, 200)


@pytest.mark.behaviour
def test_capture_passes_its_options_through(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: dict[str, object] = {}
    monkeypatch.setattr("hartography.cli.capture", _fake_capture(FAKE_HAR, seen))
    defaults = runner.invoke(app, ["capture", "a.example.test", "-o", str(tmp_path)])
    assert defaults.exit_code == 0, defaults.output
    assert seen == {
        "timeout": 30.0,
        "settle": 2.0,
        "ignore_https_errors": False,
        "depth": 0,
        "max_pages": 10,
        "pause": 5.0,
    }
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
            "--depth",
            "3",
            "--max-pages",
            "40",
            "--pause",
            "2.5",
        ],
    )
    assert result.exit_code == 0, result.output
    assert seen == {
        "timeout": 60.0,
        "settle": 5.0,
        "ignore_https_errors": True,
        "depth": 3,
        "max_pages": 40,
        "pause": 2.5,
    }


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
    assert result.stdout.splitlines()[2] == f"chromium 1.2.3.4, {expected}"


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
def test_capture_reports_organizations(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("hartography.cli.capture", _fake_capture(FAKE_HAR))
    result = runner.invoke(app, ["capture", "www.example.test", "-o", str(tmp_path)])
    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    assert lines[4].split()[:4] == ["HOST", "IPS", "AS", "ORGANIZATION"]
    assert lines[8].split()[0] == "ORGANIZATION"
    assert lines[9].split() == [
        "Organización",
        "de",
        "Ejemplo",
        "?",
        "AS64498",
        "EXAMPLE-ORG",
        "+1",
        "1",
        "50.0",
        "3400",
        "73.9",
    ]
    assert lines[-6].startswith("Routing: CAIDA prefix-to-AS ipv4 ")
    summary = json.loads((tmp_path / "www.example.test.summary.json").read_text())
    assert [row["transfer_bytes"] for row in summary["organizations"]] == [3400, 1200]
    assert summary["routing"]["as_to_organization"]["date"] == "2026-12-01"


@pytest.mark.behaviour
def test_capture_shares_traffic_by_the_chosen_source(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    har = {
        "log": {
            "entries": [
                {
                    "request": {"url": f"https://{host}.example.test/"},
                    "response": {"status": 200, "_transferSize": size},
                    "serverIPAddress": address,
                }
                for host, address, size in (("www", "192.0.2.1", 600), ("api", "192.0.2.200", 400))
            ]
        }
    }
    monkeypatch.setattr("hartography.cli.capture", _fake_capture(har))
    path = tmp_path / "www.example.test.summary.json"
    base = ["capture", "www.example.test", "-o", str(tmp_path), "--force"]
    found = {}
    for source in ("as2org", "borges"):
        result = runner.invoke(app, [*base, "--org-source", source])
        assert result.exit_code == 0, result.output
        summary = json.loads(path.read_text())
        assert summary["routing"]["as_to_organization"]["source"] == source
        assert summary["routing"]["as_registration"]["source"] == "as2org"
        found[source] = (
            [
                ([item["name"] for item in row["organizations"]], row["transfer_bytes"])
                for row in summary["organizations"]
            ],
            summary["control"],
        )
    assert found["as2org"][0] == [(["Example CDN, Inc."], 600), (["Example Hosting S.A."], 400)]
    assert found["borges"][0] == [(["Example CDN, Inc."], 1000)]
    assert found["as2org"][1] == found["borges"][1]
    assert "Borges merges into Example CDN, Inc.: Example Hosting S.A." in result.stdout
    assert "organizations from Borges 2026-12-18" in result.stdout


@pytest.mark.behaviour
def test_capture_without_routing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def fail(*_: object, **__: object) -> None:
        raise AssertionError("routing data was loaded")

    monkeypatch.setattr("hartography.cli.load_routing", fail)
    monkeypatch.setattr("hartography.cli.capture", _fake_capture(FAKE_HAR))
    result = runner.invoke(
        app, ["capture", "www.example.test", "-o", str(tmp_path), "--no-routing"]
    )
    assert result.exit_code == 0, result.output
    assert "ORGANIZATION" not in result.stdout
    summary = json.loads((tmp_path / "www.example.test.summary.json").read_text())
    assert (summary["routing"], summary["organizations"]) == (None, None)
    for key in ("rules", "site_country", "providers", "control"):
        assert summary[key] is None
    assert (summary["hosts"][0]["providers"], summary["hosts"][0]["control"]) == (None, None)


@pytest.mark.behaviour
@pytest.mark.parametrize(
    ("options", "site", "line", "control"),
    [
        (
            [],
            {"country": None, "source": "not_a_cctld", "tld": "test"},
            "Country: unknown, because the host name does not end in a country-code domain",
            ["registration_country_unknown", "site_country_unknown"],
        ),
        (
            ["--site-country", "us"],
            {"country": "US", "source": "option", "tld": "test"},
            "Country: US, from --site-country",
            ["registration_country_unknown", None],
        ),
    ],
)
def test_capture_reports_providers_and_control(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    options: list[str],
    site: dict[str, str | None],
    line: str,
    control: list[str | None],
) -> None:
    monkeypatch.setattr("hartography.cli.capture", _fake_capture(FAKE_HAR))
    result = runner.invoke(app, ["capture", "www.example.test", "-o", str(tmp_path), *options])
    assert result.exit_code == 0, result.output
    assert re.search(r"^PROVIDER .*\nunknown \(no rule\)", result.stdout, re.MULTILINE)
    assert re.search(r"^CONTROL ", result.stdout, re.MULTILINE)
    assert line in result.stdout
    summary = json.loads((tmp_path / "www.example.test.summary.json").read_text())
    assert summary["schema"] == 4
    assert summary["walk"] is None
    assert summary["rules"]["file"] == "networks.toml"
    assert summary["site_country"] == site
    assert [(row["basis"], row["request_share"]) for row in summary["providers"]] == [
        ("no_rule", 1.0)
    ]
    assert [row["unknown_reason"] for row in summary["control"]] == control
    assert summary["hosts"][0]["providers"][0]["basis"] == "no_rule"
    assert summary["hosts"][0]["control"][0]["ases"][0]["asn"] == 64498


@pytest.mark.behaviour
def test_capture_rejects_a_country_that_is_not_an_iso_code(tmp_path: Path) -> None:
    result = runner.invoke(
        app, ["capture", "www.example.test", "-o", str(tmp_path), "--site-country", "UK"]
    )
    assert result.exit_code == 2
    assert "did you mean GB" in re.sub(r"\x1b\[[0-9;]*m", "", result.stderr)


@pytest.mark.behaviour
def test_capture_stops_before_the_page_when_routing_data_is_missing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def unavailable(*_: object, **__: object) -> None:
        raise RoutingDataError("could not download https://caida.test/")

    def never(*_: object, **__: object) -> None:
        raise AssertionError("the page was loaded")

    monkeypatch.setattr("hartography.cli.load_routing", unavailable)
    monkeypatch.setattr("hartography.cli.capture", never)
    (tmp_path / "www.example.test.har").write_text("old har")
    result = runner.invoke(app, ["capture", "www.example.test", "-o", str(tmp_path), "--force"])
    assert result.exit_code == 1
    assert "could not download https://caida.test/" in result.stderr
    assert "--no-routing" in result.stderr
    assert (tmp_path / "www.example.test.har").read_text() == "old har"


@pytest.mark.behaviour
def test_capture_passes_the_routing_options_through(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[tuple[object, dict[str, object]]] = []

    def stop(cache_dir: Path, **options: object) -> None:
        calls.append((cache_dir, options))
        raise RoutingDataError("stop")

    monkeypatch.setattr("hartography.cli.load_routing", stop)
    monkeypatch.setenv("HARTOGRAPHY_CACHE_DIR", str(tmp_path / "from-env"))
    base = ["capture", "www.example.test", "-o", str(tmp_path)]
    runner.invoke(app, base)
    runner.invoke(
        app,
        [
            *base,
            "--cache-dir",
            str(tmp_path / "given"),
            "--routing-date",
            "2026-11-30",
            "--routing-offline",
            "--org-source",
            "borges",
        ],
    )
    monkeypatch.delenv("HARTOGRAPHY_CACHE_DIR")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
    runner.invoke(app, base)
    assert calls == [
        (tmp_path / "from-env", {"day": None, "offline": False, "org_source": OrgSource.AS2ORG}),
        (
            tmp_path / "given",
            {"day": date(2026, 11, 30), "offline": True, "org_source": OrgSource.BORGES},
        ),
        (
            tmp_path / "xdg" / "hartography",
            {"day": None, "offline": False, "org_source": OrgSource.AS2ORG},
        ),
    ]


@pytest.mark.behaviour
@pytest.mark.parametrize(
    "extra",
    [
        ["--routing-date", "2026-11-30"],
        ["--routing-offline"],
        ["--site-country", "AR"],
        ["--org-source", "as2org"],
    ],
)
def test_capture_rejects_routing_options_with_no_routing(tmp_path: Path, extra: list[str]) -> None:
    result = runner.invoke(
        app, ["capture", "www.example.test", "-o", str(tmp_path), "--no-routing", *extra]
    )
    assert result.exit_code == 2
    assert "--no-routing excludes" in re.sub(r"\x1b\[[0-9;]*m", "", result.stderr)


@pytest.mark.behaviour
def test_capture_reports_dns_apart_from_the_server_addresses(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr("hartography.cli.capture", _fake_capture(FAKE_HAR))
    base = ["capture", "www.example.test", "-o", str(tmp_path), "--force"]
    path = tmp_path / "www.example.test.summary.json"
    result = runner.invoke(app, base)
    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    header = next(index for index, line in enumerate(lines) if "DNS ZONE" in line)
    assert [line.split() for line in lines[header + 1 : header + 3]] == [
        [
            "cdn.example.test",
            "example.test",
            "ns1.example.test",
            "+1",
            "edge.cdn.test",
            "203.0.113.81",
            "-",
        ],
        ["www.example.test", "example.test", "ns1.example.test", "+1", "-", "203.0.113.80", "-"],
    ]
    assert lines[-4] == "DNS:     local 127.0.0.1"
    with_dns = json.loads(path.read_text())
    assert with_dns["dns"]["resolvers"][0]["name"] == "local"
    www = next(host for host in with_dns["hosts"] if host["host"] == "www.example.test")
    assert www["server_ips"] == ["192.0.2.10"]
    assert www["dns"]["results"][0]["a"]["addresses"] == ["203.0.113.80"]

    result = runner.invoke(app, [*base, "--no-dns"])
    assert result.exit_code == 0, result.output
    assert "DNS" not in result.stdout
    without_dns = json.loads(path.read_text())
    assert without_dns["dns"] is None
    assert [host["dns"] for host in without_dns["hosts"]] == [None, None]
    assert without_dns["organizations"] == with_dns["organizations"]
    for host in [*with_dns["hosts"], *without_dns["hosts"]]:
        del host["dns"], host["lookup_addresses"]
    assert without_dns["hosts"] == with_dns["hosts"]


@pytest.mark.behaviour
def test_no_dns_sends_no_query(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, example_nameserver: Nameserver
) -> None:
    monkeypatch.setattr("hartography.cli.capture", _fake_capture(FAKE_HAR))
    example_nameserver.queries.clear()
    base = ["capture", "www.example.test", "-o", str(tmp_path), "--force"]
    assert runner.invoke(app, [*base, "--no-dns"]).exit_code == 0
    assert example_nameserver.queries == []
    assert runner.invoke(app, base).exit_code == 0
    assert example_nameserver.queries != []


@pytest.mark.behaviour
def test_capture_succeeds_when_dns_lookups_time_out(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    silent = Nameserver(silent=frozenset({"www.example.test", "cdn.example.test"}))
    monkeypatch.setattr("hartography.cli.capture", _fake_capture(FAKE_HAR))
    with serve_dns(silent):
        monkeypatch.setattr(
            "hartography.cli.default_resolvers", lambda: (silent.resolver("silent"),)
        )
        result = runner.invoke(
            app, ["capture", "www.example.test", "-o", str(tmp_path), "--dns-timeout", "0.2"]
        )
    assert result.exit_code == 0, result.output
    assert "DNS:     silent 127.0.0.1 (6 of 6 lookups failed)" in result.stdout
    summary = json.loads((tmp_path / "www.example.test.summary.json").read_text())
    assert summary["dns"]["timeout"] == 0.2
    assert summary["dns"]["resolvers"][0]["outcomes"] == {"timeout": 6}


@pytest.mark.behaviour
def test_capture_asks_the_given_resolvers(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen: list[tuple[Resolver, ...]] = []

    def stop(*_: object, resolvers: tuple[Resolver, ...], **__: object) -> None:
        seen.append(resolvers)
        raise RuntimeError("stop")

    monkeypatch.setattr("hartography.cli.capture", _fake_capture(FAKE_HAR))
    monkeypatch.setattr("hartography.cli.lookup_hosts", stop)
    options = ["--dns-resolver", "quad9", "--dns-resolver", "192.0.2.53"]
    runner.invoke(app, ["capture", "www.example.test", "-o", str(tmp_path), *options])
    assert seen == [(Resolver("quad9", "9.9.9.9"), Resolver("192.0.2.53", "192.0.2.53"))]


@pytest.mark.behaviour
@pytest.mark.parametrize(
    ("options", "message"),
    [
        (["--no-dns", "--dns-resolver", "quad9"], "--no-dns excludes"),
        (["--no-dns", "--dns-timeout", "1"], "--no-dns excludes"),
        (["--dns-resolver", "dns.example"], "is not an IP address"),
        (["--dns-resolver", "quad9", "--dns-resolver", "quad9"], "can be given once"),
    ],
)
def test_capture_rejects_bad_dns_options(tmp_path: Path, options: list[str], message: str) -> None:
    result = runner.invoke(app, ["capture", "www.example.test", "-o", str(tmp_path), *options])
    assert result.exit_code == 2
    assert message in re.sub(r"\x1b\[[0-9;]*m", "", result.stderr)


@pytest.mark.behaviour
def test_capture_stops_before_the_page_without_a_system_resolver(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def unconfigured() -> None:
        raise ResolverConfigurationError("no nameserver found in /etc/resolv.conf")

    def never(*_: object, **__: object) -> None:
        raise AssertionError("the page was loaded")

    monkeypatch.setattr("hartography.cli.default_resolvers", unconfigured)
    monkeypatch.setattr("hartography.cli.capture", never)
    result = runner.invoke(app, ["capture", "www.example.test", "-o", str(tmp_path)])
    assert result.exit_code == 1
    assert "no nameserver found" in result.stderr
    assert "--no-dns" in result.stderr


@pytest.mark.behaviour
def test_capture_probes_the_https_servers_apart_from_chromium(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, example_ca: tuple[LocalServer, Path]
) -> None:
    server, ca_file = example_ca
    monkeypatch.setattr("hartography.cli.capture", _fake_capture(FAKE_HAR))
    base = ["capture", "www.example.test", "-o", str(tmp_path), "--force"]
    path = tmp_path / "www.example.test.summary.json"
    before = server.connections
    result = runner.invoke(app, [*base, "--tls-timeout", "4"])
    assert result.exit_code == 0, result.output
    assert server.connections == before + 4
    lines = result.stdout.splitlines()
    assert lines[4].endswith("PROBE")
    assert re.search(r"  valid, \d+d left$", lines[5])
    assert lines[-3] == f"Probes:  own TLS handshakes with 2 servers; trust store: {ca_file}"
    probed = json.loads(path.read_text())
    assert probed["tls_probes"]["timeout"] == 4
    assert probed["tls_probes"]["reference_time"] == probed["captured_at"]
    assert probed["tls_probes"]["outcomes"] == {"completed": 2}
    www = next(host for host in probed["hosts"] if host["host"] == "www.example.test")
    assert www["tls"] is None
    assert [(probe["ip"], probe["port"]) for probe in www["tls_probes"]] == [("192.0.2.10", 443)]
    assert www["tls_probes"][0]["validation"]["valid"] is True

    before = server.connections
    result = runner.invoke(app, [*base, "--no-tls-probe"])
    assert result.exit_code == 0, result.output
    assert server.connections == before
    assert "PROBE" not in result.stdout
    assert "Probes:" not in result.stdout
    unprobed = json.loads(path.read_text())
    assert unprobed["tls_probes"] is None
    assert [host["tls_probes"] for host in unprobed["hosts"]] == [None, None]


@pytest.mark.behaviour
def test_capture_probes_a_host_whose_certificate_chromium_rejected(tmp_path: Path) -> None:
    for name in ("page", "assets"):
        (tmp_path / name).mkdir()
    with (
        serve(tmp_path / "assets", tls=True) as assets,
        serve(tmp_path / "page", tls=False) as page,
    ):
        (tmp_path / "page" / "index.html").write_text(f'<script src="{assets}app.js"></script>')
        result = runner.invoke(app, ["capture", page, "-o", str(tmp_path), "--settle", "0.5"])
    assert result.exit_code == 0, result.output
    summary = json.loads(next(tmp_path.glob("localhost_*.summary.json")).read_text())
    [host] = summary["hosts"]
    assert host["tls"] is None
    [probe] = host["tls_probes"]
    assert assets == f"https://localhost:{probe['port']}/"
    assert probe["outcome"] == "completed"
    assert probe["validation"]["failure"] == "unknown_issuer"
    assert probe["certificate"]["issuer"] == "Hartography Test CA"


@pytest.mark.behaviour
def test_capture_succeeds_when_a_probe_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        refusing = {
            "request": {"url": f"https://localhost:{unused.getsockname()[1]}/"},
            "response": {"status": 200},
            "serverIPAddress": "127.0.0.1",
        }
        har = {"log": {"entries": [refusing]}}
        monkeypatch.setattr("hartography.cli.capture", _fake_capture(har))
        result = runner.invoke(app, ["capture", "www.example.test", "-o", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert "Probes:  own TLS handshakes with 1 server (1 failed)" in result.stdout
    summary = json.loads((tmp_path / "www.example.test.summary.json").read_text())
    assert summary["tls_probes"]["outcomes"] == {"connection_refused": 1}


@pytest.mark.behaviour
def test_capture_rejects_a_tls_timeout_without_probes(tmp_path: Path) -> None:
    options = ["--no-tls-probe", "--tls-timeout", "1"]
    result = runner.invoke(app, ["capture", "www.example.test", "-o", str(tmp_path), *options])
    assert result.exit_code == 2
    assert "--no-tls-probe excludes" in re.sub(r"\x1b\[[0-9;]*m", "", result.stderr)


@pytest.mark.behaviour
def test_capture_stops_before_the_page_without_ca_certificates(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def empty() -> None:
        raise TrustStoreError("no CA certificates")

    def never(*_: object, **__: object) -> None:
        raise AssertionError("the page was loaded")

    monkeypatch.setattr("hartography.cli.load_trust_store", empty)
    monkeypatch.setattr("hartography.cli.capture", never)
    result = runner.invoke(app, ["capture", "www.example.test", "-o", str(tmp_path)])
    assert result.exit_code == 1
    assert "no CA certificates" in result.stderr
    assert "--no-tls-probe" in result.stderr


@pytest.mark.behaviour
def test_capture_with_a_report_then_again_from_the_summary(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr("hartography.cli.capture", _fake_capture(FAKE_HAR))
    args = ["capture", "www.example.test", "-o", str(tmp_path), "--report"]
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    html = tmp_path / "www.example.test.report.html"
    pdf = tmp_path / "www.example.test.report.pdf"
    assert result.stdout.splitlines()[-2:] == [f"Report:  {html}", f"PDF:     {pdf}"]
    assert html.read_text().startswith("<!DOCTYPE html>")
    assert pdf.read_bytes().startswith(b"%PDF-")

    def no_capture(*_: object, **__: object) -> CaptureResult:
        raise AssertionError("the report must not load the page")

    monkeypatch.setattr("hartography.cli.capture", no_capture)
    summary = tmp_path / "www.example.test.summary.json"
    refused = runner.invoke(app, ["report", str(summary)])
    assert refused.exit_code == 1
    assert "pass --force" in refused.stderr
    first = html.read_text()
    again = runner.invoke(app, ["report", str(summary), "--force"])
    assert again.exit_code == 0, again.output
    assert html.read_text() == first
    elsewhere = runner.invoke(app, ["report", str(summary), "-o", str(tmp_path / "new" / "dir")])
    assert elsewhere.exit_code == 0, elsewhere.output
    assert (tmp_path / "new" / "dir" / html.name).read_text() == first


@pytest.mark.behaviour
def test_capture_without_report_writes_none(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr("hartography.cli.capture", _fake_capture(FAKE_HAR))
    (tmp_path / "www.example.test.report.pdf").write_text("earlier")
    result = runner.invoke(app, ["capture", "www.example.test", "-o", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert not (tmp_path / "www.example.test.report.html").exists()
    assert (tmp_path / "www.example.test.report.pdf").read_text() == "earlier"


@pytest.mark.behaviour
def test_capture_refuses_to_overwrite_a_report_before_loading_the_page(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr("hartography.cli.capture", _fake_capture(FAKE_HAR))
    (tmp_path / "www.example.test.report.pdf").write_text("earlier")
    result = runner.invoke(app, ["capture", "www.example.test", "-o", str(tmp_path), "--report"])
    assert result.exit_code == 1
    assert "www.example.test.report.pdf already exists; pass --force" in result.stderr
    assert not (tmp_path / "www.example.test.har").exists()


@pytest.mark.behaviour
def test_a_report_that_cannot_be_printed_keeps_the_capture(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def unavailable(_: str) -> bytes:
        raise BrowserUnavailableError("Chromium is gone")

    monkeypatch.setattr("hartography.cli.capture", _fake_capture(FAKE_HAR))
    monkeypatch.setattr("hartography.cli.print_pdf", unavailable)
    result = runner.invoke(app, ["capture", "www.example.test", "-o", str(tmp_path), "--report"])
    assert result.exit_code == 1
    assert "No report was written. Chromium is gone" in result.stderr
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        "www.example.test.har",
        "www.example.test.summary.json",
    ]


@pytest.mark.behaviour
def test_report_rejects_an_unsupported_schema_and_a_missing_file(tmp_path: Path) -> None:
    summary = tmp_path / "www.example.test.summary.json"
    missing = runner.invoke(app, ["report", str(summary)])
    assert missing.exit_code == 2
    summary.write_text('{"schema": 99}')
    result = runner.invoke(app, ["report", str(summary)])
    assert result.exit_code == 1
    assert "has schema 99" in result.stderr
    assert [path.name for path in tmp_path.iterdir()] == [summary.name]


@pytest.mark.behaviour
@pytest.mark.parametrize("blocked", ["report.html", "report.pdf"])
def test_a_report_that_cannot_be_written_leaves_no_half(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, blocked: str
) -> None:
    monkeypatch.setattr("hartography.cli.capture", _fake_capture(FAKE_HAR))
    monkeypatch.setattr("hartography.cli.print_pdf", lambda _: b"%PDF-")
    (tmp_path / f"www.example.test.{blocked}").mkdir()
    args = ["capture", "www.example.test", "-o", str(tmp_path), "--report", "--force"]
    result = runner.invoke(app, args)
    assert result.exit_code == 1
    assert "No report was written." in result.stderr
    assert blocked in result.stderr
    assert [path.name for path in tmp_path.glob("*report*")] == [f"www.example.test.{blocked}"]


@pytest.mark.behaviour
@pytest.mark.parametrize(
    "options", [["--max-pages", "5"], ["--pause", "2"], ["--depth", "0", "--pause", "2"]]
)
def test_capture_rejects_walk_options_without_depth(tmp_path: Path, options: list[str]) -> None:
    result = runner.invoke(app, ["capture", "www.example.test", "-o", str(tmp_path), *options])
    assert result.exit_code == 2
    assert "--max-pages and --pause need --depth" in re.sub(r"\x1b\[[0-9;]*m", "", result.stderr)


@pytest.mark.behaviour
@pytest.mark.parametrize(
    "options",
    [["--depth", "-1"], ["--depth", "1", "--max-pages", "0"], ["--depth", "1", "--pause", "0.5"]],
)
def test_capture_rejects_a_walk_that_is_not_bounded(tmp_path: Path, options: list[str]) -> None:
    result = runner.invoke(app, ["capture", "www.example.test", "-o", str(tmp_path), *options])
    assert result.exit_code == 2


@pytest.mark.behaviour
def test_capture_walks_the_site_end_to_end(tmp_path: Path) -> None:
    pages = {
        "/": Page(200, '<a href="/a?token=walk-secret">a</a> <a href="/b">b</a>'),
        "/a?token=walk-secret": Page(200, '<a href="/deeper">deeper</a>'),
        "/b": Page(404, "gone"),
    }
    with serve_pages(pages) as url:
        args = ["capture", url, "-o", str(tmp_path), "--settle", "0", "--depth", "1"]
        result = runner.invoke(app, [*args, "--pause", "1", "--report"])
    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    assert lines[4].startswith("walk:    3 pages, to depth 1, at most 10, 1 s apart, on http://")
    assert lines[4].endswith("; stopped at the depth limit")
    assert lines[5] == "robots:  HTTP 404, so every page may be visited"
    assert lines[6] == "pages not visited: 1 beyond the depth"
    assert lines[8].split() == ["DEPTH", "STATUS", "REQUESTS", "FAILED", "BYTES", "URL"]
    assert lines[10].endswith("/a?…")
    assert [line.split()[1] for line in lines[9:12]] == ["200", "200", "404"]
    (summary_path,) = tmp_path.glob("*.summary.json")
    summary = json.loads(summary_path.read_text())
    assert summary["schema"] == 4
    assert [page["status"] for page in summary["walk"]["pages"]] == [200, 200, 404]
    assert summary["hosts"][0]["requests"] == sum(
        page["requests"] for page in summary["walk"]["pages"]
    )
    (html_path,) = tmp_path.glob("*.report.html")
    html = html_path.read_text()
    assert "These numbers cover 3 pages of http://" in html
    for text in (summary_path.read_text(), html):
        assert "walk-secret" not in text
    (har_path,) = tmp_path.glob("*.har")
    assert "walk-secret" in har_path.read_text()


@pytest.mark.behaviour
def test_a_host_that_never_answered_shows_the_ases_of_its_lookups(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    answered = {
        "request": {"url": "https://www.example.test/"},
        "response": {"status": 503, "_transferSize": 1200},
        "serverIPAddress": "203.0.113.130",
    }
    rejected = {
        "request": {"url": "https://cdn.example.test/a.js"},
        "response": {"status": -1, "_failureText": "net::ERR_CERT_AUTHORITY_INVALID"},
    }
    har: dict[str, object] = {"log": {"entries": [answered, rejected]}}
    monkeypatch.setattr("hartography.cli.capture", _fake_capture(har, page_status=503))
    result = runner.invoke(app, ["capture", "www.example.test", "-o", str(tmp_path)])
    assert result.exit_code == 0, result.output
    rows = [re.split(r"  +", line) for line in result.stdout.splitlines()]
    unnamed = "AS64501 (unknown organization)"
    assert [unnamed, "-", "AS64501", "1", "100.0", "1200", "100.0"] in rows
    header = rows.index(["HOST", "AS BY DNS", "AS BY TLS PROBE"])
    assert "count in no share" in rows[header - 1][0]
    both = "AS64496 / AS64500 Example CDN, Inc. / Example Hosting S.A."
    assert rows[header + 1][:2] == ["cdn.example.test", both]
    assert rows[header + 2] == [""]
    summary = json.loads((tmp_path / "www.example.test.summary.json").read_text())
    dead = next(host for host in summary["hosts"] if host["host"] == "cdn.example.test")
    assert dead["addresses"] == []
    by_dns = [item for item in dead["lookup_addresses"] if item["sources"] == ["dns"]]
    assert [(item["address"], item["origins"]) for item in by_dns] == [
        ("203.0.113.81", "64496_64500")
    ]
    assert [share["requests"] for share in summary["organizations"]] == [1]

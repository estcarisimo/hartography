import json
import logging
import socket
import tempfile
from pathlib import Path

import pytest
from fakes import FakeBrowser, FakeContext, fake_playwright
from sites import (
    CA_NAME,
    LEAF_NAME,
    SESSION_COOKIE,
    SESSION_PASSWORD,
    SESSION_TOKEN,
    SessionHandler,
    serve,
)

from hartography.capture import CaptureError, capture, normalize_url
from hartography.har import load_har, summarize


@pytest.mark.behaviour
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("example.com", "https://example.com/"),
        ("  example.com/path?q=1  ", "https://example.com/path?q=1"),
        ("HTTP://Example.com", "http://Example.com/"),
        ("https://example.com:8443/a", "https://example.com:8443/a"),
        ("example.com/?next=http://x.test/", "https://example.com/?next=http://x.test/"),
    ],
)
def test_normalize_url(raw: str, expected: str) -> None:
    assert normalize_url(raw) == expected


@pytest.mark.behaviour
@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ("ftp://example.com/", "only http and https"),
        ("https:///path", "no host name"),
        ("example.com:abc", "invalid port"),
        ("example.com:99999", "invalid port"),
        ("example.com:0", "invalid port"),
        ("https://user:secret@example.com/", "remove the user name and password"),
    ],
)
def test_normalize_url_rejects(raw: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        normalize_url(raw)


@pytest.mark.behaviour
def test_capture_records_every_request_with_its_server_ip(http_site: str, tmp_path: Path) -> None:
    har_path = tmp_path / "page.har"
    result = capture(http_site, har_path, settle=0.5)
    assert result.final_url == http_site
    assert result.browser_version.split(".")[0].isdigit()
    entries = load_har(har_path)["log"]["entries"]
    urls = {entry["request"]["url"] for entry in entries}
    assert {http_site, f"{http_site}style.css", f"{http_site}app.js"} <= urls
    assert all("text" not in entry["response"]["content"] for entry in entries)
    (host,) = summarize(entries)
    assert host.host == "localhost"
    assert host.requests >= 3
    assert host.server_ips == ("127.0.0.1",)
    assert host.transfer_bytes > len("p { color: teal; }\n" * 50)
    assert host.tls is None


@pytest.mark.behaviour
def test_capture_records_tls_details(https_site: str, tmp_path: Path) -> None:
    har_path = tmp_path / "page.har"
    capture(https_site, har_path, settle=0.5, ignore_https_errors=True)
    (host,) = summarize(json.loads(har_path.read_text())["log"]["entries"])
    assert host.tls is not None
    assert host.tls.protocol.startswith("TLS 1.")
    assert host.tls.subject == LEAF_NAME
    assert host.tls.issuer == CA_NAME
    assert host.tls.valid_from is not None and host.tls.valid_to is not None
    assert host.tls.valid_from < host.tls.valid_to


@pytest.mark.behaviour
def test_capture_refuses_an_untrusted_certificate(https_site: str, tmp_path: Path) -> None:
    har_path = tmp_path / "page.har"
    with pytest.raises(CaptureError, match="ERR_CERT_AUTHORITY_INVALID"):
        capture(https_site, har_path, settle=0)
    assert not har_path.exists()


@pytest.mark.behaviour
def test_capture_fails_on_a_closed_port(tmp_path: Path) -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    har_path = tmp_path / "page.har"
    with pytest.raises(CaptureError, match="ERR_CONNECTION_REFUSED"):
        capture(f"http://127.0.0.1:{port}/", har_path, settle=0)
    assert not har_path.exists()


def _fake_browser(
    monkeypatch: pytest.MonkeyPatch, context: FakeContext, **options: str
) -> FakeBrowser:
    browser = FakeBrowser(context, **options)
    monkeypatch.setattr("hartography.capture.sync_playwright", fake_playwright)
    monkeypatch.setattr("hartography.capture.launch_chromium", lambda _: browser)
    return browser


@pytest.mark.behaviour
def test_capture_moves_the_finished_har_into_place(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    browser = _fake_browser(monkeypatch, FakeContext())
    har_path = tmp_path / "page.har"
    result = capture("https://example.com/", har_path, settle=0)
    assert result.final_url == "https://example.com/"
    assert load_har(har_path) == {"log": {"entries": []}}
    assert [path.name for path in tmp_path.iterdir()] == ["page.har"]
    assert browser.closed


@pytest.mark.behaviour
def test_a_failed_capture_keeps_an_earlier_har(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    browser = _fake_browser(monkeypatch, FakeContext(goto_error="net::ERR_CONNECTION_REFUSED"))
    har_path = tmp_path / "page.har"
    har_path.write_text("old")
    with pytest.raises(CaptureError, match="could not load .*ERR_CONNECTION_REFUSED"):
        capture("https://example.com/", har_path, settle=0)
    assert har_path.read_text() == "old"
    assert [path.name for path in tmp_path.iterdir()] == ["page.har"]
    assert browser.closed and browser.context.closed


@pytest.mark.behaviour
def test_the_load_error_survives_a_failed_close(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    context = FakeContext(goto_error="net::ERR_CONNECTION_REFUSED", close_error="target closed")
    _fake_browser(monkeypatch, context)
    monkeypatch.setattr(logging.getLogger("hartography"), "propagate", True)
    caplog.set_level(logging.WARNING, logger="hartography")
    with pytest.raises(CaptureError, match="could not load .*ERR_CONNECTION_REFUSED"):
        capture("https://example.com/", tmp_path / "page.har", settle=0)
    assert "target closed" in caplog.text
    assert list(tmp_path.iterdir()) == []


@pytest.mark.behaviour
def test_a_browser_error_while_waiting_fails_the_capture(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _fake_browser(monkeypatch, FakeContext(wait_error="target crashed"))
    with pytest.raises(CaptureError, match="capture of .* failed: target crashed"):
        capture("https://example.com/", tmp_path / "page.har", settle=0)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.behaviour
def test_a_failed_close_after_a_good_load_fails_the_capture(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _fake_browser(monkeypatch, FakeContext(close_error="disk full"))
    with pytest.raises(CaptureError, match="could not write the HAR .*disk full"):
        capture("https://example.com/", tmp_path / "page.har", settle=0)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.behaviour
def test_a_har_that_cannot_be_moved_into_place_fails_the_capture(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _fake_browser(monkeypatch, FakeContext())
    har_path = tmp_path / "page.har"
    har_path.mkdir()
    with pytest.raises(CaptureError, match="could not write the HAR to"):
        capture("https://example.com/", har_path, settle=0)
    assert [path.name for path in tmp_path.iterdir()] == ["page.har"]
    assert har_path.is_dir()


@pytest.mark.behaviour
def test_a_context_that_cannot_open_fails_the_capture(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    browser = _fake_browser(monkeypatch, FakeContext(), context_error="out of memory")
    with pytest.raises(CaptureError, match="could not open a browser .*out of memory"):
        capture("https://example.com/", tmp_path / "page.har", settle=0)
    assert list(tmp_path.iterdir()) == []
    assert browser.closed


@pytest.mark.behaviour
def test_a_browser_that_fails_to_close_keeps_the_load_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    context = FakeContext(goto_error="net::ERR_CONNECTION_REFUSED")
    _fake_browser(monkeypatch, context, close_error="browser close failed")
    monkeypatch.setattr(logging.getLogger("hartography"), "propagate", True)
    caplog.set_level(logging.WARNING, logger="hartography")
    with pytest.raises(CaptureError, match="ERR_CONNECTION_REFUSED"):
        capture("https://example.com/", tmp_path / "page.har", settle=0)
    assert "browser close failed" in caplog.text
    assert list(tmp_path.iterdir()) == []


@pytest.mark.behaviour
def test_a_browser_that_fails_to_close_after_a_good_capture_is_only_logged(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _fake_browser(monkeypatch, FakeContext(), close_error="browser close failed")
    har_path = tmp_path / "page.har"
    result = capture("https://example.com/", har_path, settle=0)
    assert result.browser_version == "1.2.3.4"
    assert load_har(har_path) == {"log": {"entries": []}}


@pytest.mark.behaviour
def test_capture_saves_no_cookies_credentials_or_form_fields(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    logins: list[str] = []
    monkeypatch.setattr(SessionHandler, "logins", logins)
    root = tmp_path / "site"
    root.mkdir()
    har_path = tmp_path / "page.har"
    with serve(root, tls=False, handler_class=SessionHandler) as url:
        capture(url, har_path, settle=1)
    assert logins == [
        f"session={SESSION_COOKIE} Bearer {SESSION_TOKEN} password={SESSION_PASSWORD}"
    ]
    text = har_path.read_text()
    assert not [
        secret for secret in (SESSION_COOKIE, SESSION_TOKEN, SESSION_PASSWORD) if secret in text
    ]
    (login,) = [
        entry
        for entry in load_har(har_path)["log"]["entries"]
        if entry["request"]["method"] == "POST"
    ]
    assert login["serverIPAddress"] == "127.0.0.1"
    assert login["request"]["bodySize"] == len(f"password={SESSION_PASSWORD}")
    assert login["response"]["_transferSize"] > 0
    names = {header["name"].lower() for header in login["response"]["headers"]}
    assert "cf-ray" in names
    assert "set-cookie" not in names


@pytest.mark.behaviour
def test_the_raw_recording_stays_out_of_the_output_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    temporary = tmp_path / "tmp"
    output = tmp_path / "out"
    temporary.mkdir()
    output.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temporary))
    context = FakeContext()
    _fake_browser(monkeypatch, context)
    capture("https://example.com/", output / "page.har", settle=0)
    assert context.har_path is not None
    assert context.har_path.is_relative_to(temporary)
    assert list(temporary.iterdir()) == []
    assert [path.name for path in output.iterdir()] == ["page.har"]


@pytest.mark.behaviour
@pytest.mark.parametrize(
    "recording",
    [
        "{",
        "{}",
        '{"log": {"entries": [{"request": {"headers": [{"value": "no name"}]}}]}}',
        '{"log": {"entries": [{"request": {"headers": ["not an object"]}}]}}',
        '{"log": {"entries": [{"response": "not an object"}]}}',
    ],
)
def test_a_recording_that_cannot_be_sanitized_keeps_an_earlier_har(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, recording: str
) -> None:
    _fake_browser(monkeypatch, FakeContext(har=recording))
    har_path = tmp_path / "page.har"
    har_path.write_text("old")
    with pytest.raises(CaptureError, match="could not write the HAR to"):
        capture("https://example.com/", har_path, settle=0)
    assert har_path.read_text() == "old"
    assert [path.name for path in tmp_path.iterdir()] == ["page.har"]


@pytest.mark.behaviour
def test_an_interrupted_write_keeps_an_earlier_har(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def interrupt(self: Path, target: Path) -> None:
        raise KeyboardInterrupt

    _fake_browser(monkeypatch, FakeContext())
    monkeypatch.setattr(Path, "replace", interrupt)
    har_path = tmp_path / "page.har"
    har_path.write_text("old")
    with pytest.raises(KeyboardInterrupt):
        capture("https://example.com/", har_path, settle=0)
    assert har_path.read_text() == "old"
    assert [path.name for path in tmp_path.iterdir()] == ["page.har"]

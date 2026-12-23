import json
import logging
import socket
import struct
import tempfile
import threading
from pathlib import Path
from typing import Any

import pytest
from fakes import FakeBrowser, FakeContext, fake_playwright
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page as PlaywrightPage
from sites import (
    CA_NAME,
    LEAF_NAME,
    SESSION_COOKIE,
    SESSION_PASSWORD,
    SESSION_TOKEN,
    URL_PASSWORD,
    URL_SITE,
    URL_SITE_HOST,
    URL_USER,
    WALK_COOKIE,
    WALK_SITE,
    EmptyErrorHandler,
    LocalServer,
    Page,
    SessionHandler,
    serve,
    serve_connections,
    serve_pages,
)

from hartography.capture import CaptureError, CaptureResult, capture, normalize_url
from hartography.har import load_har, server_ip, summarize
from hartography.walk import LinkSkip, NotVisited, RobotsOutcome, StopReason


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


def _move_to(target: str) -> Page:
    script = f"setTimeout(() => {{ location = '{target}'; }}, 100)"
    return Page(200, f"<script>onload = () => {script};</script>")


PUSH_STATE = "<script>onload = () => history.pushState(0, '', '/elsewhere');</script>"


@pytest.mark.behaviour
@pytest.mark.parametrize(
    ("pages", "final_path", "status"),
    [
        pytest.param({"/": Page(200, "hello")}, "", 200, id="good-page"),
        pytest.param({"/": Page(403, "blocked")}, "", 403, id="error-page"),
        pytest.param(
            {"/": Page(302, location="/blocked"), "/blocked": Page(403, "blocked")},
            "blocked",
            403,
            id="redirect-to-an-error",
        ),
        pytest.param(
            {"/": Page(200, '<link rel="stylesheet" href="no.css">'), "/no.css": Page(500)},
            "",
            200,
            id="good-page-with-a-failing-subresource",
        ),
        pytest.param(
            {"/": Page(200, '<iframe src="no.html"></iframe>'), "/no.html": Page(403, "blocked")},
            "",
            200,
            id="good-page-with-a-failing-iframe",
        ),
        pytest.param(
            {"/": Page(403, '<link rel="stylesheet" href="ok.css">'), "/ok.css": Page(200)},
            "",
            403,
            id="error-page-with-good-subresources",
        ),
        pytest.param(
            {"/": Page(403, '<iframe src="ok.html"></iframe>'), "/ok.html": Page(200, "hello")},
            "",
            403,
            id="error-page-with-a-good-iframe",
        ),
        pytest.param(
            {"/": _move_to("/blocked"), "/blocked": Page(403, "blocked")},
            "blocked",
            403,
            id="script-moves-to-an-error",
        ),
        pytest.param(
            {"/": _move_to("/nothing"), "/nothing": Page(204)},
            "",
            200,
            id="script-asks-for-a-page-without-content",
        ),
        pytest.param({"/": Page(403, PUSH_STATE)}, "elsewhere", 403, id="new-url-same-document"),
    ],
)
def test_capture_reports_the_status_of_the_page_it_ended_on(
    tmp_path: Path, pages: dict[str, Page], final_path: str, status: int
) -> None:
    with serve_pages(pages) as url:
        result = capture(url, tmp_path / "page.har", settle=1)
    assert result.final_url == f"{url}{final_path}"
    assert result.page_status == status


@pytest.mark.behaviour
def test_capture_reports_no_status_for_a_document_without_a_response(tmp_path: Path) -> None:
    with serve_pages({"/": _move_to("about:blank")}) as url:
        result = capture(url, tmp_path / "page.har", settle=1)
    assert result.final_url == "about:blank"
    assert result.page_status is None


@pytest.mark.behaviour
@pytest.mark.parametrize("path", ["", "moved"])
def test_an_error_without_a_body_keeps_its_status_and_its_server(tmp_path: Path, path: str) -> None:
    har_path = tmp_path / "page.har"
    with serve_pages({"/": Page(503), "/moved": Page(302, location="/")}) as url:
        result = capture(f"{url}{path}", har_path, settle=0)
    assert (result.final_url, result.page_status) == (url, 503)
    entries = load_har(har_path)["log"]["entries"]
    assert [entry["response"]["status"] for entry in entries][-1] == 503
    assert {server_ip(entry) for entry in entries} == {"127.0.0.1"}


@pytest.mark.behaviour
@pytest.mark.parametrize("body", ["", "sign in"])
def test_a_page_that_asks_for_a_password_keeps_its_status_and_its_server(
    tmp_path: Path, body: str
) -> None:
    har_path = tmp_path / "page.har"
    page = Page(401, body, headers={"WWW-Authenticate": 'Basic realm="private"'})
    with serve_pages({"/": page}) as url:
        result = capture(url, har_path, settle=0)
    assert (result.final_url, result.page_status) == (url, 401)
    (entry,) = load_har(har_path)["log"]["entries"]
    assert server_ip(entry) == "127.0.0.1"


@pytest.mark.behaviour
def test_an_error_page_behind_a_password_url_does_not_show_it(tmp_path: Path) -> None:
    har_path = tmp_path / "page.har"
    pages = {"/": Page(302, location=f"http://{URL_SITE_HOST}/gone"), "/gone": Page(503)}
    with serve_pages(pages) as url:
        result = capture(url, har_path, settle=0)
    assert (result.final_url, result.page_status) == (f"{url}gone", 503)
    assert URL_PASSWORD not in har_path.read_text()


@pytest.mark.behaviour
@pytest.mark.parametrize("prefix", ["http:/\t/", "/\t/", "ht\ttp://", "\x01http://"])
def test_a_location_with_characters_that_browsers_ignore_hides_no_password(
    tmp_path: Path, prefix: str
) -> None:
    har_path = tmp_path / "page.har"
    pages = {"/": Page(302, location=f"{prefix}{URL_SITE_HOST}/end"), "/end": Page(200, "end")}
    with serve_pages(pages) as url:
        result = capture(url, har_path, settle=0)
    assert result.final_url == f"{url}end"
    assert URL_PASSWORD not in har_path.read_text()


@pytest.mark.behaviour
def test_requests_made_while_the_capture_ends_do_not_cost_an_address(tmp_path: Path) -> None:
    har_path = tmp_path / "page.har"

    def cut_the_third(connection: socket.socket, server: LocalServer) -> None:
        connection.recv(4096)
        head = b"HTTP/1.1 200 OK\r\nConnection: close\r\nAccess-Control-Allow-Origin: *\r\n"
        length = b"5000" if server.connections == 3 else b"4"
        connection.sendall(head + b"Content-Length: " + length + b"\r\n\r\ndone")

    with serve_connections(cut_the_third) as server:
        target = f"http://127.0.0.1:{server.port}/"
        script = f"setInterval(() => fetch('{target}').catch(() => 0), 5)"
        with serve_pages({"/": Page(200, f"<script>{script}</script>")}) as url:
            capture(url, har_path, settle=0.5)
    cut = [
        entry
        for entry in load_har(har_path)["log"]["entries"]
        if entry["request"]["url"] == target
        and entry["response"].get("_failureText")
        and entry["response"]["status"] == 200
    ]
    assert cut
    assert server_ip(cut[0]) == "127.0.0.1"


def _cut(connection: socket.socket, _: LocalServer) -> None:
    connection.recv(4096)
    connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 5000\r\n\r\ncut")


def _reset(connection: socket.socket, _: LocalServer) -> None:
    connection.recv(4096)
    connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))


@pytest.mark.behaviour
def test_only_a_server_that_answered_gets_an_address(tmp_path: Path) -> None:
    har_path = tmp_path / "page.har"
    with serve_connections(_cut) as cut, serve_connections(_reset) as reset:
        images = {
            "cut": f"http://127.0.0.1:{cut.port}/",
            "reset": f"http://127.0.0.1:{reset.port}/",
            "tls": f"https://127.0.0.1:{reset.port}/",
            "blocked": "http://127.0.0.1:1/",
            "unresolved": "http://nowhere.invalid/",
        }
        body = "".join(f'<img src="{image}">' for image in images.values())
        with serve_pages({"/": Page(503, body + '<img src="/missing">')}) as url:
            result = capture(url, har_path, settle=0.5)
    assert result.page_status == 503
    found = {
        entry["request"]["url"]: (entry["response"]["status"], server_ip(entry))
        for entry in load_har(har_path)["log"]["entries"]
    }
    assert found == {
        url: (503, "127.0.0.1"),
        f"{url}missing": (404, "127.0.0.1"),
        images["cut"]: (200, "127.0.0.1"),
        **{images[name]: (-1, None) for name in ("reset", "tls", "blocked", "unresolved")},
    }


@pytest.mark.behaviour
def test_a_response_still_open_at_the_end_keeps_its_own_server(tmp_path: Path) -> None:
    har_path = tmp_path / "page.har"
    released = threading.Event()

    def stall_once(connection: socket.socket, server: LocalServer) -> None:
        connection.recv(4096)
        origin = b"Access-Control-Allow-Origin: *\r\nCache-Control: no-store\r\n"
        head = b"HTTP/1.1 200 OK\r\nConnection: close\r\n" + origin
        connection.sendall(head + b"Content-Length: 4\r\n\r\n")
        if server.connections == 1:
            connection.sendall(b"done")
        else:
            released.wait(10)

    with serve_connections(stall_once) as server:
        target = f"http://127.0.0.1:{server.port}/"
        script = f"fetch('{target}').then(r => r.text()).then(() => fetch('{target}'))"
        with serve_pages({"/": Page(200, f"<script>{script}</script>")}) as url:
            capture(url, har_path, settle=1)
        released.set()
    entries = [
        entry for entry in load_har(har_path)["log"]["entries"] if entry["request"]["url"] == target
    ]
    assert [(entry["response"]["_transferSize"] > 0, server_ip(entry)) for entry in entries] == [
        (True, "127.0.0.1"),
        (False, "127.0.0.1"),
    ]


@pytest.mark.behaviour
def test_an_https_error_without_a_body_keeps_its_tls_details(tmp_path: Path) -> None:
    har_path = tmp_path / "page.har"
    root = tmp_path / "site"
    root.mkdir()
    with serve(root, tls=True, handler_class=EmptyErrorHandler) as url:
        capture(url, har_path, settle=0, ignore_https_errors=True)
    (host,) = summarize(load_har(har_path)["log"]["entries"])
    assert host.server_ips == ("127.0.0.1",)
    assert host.tls is not None
    assert (host.tls.subject, host.tls.issuer) == (LEAF_NAME, CA_NAME)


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
def test_capture_saves_no_user_name_or_password_of_a_url(tmp_path: Path) -> None:
    har_path = tmp_path / "page.har"
    with serve_pages(URL_SITE) as url:
        result = capture(url, har_path, settle=0.5, depth=1, pause=0)
    assert result.final_url == f"{url}landing?token=kept"
    assert result.walk is not None
    assert [(page.url, page.final_url) for page in result.walk.pages] == [
        (url, f"{url}landing?token=kept"),
        (f"{url}next", f"{url}end"),
    ]
    text = har_path.read_text()
    assert URL_USER not in text
    assert URL_PASSWORD not in text
    log = load_har(har_path)["log"]
    assert log["pages"][0]["title"] == f"at {url}landing?token=kept"
    entries = {entry["request"]["url"]: entry for entry in log["entries"]}
    assert {f"{url}landing?token=kept", f"{url}image?size=1", f"{url}end"} <= entries.keys()
    assert entries[url]["response"]["redirectURL"] == f"{url}landing?token=kept"
    headers = {
        header["name"]: header["value"]
        for path in ("", "landing?token=kept")
        for header in entries[f"{url}{path}"]["response"]["headers"]
    }
    assert headers["Location"] == f"{url}landing?token=kept"
    assert headers["Content-Location"] == f"{url}landing"
    assert headers["Link"] == f"<{url}style.css>; rel=preload; as=style"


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


def _walk(
    pages: dict[str, Page], tmp_path: Path, **options: Any
) -> tuple[str, list[str], CaptureResult]:
    log: list[str] = []
    with serve_pages(pages, log) as url:
        result = capture(url, tmp_path / "site.har", settle=0.2, pause=0, **options)
    return url, log, result


@pytest.mark.behaviour
def test_a_walk_visits_each_page_of_the_site_once_breadth_first(tmp_path: Path) -> None:
    url, log, result = _walk(WALK_SITE, tmp_path, depth=2)
    walk = result.walk
    assert walk is not None
    assert walk.origin == url.rstrip("/")
    visited = [(page.final_url.removeprefix(url), page.depth, page.status) for page in walk.pages]
    assert visited == [
        ("", 0, 200),
        ("a", 1, 200),
        ("b", 1, 200),
        ("broken", 1, 404),
        ("empty-error", 1, 500),
        ("c?token=walk-secret", 1, 200),
        ("a/deep", 2, 200),
        ("b/loop", 2, 200),
    ]
    assert {page.error for page in walk.pages} == {None}
    assert walk.pages[0].links == 13
    assert walk.stopped_by is StopReason.DEPTH
    assert walk.not_visited == {NotVisited.DEPTH: 1}
    assert walk.skipped == {
        LinkSkip.FRAGMENT: 1,
        LinkSkip.NOT_HTTP: 1,
        LinkSkip.OTHER_ORIGIN: 1,
        LinkSkip.ROBOTS_TXT: 1,
        LinkSkip.DOWNLOAD: 1,
        LinkSkip.CDN_CGI: 2,
    }
    assert walk.robots is not None and walk.robots.outcome is RobotsOutcome.PARSED
    assert not [path for path in log if path.startswith("/cdn-cgi/")]
    documents = [path for path in log if not path.endswith((".css", ".ico"))]
    assert documents == [
        "/",
        "/robots.txt",
        "/a",
        "/b",
        "/broken",
        "/empty-error",
        "/c?token=walk-secret",
        "/a/deep",
        "/b/loop",
    ]


@pytest.mark.behaviour
def test_the_har_of_a_walk_holds_every_page_and_no_cookie(tmp_path: Path) -> None:
    _, _, result = _walk(WALK_SITE, tmp_path, depth=1)
    assert result.walk is not None
    document = load_har(result.har_path)
    pages = document["log"]["pages"]
    assert len(pages) == len(result.walk.pages) == 6
    references = {entry["pageref"] for entry in document["log"]["entries"]}
    assert references == {page["id"] for page in pages}
    entries = document["log"]["entries"]
    (host,) = summarize(entries)
    assert host.requests == sum(page.requests for page in result.walk.pages)
    assert host.transfer_bytes == sum(page.transfer_bytes for page in result.walk.pages)
    assert WALK_COOKIE not in result.har_path.read_text()


@pytest.mark.behaviour
def test_a_walk_stops_at_the_page_cap(tmp_path: Path) -> None:
    _, log, result = _walk(WALK_SITE, tmp_path, depth=3, max_pages=3)
    assert result.walk is not None
    assert len(result.walk.pages) == 3
    assert result.walk.stopped_by is StopReason.MAX_PAGES
    assert result.walk.not_visited == {NotVisited.MAX_PAGES: 5}
    assert "/broken" not in log


@pytest.mark.behaviour
def test_a_walk_pauses_before_each_page_but_the_first(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pauses: list[float] = []
    monkeypatch.setattr("hartography.capture.sleep", pauses.append)
    pages = {
        "/": Page(200, '<a href="/a">a</a> <a href="/b">b</a>'),
        "/a": Page(200),
        "/b": Page(200),
    }
    with serve_pages(pages) as url:
        result = capture(url, tmp_path / "site.har", settle=0, depth=1, pause=7.5)
    assert result.walk is not None and len(result.walk.pages) == 3
    assert pauses == [7.5, 7.5]


@pytest.mark.behaviour
def test_a_walk_stops_when_the_site_asks_for_fewer_requests(tmp_path: Path) -> None:
    pages = {
        "/": Page(200, '<a href="/a">a</a> <a href="/b">b</a> <a href="/c">c</a>'),
        "/a": Page(429, "slow down"),
    }
    _, log, result = _walk(pages, tmp_path, depth=1)
    assert result.walk is not None
    assert [page.status for page in result.walk.pages] == [200, 429]
    assert result.walk.stopped_by is StopReason.TOO_MANY_REQUESTS
    assert result.walk.not_visited == {NotVisited.STOPPED: 2}
    assert "/b" not in log


@pytest.mark.behaviour
@pytest.mark.parametrize(
    ("robots", "outcome", "visited"),
    [
        (None, RobotsOutcome.UNAVAILABLE, 2),
        (Page(403, "no"), RobotsOutcome.UNAVAILABLE, 2),
        (Page(503, "down"), RobotsOutcome.UNREACHABLE, 1),
    ],
)
def test_a_walk_follows_rfc_9309_without_a_robots_txt(
    tmp_path: Path, robots: Page | None, outcome: RobotsOutcome, visited: int
) -> None:
    pages = {"/": Page(200, '<a href="/a">a</a>'), "/a": Page(200)}
    if robots is not None:
        pages["/robots.txt"] = robots
    _, _, result = _walk(pages, tmp_path, depth=1)
    assert result.walk is not None and result.walk.robots is not None
    assert result.walk.robots.outcome is outcome
    assert len(result.walk.pages) == visited
    assert result.walk.skipped[LinkSkip.ROBOTS_TXT] == 2 - visited


@pytest.mark.behaviour
def test_a_walk_reads_no_links_of_an_error_page(tmp_path: Path) -> None:
    pages = {"/": Page(403, '<a href="/a">a</a>'), "/a": Page(200)}
    _, log, result = _walk(pages, tmp_path, depth=1)
    assert result.page_status == 403
    assert result.walk is not None and len(result.walk.pages) == 1
    assert result.walk.stopped_by is None
    assert "/a" not in log


@pytest.mark.behaviour
def test_a_walk_reads_no_links_of_a_page_that_left_the_site(tmp_path: Path) -> None:
    pages = {
        "/": Page(200, '<a href="/away">away</a>'),
        "/away": Page(302, location="http://localhost:{port}/elsewhere"),
        "/elsewhere": Page(200, '<a href="/further">further</a>'),
    }
    _, log, result = _walk(pages, tmp_path, depth=2)
    assert result.walk is not None
    assert [page.depth for page in result.walk.pages] == [0, 1]
    assert result.walk.pages[1].final_url.startswith("http://localhost:")
    assert result.walk.pages[1].links == 1
    assert "/further" not in log


@pytest.mark.behaviour
def test_a_walk_whose_entry_page_fails_fails_as_before(tmp_path: Path) -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    har_path = tmp_path / "page.har"
    with pytest.raises(CaptureError, match="ERR_CONNECTION_REFUSED"):
        capture(f"http://127.0.0.1:{port}/", har_path, settle=0, depth=2, pause=0)
    assert not har_path.exists()


@pytest.mark.behaviour
def test_without_depth_no_walk_and_no_robots_txt(tmp_path: Path) -> None:
    _, log, result = _walk(WALK_SITE, tmp_path)
    assert result.walk is None
    assert "pages" in load_har(result.har_path)["log"]
    assert [path for path in log if path != "/favicon.ico"] == ["/"]


@pytest.mark.behaviour
@pytest.mark.parametrize(
    "options", [{"depth": -1}, {"depth": 1, "max_pages": 0}, {"depth": 1, "pause": -1.0}]
)
def test_capture_rejects_a_walk_without_bounds(tmp_path: Path, options: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="invalid walk"):
        capture("https://example.test/", tmp_path / "page.har", **options)


@pytest.mark.behaviour
def test_a_walk_stops_at_once_when_the_first_page_answers_429(tmp_path: Path) -> None:
    pages = {"/": Page(429, '<a href="/a">a</a>'), "/a": Page(200)}
    _, log, result = _walk(pages, tmp_path, depth=1)
    assert result.walk is not None
    assert result.walk.stopped_by is StopReason.TOO_MANY_REQUESTS
    assert len(result.walk.pages) == 1
    assert "/a" not in log


@pytest.mark.behaviour
def test_a_walk_from_a_page_that_ended_on_no_url_has_no_origin(tmp_path: Path) -> None:
    _, log, result = _walk({"/": _move_to("about:blank")}, tmp_path, depth=1)
    assert result.walk is not None
    assert result.walk.origin is None and result.walk.robots is None
    assert "/robots.txt" not in log


@pytest.mark.behaviour
def test_a_robots_txt_that_redirects_forever_allows_nothing(tmp_path: Path) -> None:
    pages = {
        "/": Page(200, '<a href="/a">a</a>'),
        "/robots.txt": Page(302, location="/robots.txt"),
        "/a": Page(200),
    }
    _, log, result = _walk(pages, tmp_path, depth=1)
    assert result.walk is not None and result.walk.robots is not None
    assert result.walk.robots.outcome is RobotsOutcome.UNREACHABLE
    assert result.walk.robots.status is None
    assert result.walk.robots.error == "browser_error"
    assert "/a" not in log


@pytest.mark.behaviour
def test_links_that_the_page_tampered_with_are_not_followed(tmp_path: Path) -> None:
    script = "<script>Array.prototype.map = function () { return 5; };</script>"
    pages = {"/": Page(200, f'{script}<a href="/a">a</a>'), "/a": Page(200)}
    _, log, result = _walk(pages, tmp_path, depth=1)
    assert result.walk is not None
    assert result.walk.pages[0].links is None
    assert "/a" not in log


@pytest.mark.behaviour
def test_links_that_cannot_be_read_are_not_followed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def fail(*_: object) -> None:
        raise PlaywrightError("Execution context was destroyed")

    monkeypatch.setattr(PlaywrightPage, "eval_on_selector_all", fail)
    pages = {"/": Page(200, '<a href="/a">a</a>'), "/a": Page(200)}
    _, log, result = _walk(pages, tmp_path, depth=1)
    assert result.walk is not None
    assert result.walk.pages[0].links is None
    assert "/a" not in log


@pytest.mark.behaviour
def test_a_walk_follows_links_inside_an_svg_image(tmp_path: Path) -> None:
    svg = '<svg><a href="/drawn"><text y="10">drawn</text></a></svg>'
    pages = {"/": Page(200, f'<a href="/a">a</a>{svg}'), "/a": Page(200), "/drawn": Page(200)}
    _, log, result = _walk(pages, tmp_path, depth=1)
    assert result.walk is not None
    assert result.walk.pages[0].links == 2
    assert {"/a", "/drawn"} <= set(log)


@pytest.mark.behaviour
def test_a_walk_reads_no_links_of_a_page_that_redirected_to_a_disallowed_url(
    tmp_path: Path,
) -> None:
    pages = {
        "/": Page(200, '<a href="/go">go</a>'),
        "/robots.txt": Page(200, "User-agent: *\nDisallow: /private\n"),
        "/go": Page(302, location="/private/page"),
        "/private/page": Page(200, '<a href="/private/more">more</a>'),
    }
    _, log, result = _walk(pages, tmp_path, depth=2)
    assert result.walk is not None
    assert [page.final_url.rsplit("/", 2)[-2:] for page in result.walk.pages][1] == [
        "private",
        "page",
    ]
    assert "/private/more" not in log


@pytest.mark.behaviour
def test_an_entry_page_under_cdn_cgi_is_still_loaded(tmp_path: Path) -> None:
    pages = {
        "/cdn-cgi/start": Page(200, '<a href="/a">a</a> <a href="/cdn-cgi/other">other</a>'),
        "/a": Page(200),
    }
    log: list[str] = []
    with serve_pages(pages, log) as url:
        result = capture(f"{url}cdn-cgi/start", tmp_path / "site.har", settle=0, depth=1, pause=0)
    assert result.page_status == 200
    assert result.walk is not None
    assert [page.status for page in result.walk.pages] == [200, 200]
    assert result.walk.skipped == {LinkSkip.CDN_CGI: 1}
    assert "/cdn-cgi/other" not in log

import re
from collections.abc import Iterator
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import pytest
from fakes import fake_playwright
from playwright.sync_api import Browser, Error, sync_playwright
from report_data import (
    GIVEN_ADDRESS,
    ORDINARY,
    SYSTEM_ADDRESS,
    TYPICAL,
    Server,
    make_summary,
    many_servers,
    synthetic_walk,
)

from hartography.browser import launch_chromium
from hartography.render import print_pdf, render_html, short
from hartography.report import ReportError, build_report
from hartography.summary import visible

SOURCE = "www.example.test.summary.json"
PAYLOAD = "\"'><script>document.title='owned'</script><img src=http://evil.test/ onerror=alert(1)>"
HOSTILE = (
    Server(
        "a\"'><script>alert(1)<.example.test",
        "192.0.2.9",
        cname=PAYLOAD,
        zone=PAYLOAD,
        nameservers=(PAYLOAD,),
        issuer=PAYLOAD,
        differs=True,
    ),
)
DEAD = tuple(Server(f"dead{index}.example.test", None, (), failed=1) for index in range(5))
NAMED = tuple(
    Server(
        f"telemetry{index}.examplemetrics.test",
        None,
        (),
        failed=1,
        answers=("203.0.113.20", "192.0.2.10"),
    )
    for index in range(5)
)
TAGS = frozenset(
    re.findall(
        r"\w+",
        "html head meta title style body div strong header main footer p h1 h2 small code "
        "dl dt dd section table thead tbody tr th td svg rect ul li",
    )
)


class _Page(HTMLParser):
    """Collects the tags, the attributes and the text of a document."""

    def __init__(self, html: str) -> None:
        super().__init__()
        self.tags: set[str] = set()
        self.attributes: set[str] = set()
        self.text = ""
        self.feed(html)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.add(tag)
        self.attributes.update(name for name, _ in attrs)

    def handle_data(self, data: str) -> None:
        self.text += data


def _html(directory: Path, servers: tuple[Server, ...] = ORDINARY, **options: Any) -> str:
    return render_html(build_report(make_summary(directory, servers, **options), SOURCE))


def _hostile(value: Any) -> Any:
    """Put the payload in every string of a summary that a page, DNS or a certificate can set."""
    if isinstance(value, dict):
        return {key: _hostile(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_hostile(item) for item in value]
    return PAYLOAD if isinstance(value, str) else value


def _pdf_pages(pdf: bytes) -> int:
    return len(re.findall(rb"/Type\s*/Page\b", pdf))


@pytest.fixture
def browser() -> Iterator[Browser]:
    with sync_playwright() as playwright:
        running = launch_chromium(playwright)
        yield running
        running.close()


@pytest.mark.behaviour
def test_the_page_is_self_contained(tmp_path: Path) -> None:
    html = _html(tmp_path)
    page = _Page(html)
    assert page.tags <= TAGS
    assert not page.attributes & {"src", "href", "style", "onload", "onerror", "onclick"}
    assert "url(" not in html
    assert "@import" not in html
    assert "default-src 'none'" in html


@pytest.mark.behaviour
def test_hostile_values_are_text_in_html(tmp_path: Path) -> None:
    summary = make_summary(tmp_path)
    for host in summary["hosts"]:
        host["host"] = PAYLOAD
        host["tls"].update(issuer=PAYLOAD, protocol=PAYLOAD)
        for probe in host["tls_probes"]:
            probe["host"] = PAYLOAD
        for result in host["dns"]["results"]:
            result["authority"].update(zone=PAYLOAD, nameservers=[PAYLOAD])
            result["a"]["cname_chain"] = [{"name": PAYLOAD, "target": PAYLOAD, "ttl": 1}]
        for address in (*host["addresses"], *host["lookup_addresses"]):
            address["organizations"] = _hostile(address["organizations"])
        for record in host["providers"]:
            for item in (*record["providers"], *record["suggested"]):
                item["name"] = PAYLOAD
    for record in summary["organizations"]:
        record["organizations"] = _hostile(record["organizations"])
    for record in summary["providers"]:
        for item in record["providers"]:
            item["name"] = PAYLOAD
    for record in summary["control"]:
        for system in record["ases"]:
            system["name"] = PAYLOAD
    summary["site_country"] = {"country": PAYLOAD, "source": "cctld", "tld": PAYLOAD}
    summary["browser"] = summary["hartography"] = summary["rules"]["version"] = PAYLOAD
    summary["url"] = summary["final_url"] = f"https://{PAYLOAD.replace('/', '')}/{PAYLOAD}"
    page = _Page(render_html(build_report(summary, PAYLOAD)))
    assert page.tags <= TAGS
    assert not page.attributes & {"src", "href", "onerror"}
    assert page.text.count("\"'><script>") > 10


@pytest.mark.behaviour
def test_hostile_values_neither_run_nor_load_in_chromium(tmp_path: Path, browser: Browser) -> None:
    page = browser.new_page()
    seen: list[str] = []
    page.on("request", lambda request: seen.append(request.url))
    page.on("dialog", lambda dialog: seen.append(dialog.message))
    page.set_content(_html(tmp_path, HOSTILE))
    assert page.title() == "Hartography report: www.example.test"
    assert page.locator("img, script").count() == 0
    assert seen == []


@pytest.mark.behaviour
def test_hostile_values_add_no_actions_to_the_pdf(tmp_path: Path) -> None:
    pdf = print_pdf(_html(tmp_path, HOSTILE))
    assert pdf.startswith(b"%PDF-")
    for forbidden in (b"/JavaScript", b"/URI", b"/Launch", b"/EmbeddedFile"):
        assert forbidden not in pdf


@pytest.mark.behaviour
def test_invisible_characters_are_spelled_out(tmp_path: Path) -> None:
    trick = "safe\u202e\u0000\ud800\u2028\nname"
    servers = (Server("www.example.test", "192.0.2.9", issuer=trick, zone=trick),)
    html = _html(tmp_path, servers)
    html.encode("utf-8")
    assert "\u202e" not in html
    assert "safe\\u202e\\u0000\\ud800\\u2028\\u000aname" in html


@pytest.mark.behaviour
def test_visible_keeps_ordinary_text() -> None:
    assert visible("Organización de Ejemplo, 例え 🗺") == "Organización de Ejemplo, 例え 🗺"


@pytest.mark.behaviour
def test_short_keeps_both_ends() -> None:
    assert short("example.test", 12) == "example.test"
    assert short("a" * 50 + ".example.test", 21) == "aaaaaaaaaa…ample.test"
    assert len(short("a" * 500, 50)) == 50


@pytest.mark.behaviour
@pytest.mark.parametrize("status", [400, 403, 503])
def test_an_error_page_starts_with_a_warning(tmp_path: Path, status: int) -> None:
    html = _html(tmp_path, page_status=status)
    body = html[html.index("<body>") :]
    assert body.index("Warning: this is an error page, not the site") < body.index("<header>")
    assert f"The server answered HTTP {status}." in body
    normal = _html(tmp_path)
    tables = body[body.index("<h2>Organizations</h2>") :]
    assert tables == normal[normal.index("<h2>Organizations</h2>") :]


@pytest.mark.behaviour
def test_an_unknown_status_is_said(tmp_path: Path) -> None:
    html = _html(tmp_path, page_status=None)
    assert "Page status unknown" in html
    assert "Warning" not in html
    assert "Page status unknown" not in _html(tmp_path)


@pytest.mark.behaviour
def test_sections_that_were_turned_off_say_so(tmp_path: Path) -> None:
    text = _Page(_html(tmp_path, routing=False, dns=False, tls=False)).text
    for option in ("--no-routing", "--no-dns", "--no-tls-probe"):
        assert f"The capture ran with {option}." in text
    assert "Unknown" not in text
    assert "Own TLS check" not in text
    for option in ("--no-routing", "--no-dns", "--no-tls-probe"):
        assert option not in _html(tmp_path)


@pytest.mark.behaviour
def test_what_is_left_out_is_counted_and_located(tmp_path: Path) -> None:
    text = _Page(_html(tmp_path, many_servers(48))).text
    assert f"39 more hosts, with 73.0% of the bytes, in {SOURCE}." in text
    for rest in ("43 more conflicts", "8 more zones", "43 more CNAMEs", "27 more problems"):
        assert f"{rest} in {SOURCE}." in text
    assert "12 others" in text


@pytest.mark.behaviour
def test_secrets_and_the_users_network_stay_out(tmp_path: Path) -> None:
    html = _html(
        tmp_path,
        url="https://www.example.test/a?token=secret-1",
        final_url="https://www.example.test/b#secret-2",
    )
    assert "secret" not in html
    assert "query string and fragment left out" in html
    assert SYSTEM_ADDRESS not in html
    assert GIVEN_ADDRESS not in html
    assert "DNS resolvers: system, quad9, another resolver" in html


@pytest.mark.behaviour
@pytest.mark.parametrize("width", [360, 1100])
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_no_width_needs_sideways_scrolling(
    tmp_path: Path, browser: Browser, width: int, scheme: Any
) -> None:
    name = "a-very-long-name-that-goes-on-" * 7 + "x.test"
    servers = (
        Server(name, "192.0.2.9", cname=name, zone=name, nameservers=(name,), issuer="W" * 300),
        *ORDINARY,
    )
    page = browser.new_page(viewport={"width": width, "height": 800}, color_scheme=scheme)
    page.set_content(_html(tmp_path, servers, url=f"https://{name}/{'x' * 400}"))
    assert page.evaluate("document.documentElement.scrollWidth") <= width
    background = page.evaluate("getComputedStyle(document.body).backgroundColor")
    assert background == ("rgb(255, 255, 255)" if scheme == "light" else "rgb(25, 25, 25)")
    page.close()


@pytest.mark.behaviour
@pytest.mark.parametrize(
    ("options", "pages"),
    [
        ({}, 1),
        ({"servers": TYPICAL}, 1),
        ({"page_status": 403}, 1),
        ({"servers": TYPICAL, "page_status": 503}, 1),
        ({"servers": (*ORDINARY, *DEAD), "page_status": 503}, 1),
        ({"servers": (*TYPICAL, *DEAD)}, 1),
        ({"servers": (*TYPICAL, *DEAD), "page_status": 503}, 1),
        ({"servers": (*ORDINARY, *NAMED), "page_status": 503}, 1),
        ({"servers": (*TYPICAL, *NAMED)}, 1),
        ({"servers": (*TYPICAL, *NAMED), "page_status": 503}, 1),
        ({"routing": False, "dns": False, "tls": False}, 1),
        ({"servers": many_servers()}, 2),
        ({"walk": synthetic_walk(10)}, 1),
        ({"servers": TYPICAL, "walk": synthetic_walk(10)}, 1),
        ({"servers": (*TYPICAL, *NAMED), "page_status": 503, "walk": synthetic_walk(10)}, 1),
        ({"routing": False, "dns": False, "tls": False, "walk": synthetic_walk(3)}, 1),
    ],
)
def test_pdf_pages(tmp_path: Path, options: dict[str, Any], pages: int) -> None:
    pdf = print_pdf(_html(tmp_path, **options))
    assert _pdf_pages(pdf) == pages
    (box,) = set(re.findall(rb"/MediaBox\s*\[\s*0 0 ([\d.]+ [\d.]+)\s*\]", pdf))
    assert [round(float(side)) for side in box.split()] == [595, 842]


class _BrokenBrowser:
    """A browser that cannot open a context."""

    closed = False

    def new_context(self, **_: Any) -> None:
        raise Error("out of memory")

    def close(self) -> None:
        self.closed = True


@pytest.mark.behaviour
def test_a_failed_print_is_reported_and_closes_the_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    broken = _BrokenBrowser()
    monkeypatch.setattr("hartography.render.sync_playwright", fake_playwright)
    monkeypatch.setattr("hartography.render.launch_chromium", lambda _: broken)
    with pytest.raises(ReportError, match="could not print the report: out of memory"):
        print_pdf("<p>")
    assert broken.closed


@pytest.mark.behaviour
def test_a_value_of_the_wrong_type_is_reported(tmp_path: Path) -> None:
    summary = make_summary(tmp_path)
    summary["organizations"][2]["request_share"] = "x"
    with pytest.raises(ReportError, match="has a malformed value: ValueError"):
        render_html(build_report(summary, SOURCE))


@pytest.mark.behaviour
def test_different_addresses_are_not_blamed_on_cdns_alone(tmp_path: Path) -> None:
    text = " ".join(_Page(_html(tmp_path)).text.split())
    assert (
        "The resolvers gave different addresses for cdn.example.test. A CDN can answer each "
        "resolver differently, and a resolver can block a name."
    ) in text


@pytest.mark.behaviour
def test_the_typical_capture_keeps_its_shape(tmp_path: Path) -> None:
    report = build_report(make_summary(tmp_path, TYPICAL), SOURCE)
    assert report.organizations is not None
    assert report.conflicts is not None
    assert report.dns is not None
    assert len(report.hosts.items) == 10
    assert len([row for row in report.organizations if row.identified]) == 4
    assert len(report.conflicts.items) == 1
    assert len(report.dns.zones.items) + report.dns.zones.omitted == 9
    assert len(report.dns.differing.items) + report.dns.differing.omitted == 5


@pytest.mark.behaviour
def test_hostile_values_of_a_walk_are_text_in_html(tmp_path: Path) -> None:
    summary = make_summary(tmp_path, walk=synthetic_walk(3))
    summary["walk"]["origin"] = PAYLOAD
    for page in summary["walk"]["pages"]:
        page["error"] = PAYLOAD
    html = render_html(build_report(summary, SOURCE))
    assert "<script>" not in html
    assert "<img" not in html
    assert "&lt;script&gt;" in html


@pytest.mark.behaviour
def test_a_walk_is_described_in_one_note(tmp_path: Path) -> None:
    text = " ".join(_Page(_html(tmp_path, walk=synthetic_walk(10))).text.split())
    assert (
        "These numbers cover 10 pages of https://www.example.test: the entry page and the pages "
        "its links led to, to depth 2, at most 10, 5 s apart. Results: 8 HTTP 200, 1 "
        "ERR_CONNECTION_RESET, 1 HTTP 404. It stopped at the page cap. Robots.txt was read and "
        "followed. Not loaded: 14 pages beyond the depth, 3 pages over the cap. Not followed: 31 "
        "links to other sites, 2 links disallowed by robots.txt, 4 links to a fragment. Each page "
        f"is listed in {SOURCE}."
    ) in text
    assert "HTTP 200 · 10 pages, to depth 2 ·" in text
    assert "The entry page's host comes first" in text

from collections import Counter

import pytest

from hartography.capture import error_code
from hartography.walk import (
    Frontier,
    Link,
    LinkSkip,
    NotVisited,
    PageVisit,
    Robots,
    RobotsOutcome,
    Rule,
    StopReason,
    Walk,
    display_url,
    normalize_link,
    origin,
    parse_robots,
    visit_traffic,
)

SITE = "https://www.example.test"
EVERYTHING = Robots(f"{SITE}/robots.txt", RobotsOutcome.UNAVAILABLE, 404, None)


@pytest.mark.behaviour
@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("HTTPS://WWW.Example.Test", "https://www.example.test/"),
        ("https://www.example.test:443/a#part", "https://www.example.test/a"),
        ("http://www.example.test:80/a?b=1#c", "http://www.example.test/a?b=1"),
        ("http://www.example.test:8080/", "http://www.example.test:8080/"),
        ("https://user@www.example.test/a", "https://www.example.test/a"),
        ("http://[2001:DB8::1]:8080/x", "http://[2001:db8::1]:8080/x"),
        ("mailto:someone@example.test", None),
        ("https:///no-host", None),
        ("https://www.example.test:99999/", None),
    ],
)
def test_normalize_link(url: str, expected: str | None) -> None:
    assert normalize_link(url) == expected


@pytest.mark.behaviour
@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://www.example.test/a?b", "https://www.example.test"),
        ("http://127.0.0.1:8080/", "http://127.0.0.1:8080"),
        ("about:blank", None),
    ],
)
def test_origin(url: str, expected: str | None) -> None:
    assert origin(url) == expected


@pytest.mark.behaviour
@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://user:pw@www.example.test/a?token=1", ("https://www.example.test/a", True)),
        ("https://www.example.test/a#part", ("https://www.example.test/a", True)),
        ("https://www.example.test/a", ("https://www.example.test/a", False)),
        ("about:blank", ("about:", True)),
    ],
)
def test_display_url(url: str, expected: tuple[str, bool]) -> None:
    assert display_url(url) == expected


ROBOTS = """
# comment
User-agent: Hartography
Disallow: /private
Allow: /private/open
Disallow: /*.pdf$
Disallow: /search?

User-agent: other
User-agent: *
Disallow: /
"""


def _robots(text: str) -> Robots:
    return Robots(f"{SITE}/robots.txt", RobotsOutcome.PARSED, 200, None, parse_robots(text))


@pytest.mark.behaviour
@pytest.mark.parametrize(
    ("path", "allowed"),
    [
        ("/", True),
        ("/private", False),
        ("/private/secret", False),
        ("/private/open", True),
        ("/private/open/more", True),
        ("/report.pdf", False),
        ("/report.pdf?x=1", True),
        ("/search?q=a", False),
        ("/search", True),
        ("/robots.txt", True),
    ],
)
def test_robots_rules_for_hartography(path: str, allowed: bool) -> None:
    assert _robots(ROBOTS).allows(f"{SITE}{path}") is allowed


@pytest.mark.behaviour
def test_robots_falls_back_to_the_star_group() -> None:
    robots = _robots("User-agent: Other\nDisallow: /\n\nUser-agent: *\nDisallow: /a\n")
    assert robots.allows(f"{SITE}/b")
    assert not robots.allows(f"{SITE}/a/b")


@pytest.mark.behaviour
def test_robots_merges_the_groups_of_one_agent_and_ignores_empty_rules() -> None:
    text = (
        "User-agent: hartography\nDisallow: /a\n"
        "User-agent: *\nDisallow: /\n"
        "User-agent: HARTOGRAPHY\nDisallow:\nDisallow: /b\n"
    )
    assert parse_robots(text) == (
        Rule(allow=False, pattern="/a"),
        Rule(allow=False, pattern="/b"),
    )


@pytest.mark.behaviour
def test_a_group_for_hartography_without_rules_allows_everything() -> None:
    robots = _robots("User-agent: hartography\nDisallow:\n\nUser-agent: *\nDisallow: /\n")
    assert robots.allows(f"{SITE}/anything")


@pytest.mark.behaviour
def test_robots_ignores_a_byte_order_mark() -> None:
    assert parse_robots("\ufeffUser-agent: *\nDisallow: /private\n") == (
        Rule(allow=False, pattern="/private"),
    )


@pytest.mark.behaviour
def test_robots_lines_end_only_in_cr_lf_or_crlf() -> None:
    text = "User-agent: *\rDisallow: /a\x0cb\r\nDisallow: /c\u2028d\n"
    assert parse_robots(text) == (
        Rule(allow=False, pattern="/a\x0cb"),
        Rule(allow=False, pattern="/c\u2028d"),
    )


@pytest.mark.behaviour
def test_rules_outside_any_group_are_ignored() -> None:
    assert parse_robots("Disallow: /\nSitemap: https://www.example.test/map.xml\n") == ()


@pytest.mark.behaviour
def test_a_line_that_is_not_user_agent_ends_the_list_of_agents() -> None:
    text = "User-agent: hartography\nCrawl-delay: 5\nUser-agent: other\nDisallow: /\n"
    assert parse_robots(text) == ()


@pytest.mark.behaviour
def test_an_allow_and_a_disallow_of_the_same_length_allow() -> None:
    robots = _robots("User-agent: *\nDisallow: /page\nAllow: /page\n")
    assert robots.allows(f"{SITE}/page")


@pytest.mark.behaviour
def test_robots_reads_only_the_first_500_kib() -> None:
    text = "User-agent: *\n" + "#" * (500 * 1024) + "\nDisallow: /\n"
    assert parse_robots(text) == ()


@pytest.mark.behaviour
@pytest.mark.parametrize(
    ("outcome", "allowed"),
    [(RobotsOutcome.UNAVAILABLE, True), (RobotsOutcome.UNREACHABLE, False)],
)
def test_robots_without_a_file(outcome: RobotsOutcome, allowed: bool) -> None:
    robots = Robots(f"{SITE}/robots.txt", outcome, None, "ERR_CONNECTION_REFUSED")
    assert robots.allows(f"{SITE}/page") is allowed


def _link(href: str, *, download: bool = False) -> Link:
    url = href if "://" in href or ":" in href.split("/")[0] else f"{SITE}{href}"
    return Link(href, url, download)


@pytest.mark.behaviour
def test_the_frontier_queues_new_pages_of_the_site_breadth_first() -> None:
    frontier = Frontier(SITE, EVERYTHING, max_depth=2)
    frontier.mark_visited(f"{SITE}/")
    frontier.add([_link("/b"), _link("/a"), _link("/b#x"), _link("/"), _link("/a?q=1")], 0)
    frontier.add([_link("/c")], 1)
    assert frontier.pending == 4
    assert [frontier.pop() for _ in range(4)] == [
        (f"{SITE}/b", 1),
        (f"{SITE}/a", 1),
        (f"{SITE}/a?q=1", 1),
        (f"{SITE}/c", 2),
    ]


@pytest.mark.behaviour
def test_the_frontier_counts_each_skipped_target_once() -> None:
    robots = _robots("User-agent: *\nDisallow: /private\n")
    frontier = Frontier(SITE, robots, max_depth=1)
    links = [
        Link("#top", f"{SITE}/#top", False),
        Link("#top", f"{SITE}/#top", False),
        Link("mailto:a@example.test", "mailto:a@example.test", False),
        Link("javascript:void(0)", "javascript:void(0)", False),
        Link("https://x.test:99999/", "https://x.test:99999/", False),
        _link("/file.zip", download=True),
        Link("https://other.example.test/", "https://other.example.test/", False),
        Link("http://www.example.test/", "http://www.example.test/", False),
        Link("https://other.example.test/", "https://other.example.test/", False),
        _link("/private/a"),
        _link("/private/a#again"),
        _link("/cdn-cgi/content?id=1"),
        _link("/cdn-cgi/content?id=1#again"),
        _link("/cdn-cgi/l/email-protection"),
        _link("/cdn-cgi"),
        _link("/not-cdn-cgi/"),
    ]
    frontier.add(links, 0)
    assert [frontier.pop()[0] for _ in range(frontier.pending)] == [
        f"{SITE}/cdn-cgi",
        f"{SITE}/not-cdn-cgi/",
    ]
    assert frontier.skipped == Counter(
        {
            LinkSkip.FRAGMENT: 1,
            LinkSkip.NOT_HTTP: 2,
            LinkSkip.MALFORMED: 1,
            LinkSkip.DOWNLOAD: 1,
            LinkSkip.OTHER_ORIGIN: 2,
            LinkSkip.ROBOTS_TXT: 1,
            LinkSkip.CDN_CGI: 2,
        }
    )


@pytest.mark.behaviour
def test_the_frontier_counts_pages_beyond_the_depth_and_those_it_gives_up() -> None:
    frontier = Frontier(SITE, EVERYTHING, max_depth=1)
    frontier.add([_link("/a"), _link("/b")], 0)
    frontier.add([_link("/c"), _link("/c"), _link("/a")], 1)
    assert frontier.not_visited == Counter({NotVisited.DEPTH: 1})
    assert frontier.give_up(NotVisited.MAX_PAGES) == 2
    assert frontier.pending == 0
    assert frontier.not_visited == Counter({NotVisited.DEPTH: 1, NotVisited.MAX_PAGES: 2})


@pytest.mark.behaviour
@pytest.mark.parametrize(
    ("message", "code"),
    [
        (
            "Page.goto: net::ERR_NAME_NOT_RESOLVED at https://x.test/?token=1",
            "ERR_NAME_NOT_RESOLVED",
        ),
        ("Page.goto: Timeout 30000ms exceeded.", "timeout"),
        ("Page.goto: Download is starting", "download"),
        ("Target page, context or browser has been closed", "browser_error"),
    ],
)
def test_error_codes_leave_out_the_url(message: str, code: str) -> None:
    assert error_code(message) == code


@pytest.mark.math
def test_visit_traffic_counts_as_the_host_summary_does() -> None:
    entries = [
        {"request": {"url": "https://a.test/"}, "response": {"status": 200, "_transferSize": 10}},
        {"request": {"url": "https://a.test/x"}, "response": {"status": 404, "bodySize": 5}},
        {"request": {"url": "https://b.test/"}, "response": {"status": -1}},
        {"request": {"url": "data:text/plain,x"}, "response": {"status": 200, "bodySize": 9}},
    ]
    assert visit_traffic(entries) == (2, 1, 15)


@pytest.mark.behaviour
def test_a_walk_record_has_every_reason_and_no_query_string() -> None:
    page = PageVisit(
        url=f"{SITE}/a?token=secret",
        final_url=f"{SITE}/b#part",
        depth=1,
        status=200,
        error=None,
        links=3,
        requests=4,
        failed_requests=1,
        transfer_bytes=500,
    )
    walk = Walk(
        max_depth=1,
        max_pages=5,
        pause=5.0,
        origin=SITE,
        robots=None,
        pages=(page,),
        stopped_by=StopReason.DEPTH,
        not_visited=Counter({NotVisited.DEPTH: 2}),
        skipped=Counter({LinkSkip.FRAGMENT: 1}),
    )
    record = walk.to_record()
    assert "secret" not in str(record)
    assert record["pages"] == [
        {
            "url": f"{SITE}/a",
            "final_url": f"{SITE}/b",
            "query_removed": True,
            "depth": 1,
            "status": 200,
            "error": None,
            "links": 3,
            "requests": 4,
            "failed_requests": 1,
            "transfer_bytes": 500,
        }
    ]
    assert record["stopped_by"] == "depth"
    assert record["not_visited"] == {"depth": 2, "max_pages": 0, "stopped": 0}
    assert record["links_skipped"] == {
        "fragment": 1,
        "not_http": 0,
        "malformed": 0,
        "download": 0,
        "other_origin": 0,
        "cdn_cgi": 0,
        "robots_txt": 0,
    }

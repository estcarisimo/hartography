import json
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from report_data import (
    GIVEN_ADDRESS,
    MORE_NETWORKS,
    NETWORKS,
    ORDINARY,
    SYSTEM_ADDRESS,
    Server,
    make_summary,
    many_servers,
    synthetic_walk,
)

from hartography.render import render_html
from hartography.report import (
    MAX_HOSTS,
    MAX_ROWS,
    MAX_SHARES,
    LookupRow,
    Report,
    ReportError,
    ShareRow,
    build_report,
    file_stem,
    load_report,
    percent,
    size,
)
from hartography.tls import ProbeOutcome, ValidationFailure
from hartography.walk import LinkSkip

SOURCE = "www.example.test.summary.json"


def _report(directory: Path, servers: tuple[Server, ...] = ORDINARY, **options: Any) -> Report:
    return build_report(make_summary(directory, servers, **options), SOURCE)


def _network(address: str | None) -> str | None:
    """Find the organization of an address by its text, without any routing code."""
    if address is None:
        return None
    if ":" in address:
        return {prefix.rstrip(":"): name for prefix, _, _, name, _ in MORE_NETWORKS}[
            address.rsplit("::", 1)[0]
        ]
    start, last = address.rsplit(".", 1)
    for prefix, length, _, name, _ in NETWORKS:
        base, first = prefix.rsplit(".", 1)
        if base == start and int(first) <= int(last) < int(first) + 2 ** (32 - length):
            return name
    return None


def _expected(servers: tuple[Server, ...]) -> tuple[Counter[str | None], Counter[str | None]]:
    requests: Counter[str | None] = Counter()
    sizes: Counter[str | None] = Counter()
    for server in servers:
        name = _network(server.address)
        requests[name] += len(server.sizes)
        sizes[name] += sum(server.sizes)
    return requests, sizes


@pytest.mark.math
@pytest.mark.parametrize("servers", [ORDINARY, many_servers()])
def test_shares_match_the_bytes_of_each_server(tmp_path: Path, servers: tuple[Server, ...]) -> None:
    requests, sizes = _expected(servers)
    report = _report(tmp_path, servers)
    assert report.organizations is not None
    *rows, unknown = report.organizations
    for row in rows:
        if row.identified:
            assert row.transfer_bytes == sizes[row.name]
            assert row.byte_share == pytest.approx(sizes[row.name] / sizes.total())
            assert row.request_share == pytest.approx(requests[row.name] / requests.total())
    assert unknown.name == "Unknown"
    assert unknown.byte_share == pytest.approx(sizes[None] / sizes.total())
    leaders = sum(number for name, number in sizes.most_common() if name) - sum(
        sorted((number for name, number in sizes.items() if name), reverse=True)[3:]
    )
    facts = {fact.label: fact.value for fact in report.facts}
    assert facts["Top three's bytes"] == f"{100 * leaders / sizes.total():.1f}%"
    assert facts["Organizations"] == str(len(set(sizes) - {None}))
    assert facts["Hosts"] == str(len(servers))
    assert facts["Requests"] == str(requests.total())


@pytest.mark.math
@pytest.mark.parametrize("servers", [ORDINARY, many_servers()])
def test_every_table_of_shares_adds_up_to_the_page(
    tmp_path: Path, servers: tuple[Server, ...]
) -> None:
    report = _report(tmp_path, servers)
    for rows in (report.organizations, report.providers, report.control):
        assert rows is not None
        assert sum(row.byte_share or 0 for row in rows) == pytest.approx(1)
        assert sum(row.request_share or 0 for row in rows) == pytest.approx(1)
        assert sum(row.transfer_bytes for row in rows) == sum(
            sum(server.sizes) for server in servers
        )


@pytest.mark.math
def test_the_omitted_hosts_have_the_rest_of_the_bytes(tmp_path: Path) -> None:
    servers = many_servers()
    report = _report(tmp_path, servers)
    first, *others = servers
    assert len(report.hosts.items) == MAX_HOSTS
    assert report.hosts.items[0].name == first.host
    assert report.hosts.omitted == len(servers) - MAX_HOSTS
    omitted = sorted((sum(server.sizes) for server in others), reverse=True)[MAX_HOSTS - 1 :]
    total = sum(sum(server.sizes) for server in servers)
    assert report.omitted_byte_share == pytest.approx(sum(omitted) / total)


@pytest.mark.behaviour
def test_long_lists_are_cut_and_counted(tmp_path: Path) -> None:
    report = _report(tmp_path, many_servers(48))
    assert report.organizations is not None
    assert [row.identified for row in report.organizations] == [True] * MAX_SHARES + [False] * 2
    assert report.organizations[MAX_SHARES].name == "12 others"
    assert report.conflicts is not None
    assert (len(report.conflicts.items), report.conflicts.omitted) == (MAX_ROWS, 48 - MAX_ROWS)
    assert report.dns is not None
    assert (len(report.dns.zones.items), report.dns.zones.omitted) == (MAX_ROWS, 13 - MAX_ROWS)
    assert report.dns.aliases.omitted == 48 - MAX_ROWS
    assert report.dns.differing.omitted == 16 - MAX_ROWS
    assert report.tls is not None
    assert (report.tls.servers, report.tls.valid) == (49, 17)
    assert report.tls.problems.omitted == 32 - MAX_ROWS


@pytest.mark.behaviour
def test_ordinary_report(tmp_path: Path) -> None:
    report = _report(tmp_path)
    assert report.site == "www.example.test"
    assert report.captured_at == datetime(2026, 12, 17, 17, 30, tzinfo=UTC)
    assert not report.error_page
    assert report.headline.subject == "Example CDN, Inc."
    assert report.headline.text == "served most of the page's bytes: 84.2%."
    assert report.headline.detail == (
        "That is 1.17 MB of 1.39 MB, in 6 of 13 requests. Third parties count too."
    )
    assert report.conflicts is not None
    (conflict,) = report.conflicts.items
    assert (conflict.host, conflict.address) == ("cdn.example.test", "Example CDN")
    assert (conflict.suggested, conflict.requests) == ("Example Cloud (header)", 4)
    assert [(row.name, row.hosts) for row in report.protocols] == [
        ("TLS 1.3", 5),
        ("QUIC (HTTP/3)", 1),
    ]
    assert report.control is not None
    assert [(row.name, row.detail) for row in report.control] == [
        ("Global", "Example CDN, Example Cloud"),
        ("State (AR)", "Example State Network"),
        ("Foreign, not classified", "Organización de Ejemplo"),
        ("Unknown", "no server address: 1 request"),
    ]
    assert report.dns is not None
    assert report.dns.zones.items[0].nameservers == "ns1.example.test +1 more"
    assert [alias.target for alias in report.dns.aliases.items] == [
        "www-example.excdn.test",
        "img-example.excdn.test",
    ]
    assert report.dns.differing.items == ("cdn.example.test",)
    assert report.tls is not None
    assert (report.tls.valid, report.tls.servers) == (5, 6)
    assert (report.tls.next_server, report.tls.next_days) == ("fonts.letras.test", 12)
    assert [(item.server, item.result) for item in report.tls.problems.items] == [
        ("stats.medidor.test", "expired 3 days ago")
    ]


@pytest.mark.behaviour
def test_resolvers_are_named_without_their_addresses(tmp_path: Path) -> None:
    report = _report(tmp_path)
    assert report.resolvers == ("system", "quad9", "another resolver")
    assert SYSTEM_ADDRESS not in repr(report)
    assert GIVEN_ADDRESS not in repr(report)


@pytest.mark.behaviour
@pytest.mark.parametrize(
    ("url", "shown", "cut"),
    [
        ("https://www.example.test/a?token=secret", "https://www.example.test/a", True),
        ("https://www.example.test/a#secret", "https://www.example.test/a", True),
        ("http://user:secret@www.example.test:81/", "http://www.example.test:81/", False),
        ("data:text/html,secret", "data:", True),
    ],
)
def test_urls_lose_what_can_hold_a_secret(tmp_path: Path, url: str, shown: str, cut: bool) -> None:
    report = _report(tmp_path, final_url=url)
    assert (report.final_url, report.url_shortened) == (shown, cut)
    assert "secret" not in repr(report)


@pytest.mark.behaviour
@pytest.mark.parametrize(
    ("status", "error"), [(200, False), (399, False), (400, True), (503, True), (None, False)]
)
def test_error_pages_start_at_400(tmp_path: Path, status: int | None, error: bool) -> None:
    report = _report(tmp_path, page_status=status)
    assert (report.page_status, report.error_page) == (status, error)
    assert ("error page's bytes" in report.headline.text) is error


@pytest.mark.behaviour
def test_what_was_turned_off_is_none_and_not_empty(tmp_path: Path) -> None:
    report = _report(tmp_path, routing=False, dns=False, tls=False)
    assert report.resolvers is None
    assert report.snapshots is None
    assert report.organizations is None
    assert report.providers is None
    assert report.control is None
    assert report.conflicts is None
    assert report.dns is None
    assert report.tls is None
    assert report.headline.text == "This capture does not say who served the page."
    assert ("ASes and organizations", "not looked up") in [
        (fact.label, fact.value) for fact in report.facts
    ]


@pytest.mark.behaviour
def test_the_unknown_part_leads_when_it_is_the_largest(tmp_path: Path) -> None:
    servers = (
        Server("www.example.test", "203.0.113.200", (5000,)),
        Server("a.example.test", "203.0.113.130", (4000,)),
        Server("b.example.test", None, (100,)),
        Server("c.excdn.test", "203.0.113.20", (900,)),
    )
    report = _report(tmp_path, servers, country=None)
    assert report.headline.subject == ""
    assert report.headline.text == "It is not known who served 51.0% of the page's bytes."
    assert report.headline.detail == (
        "The largest known network, AS64501 (unknown organization), served 40.0%."
    )
    assert report.organizations is not None
    assert report.organizations[-1].detail == (
        "no covering prefix: 1 request; no server address: 1 request"
    )
    assert report.providers is not None
    assert "Example CDN suggested: 1 request" in report.providers[-1].detail
    assert report.site_country.startswith("unknown")


@pytest.mark.behaviour
def test_the_headline_does_not_say_most_below_half(tmp_path: Path) -> None:
    assert _report(tmp_path, many_servers()).headline.text.startswith("served the largest share of")


@pytest.mark.behaviour
def test_a_page_without_bytes_or_hosts(tmp_path: Path) -> None:
    no_bytes = _report(tmp_path, (Server("www.example.test", "192.0.2.9", (0,)),))
    assert no_bytes.headline.text == "Chromium received no bytes for the page."
    assert no_bytes.organizations is not None
    assert no_bytes.organizations[0].byte_share is None
    nothing = _report(tmp_path, ())
    assert nothing.protocols == ()
    assert nothing.organizations == (ShareRow("Unknown", "", 0, 0, None, None, False),)


@pytest.mark.behaviour
@pytest.mark.parametrize("failure", list(ValidationFailure))
def test_every_validation_failure_has_words(tmp_path: Path, failure: ValidationFailure) -> None:
    servers = (Server("www.example.test", "192.0.2.9", failure=failure, days=-1),)
    tls = _report(tmp_path, servers).tls
    assert tls is not None
    assert tls.valid == 0
    assert "valid, " not in tls.problems.items[0].result


@pytest.mark.behaviour
@pytest.mark.parametrize("outcome", [item for item in ProbeOutcome if item != "completed"])
def test_every_failed_probe_is_shown_as_not_checked(tmp_path: Path, outcome: ProbeOutcome) -> None:
    report = _report(tmp_path, (Server("www.example.test", "192.0.2.9", outcome=outcome),))
    assert report.tls is not None
    assert report.tls.problems.items[0].result.startswith("not checked: ")
    assert report.hosts.items[0].check.startswith("not checked: ")


@pytest.mark.behaviour
def test_organizations_with_the_same_name_show_their_identifier(tmp_path: Path) -> None:
    summary = make_summary(tmp_path)
    for record in summary["organizations"]:
        for organization in record["organizations"]:
            organization["name"] = "Example Group"
    rows = build_report(summary, SOURCE).organizations
    assert rows is not None
    assert rows[0].name == "Example Group [ORG-64496]"


@pytest.mark.behaviour
def test_the_most_specific_zone_counts_when_a_resolver_filters_a_name(tmp_path: Path) -> None:
    summary = make_summary(tmp_path, ORDINARY[:1])
    filtered = summary["hosts"][0]["dns"]["results"][0]["authority"]
    filtered.update(zone="test", nameservers=["ns.root.test"])
    summary["dns"]["resolvers"][0]["outcomes"] = {"answer": 1, "timeout": 2}
    dns = build_report(summary, SOURCE).dns
    assert dns is not None
    (zone,) = dns.zones.items
    assert (zone.name, zone.nameservers) == ("example.test", "ns1.example.test +1 more")
    assert dns.failed == 2


@pytest.mark.behaviour
def test_stale_data_and_incomplete_registries_are_reported(tmp_path: Path) -> None:
    summary = make_summary(tmp_path)
    assert not build_report(summary, SOURCE).stale_check
    summary["routing"]["update_check"]["prefix_to_as"] = "failed"
    summary["routing"]["as_registration"]["incomplete_registries"] = ["LACNIC"]
    report = build_report(summary, SOURCE)
    assert report.stale_check
    assert report.incomplete_registries == ("LACNIC",)


@pytest.mark.behaviour
def test_the_report_says_that_borges_names_the_organizations(tmp_path: Path) -> None:
    summary = make_summary(tmp_path)
    plain = render_html(build_report(summary, SOURCE))
    assert "Borges" not in plain
    summary["routing"]["as_to_organization"] |= {"source": "borges", "date": "2026-12-18"}
    (organization,) = summary["organizations"][0]["organizations"]
    organization["registration_country"] = None
    organization["other_names"] = ["Example <One>", "Two", "Three", "Four"]
    report = build_report(summary, SOURCE)
    assert report.snapshots is not None
    assert report.snapshots[1:3] == (
        "organizations from Borges 2026-12-18",
        "AS names and countries from CAIDA AS2Org 2026-12-01",
    )
    assert report.organizations is not None
    assert report.organizations[0].detail == (
        "AS64496, ?; merges Example <One>; Two; Three +1 more"
    )
    html = render_html(report)
    assert "merges Example &lt;One&gt;; Two; Three +1 more" in html
    assert "Organizations come from Borges" in html
    summary["routing"]["as_registration"]["incomplete_registries"] = ["LACNIC"]
    html = render_html(build_report(summary, SOURCE))
    assert "of these registries, so control can be unknown: LACNIC" in html


@pytest.mark.behaviour
@pytest.mark.parametrize("schema", [1, 2, 3])
def test_older_summaries_name_organizations_with_as2org(tmp_path: Path, schema: int) -> None:
    summary = make_summary(tmp_path)
    expected = build_report(summary, SOURCE)
    summary["schema"] = schema
    del summary["routing"]["as_registration"]
    for key in ("source", "incomplete_registries"):
        del summary["routing"]["as_to_organization"][key]
    summary["routing"]["as_to_organization"]["incomplete_registries"] = ["LACNIC"]
    for row in summary["organizations"]:
        for organization in row["organizations"]:
            del organization["other_names"]
    if schema == 1:
        del summary["walk"]
    report = build_report(summary, SOURCE)
    assert report.incomplete_registries == ("LACNIC",)
    assert not report.borges
    assert (report.snapshots, report.organizations) == (expected.snapshots, expected.organizations)


@pytest.mark.behaviour
@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("not json", "is not a JSON file"),
        ("[]", "is not a Hartography summary"),
        ("{}", "is not a Hartography summary"),
        ('{"schema": 5}', "has schema 5, and hartography"),
        ('{"schema": "1"}', "has schema '1'"),
        ('{"schema": 1}', "is not a complete summary (KeyError"),
        ('{"schema": 1, "url": "http://[", "final_url": ""}', "is not a complete summary (Value"),
    ],
)
def test_a_file_that_is_not_a_supported_summary(tmp_path: Path, content: str, message: str) -> None:
    path = tmp_path / SOURCE
    path.write_text(content)
    with pytest.raises(ReportError) as raised:
        load_report(path)
    assert message in str(raised.value)


@pytest.mark.behaviour
def test_a_summary_without_a_newer_field_is_rejected(tmp_path: Path) -> None:
    summary = make_summary(tmp_path)
    del summary["page_status"]
    path = tmp_path / SOURCE
    path.write_text(json.dumps(summary))
    with pytest.raises(
        ReportError, match="page_status.* An earlier version .*capture the page again"
    ):
        load_report(path)


@pytest.mark.behaviour
def test_a_time_without_an_offset_is_rejected(tmp_path: Path) -> None:
    summary = make_summary(tmp_path) | {"captured_at": "2026-12-17T17:30:00"}
    with pytest.raises(ValueError, match="has no offset from UTC"):
        build_report(summary, SOURCE)


@pytest.mark.behaviour
def test_an_unreadable_file_is_reported(tmp_path: Path) -> None:
    with pytest.raises(ReportError, match="cannot read"):
        load_report(tmp_path / "missing.json")


@pytest.mark.behaviour
@pytest.mark.parametrize(
    ("name", "stem"),
    [
        (SOURCE, "www.example.test"),
        ("saved.json", "saved"),
        ("localhost_81.summary.json", "localhost_81"),
    ],
)
def test_file_stem(name: str, stem: str) -> None:
    assert file_stem(Path("out") / name) == stem


@pytest.mark.math
@pytest.mark.parametrize(
    ("share", "text"),
    [
        (None, "n/a"),
        (0, "0.0%"),
        (0.0004, "<0.1%"),
        (0.0005, "0.1%"),
        (1 / 3, "33.3%"),
        (1, "100.0%"),
    ],
)
def test_percent(share: float | None, text: str) -> None:
    assert percent(share) == text


@pytest.mark.math
@pytest.mark.parametrize(
    ("number", "text"),
    [
        (0, "0 B"),
        (999, "999 B"),
        (1000, "1.00 kB"),
        (35_268, "35.3 kB"),
        (999_499, "999 kB"),
        (999_500, "1.00 MB"),
        (1_690_842, "1.69 MB"),
        (2_500_000_000, "2.50 GB"),
        (1_500_000_000_000, "1,500 GB"),
    ],
)
def test_size(number: int, text: str) -> None:
    assert size(number) == text


@pytest.mark.behaviour
def test_a_walk_says_how_many_pages_the_numbers_cover(tmp_path: Path) -> None:
    report = _report(tmp_path, walk=synthetic_walk(10))
    assert report.walk is not None
    assert report.walk.pages == 10
    assert report.walk.results == "8 HTTP 200, 1 ERR_CONNECTION_RESET, 1 HTTP 404"
    assert report.walk.stop == "It stopped at the page cap."
    assert report.walk.robots == "robots.txt was read and followed"
    assert report.walk.not_visited == "14 pages beyond the depth, 3 pages over the cap"
    assert report.walk.skipped == (
        "31 links to other sites, 2 links disallowed by robots.txt, 4 links to a fragment"
    )
    assert report.facts[0].label == "Pages" and report.facts[0].value == "10"
    assert "of the bytes of 10 pages" in report.headline.text


@pytest.mark.behaviour
def test_a_capture_of_one_page_has_no_walk_and_says_the_page(tmp_path: Path) -> None:
    report = _report(tmp_path)
    assert report.walk is None
    assert report.facts[0].label == "Hosts"
    assert "of the page's bytes" in report.headline.text


@pytest.mark.behaviour
def test_results_that_do_not_fit_are_added_up(tmp_path: Path) -> None:
    summary = make_summary(tmp_path, walk=synthetic_walk(5))
    for page, status in zip(summary["walk"]["pages"], (200, 301, 403, 500, 200), strict=True):
        page.update(status=status, error=None)
    report = build_report(summary, SOURCE)
    assert report.walk is not None
    assert report.walk.results == "2 HTTP 200, 1 HTTP 301, 2 with 2 other results"


@pytest.mark.behaviour
def test_a_summary_of_schema_1_is_read_as_one_page(tmp_path: Path) -> None:
    summary = make_summary(tmp_path)
    summary["schema"] = 1
    del summary["walk"]
    path = tmp_path / SOURCE
    path.write_text(json.dumps(summary))
    report = load_report(path)
    assert report.walk is None
    assert report.facts == _report(tmp_path).facts


@pytest.mark.behaviour
def test_links_to_cdn_cgi_are_counted_in_the_note(tmp_path: Path) -> None:
    walk = synthetic_walk(3)
    walk.skipped[LinkSkip.CDN_CGI] = 2
    report = _report(tmp_path, walk=walk)
    assert report.walk is not None
    assert "2 links to Cloudflare's /cdn-cgi/" in report.walk.skipped


@pytest.mark.behaviour
def test_a_schema_2_walk_without_the_cdn_cgi_count_is_read(tmp_path: Path) -> None:
    summary = make_summary(tmp_path, walk=synthetic_walk(3))
    del summary["walk"]["links_skipped"]["cdn_cgi"]
    path = tmp_path / SOURCE
    path.write_text(json.dumps(summary))
    report = load_report(path)
    assert report.walk is not None
    assert not [note for note in report.walk.skipped if "cdn-cgi" in note]


UNNAMED = "AS64501 (unknown organization)"


@pytest.mark.behaviour
@pytest.mark.parametrize("status", [200, 404, 503])
def test_an_as_without_an_organization_is_named_by_its_number(tmp_path: Path, status: int) -> None:
    servers = (
        Server("www.example.test", "203.0.113.130", (4000,)),
        Server("cdn.example.test", "192.0.2.10", (1000,)),
    )
    report = _report(tmp_path, servers, page_status=status)
    assert report.headline.subject == UNNAMED
    assert report.organizations is not None
    assert [(row.name, row.requests, row.identified) for row in report.organizations] == [
        (UNNAMED, 1, True),
        ("Example CDN, Inc.", 1, True),
        ("Unknown", 0, False),
    ]
    assert [row.network for row in report.hosts.items] == [UNNAMED, "AS64496 Example CDN, Inc."]


@pytest.mark.behaviour
def test_an_unknown_control_names_the_networks_behind_it(tmp_path: Path) -> None:
    summary = make_summary(tmp_path, (Server("www.example.test", "192.0.2.10"),))
    summary["control"][0].update(control="unknown", unknown_reason="registration_country_unknown")
    rows = build_report(summary, SOURCE).control
    assert rows is not None
    assert rows[-1].detail == "registration country unknown (Example CDN): 1 request"


@pytest.mark.behaviour
def test_a_page_without_bytes_still_names_who_answered(tmp_path: Path) -> None:
    report = _report(tmp_path, (Server("www.example.test", "203.0.113.130", (0,)),))
    assert report.headline.text == "Chromium received no bytes for the page."
    assert report.headline.detail == f"{UNNAMED} answered 1 of 1 request."


@pytest.mark.behaviour
def test_a_host_without_a_server_address_shows_what_the_lookups_found(tmp_path: Path) -> None:
    dead = Server("dead.example.test", None, (), failed=2)
    summary = make_summary(tmp_path, (*ORDINARY[:2], dead))
    records = {host["host"]: host for host in summary["hosts"]}
    origin = records["cdn.example.test"]["addresses"][0]
    records["dead.example.test"]["lookup_addresses"] = [
        origin | {"sources": ["dns", "tls_probe"]},
        origin
        | {
            "origins": "64501",
            "ases": [{"asn": 64501, "name": None}],
            "organizations": [],
            "asns_without_organization": [64501],
            "sources": ["dns"],
        },
    ]
    report = build_report(summary, SOURCE)
    assert report.lookups is not None
    assert report.lookups.items == (
        LookupRow("dead.example.test", "AS64496 Example CDN, Inc. +1 more"),
    )
    assert report.organizations is not None
    assert sum(row.requests for row in report.organizations) == 7
    summary["schema"] = 2
    assert build_report(summary, SOURCE).lookups is None


@pytest.mark.behaviour
def test_an_address_without_a_prefix_does_not_hide_an_as(tmp_path: Path) -> None:
    blocked = Server(
        "dead.example.test", None, (), failed=1, answers=("203.0.113.200", "192.0.2.10")
    )
    report = _report(tmp_path, (*ORDINARY[:1], blocked))
    assert report.lookups is not None
    (row,) = report.lookups.items
    assert row.network == "AS64496 Example CDN, Inc. +1 more"


@pytest.mark.behaviour
def test_unrelated_ases_of_an_older_summary_are_not_one_network(tmp_path: Path) -> None:
    servers = (
        Server("www.example.test", "203.0.113.130", (6000,)),
        Server("cdn.example.test", "192.0.2.10", (4000,)),
    )
    summary = make_summary(tmp_path, servers)
    summary["schema"] = 2
    alone = build_report(summary, SOURCE)
    assert alone.headline.subject == UNNAMED
    summary["organizations"][0]["ases"].append({"asn": 64511, "name": None})
    report = build_report(summary, SOURCE)
    assert report.headline.subject == ""
    assert report.headline.text == "It is not known who served 60.0% of the page's bytes."
    assert report.organizations is not None
    assert [(row.name, row.identified) for row in report.organizations] == [
        ("Example CDN, Inc.", True),
        ("Unknown", False),
    ]
    assert "no organization for AS64501, AS64511" in report.organizations[-1].detail


@pytest.mark.behaviour
def test_hosts_that_no_lookup_found_have_no_table(tmp_path: Path) -> None:
    dead = Server("dead.example.test", None, (), failed=1)
    report = _report(tmp_path, (*ORDINARY[:1], dead), dns=False, tls=False)
    assert report.lookups is not None
    assert report.lookups.items == ()

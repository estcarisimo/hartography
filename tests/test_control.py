import random
from collections import defaultdict
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest
from routing_data import synthetic_routing
from rules_data import CDN, REGIONAL, STATE, synthetic_rules

from hartography.as2org import Organization
from hartography.control import (
    Control,
    ControlReport,
    ControlVerdict,
    CountrySource,
    SiteCountry,
    UnknownReason,
    classify_control,
    control_of_as,
    parse_country,
    site_country,
)
from hartography.routing import AutonomousSystem
from hartography.rules import Rules, load_rules

GLOBAL_US = "192.0.2.10"
STATE_AR = "192.0.2.200"
UNLISTED_AR = "2001:db8:1::1"
NO_COUNTRY = "198.51.100.7"
NO_ORGANIZATION = "203.0.113.130"
GLOBAL_AND_AR = "203.0.113.5"
UNCOVERED = "10.0.0.1"


def har_entry(ip: str | None, size: int = 100, host: str = "www.site.test") -> dict[str, Any]:
    record: dict[str, Any] = {
        "request": {"url": f"https://{host}/"},
        "response": {"status": 200, "_transferSize": size},
    }
    if ip is not None:
        record["serverIPAddress"] = ip
    return record


def serving(country: str | None) -> SiteCountry:
    source = CountrySource.OPTION if country else CountrySource.NOT_A_CCTLD
    return SiteCountry(country, source, "test")


def classify(
    tmp_path: Path,
    entries: list[dict[str, Any]],
    country: str | None,
    rules: Rules | None = None,
) -> ControlReport:
    routing = synthetic_routing(tmp_path).report(entries)
    return classify_control(entries, routing, serving(country), rules or synthetic_rules())


def unknown(reason: UnknownReason) -> ControlVerdict:
    return ControlVerdict(Control.UNKNOWN, reason=reason)


@pytest.mark.behaviour
@pytest.mark.parametrize(
    ("ip", "country", "expected"),
    [
        pytest.param(STATE_AR, "AR", ControlVerdict(Control.STATE, "AR"), id="state-before-local"),
        pytest.param(STATE_AR, "CL", ControlVerdict(Control.STATE, "AR"), id="another-state"),
        pytest.param(STATE_AR, None, ControlVerdict(Control.STATE, "AR"), id="state-any-country"),
        pytest.param(GLOBAL_US, "US", ControlVerdict(Control.GLOBAL), id="global-before-local"),
        pytest.param(GLOBAL_US, None, ControlVerdict(Control.GLOBAL), id="global-any-country"),
        pytest.param(UNLISTED_AR, "AR", ControlVerdict(Control.LOCAL), id="local"),
        pytest.param(
            UNLISTED_AR, "CL", ControlVerdict(Control.FOREIGN_NOT_CLASSIFIED), id="foreign"
        ),
        pytest.param(
            UNLISTED_AR, None, unknown(UnknownReason.SITE_COUNTRY_UNKNOWN), id="no-site-country"
        ),
        pytest.param(
            NO_COUNTRY,
            "AR",
            unknown(UnknownReason.REGISTRATION_COUNTRY_UNKNOWN),
            id="organization-without-country",
        ),
        pytest.param(
            NO_ORGANIZATION,
            "AR",
            unknown(UnknownReason.REGISTRATION_COUNTRY_UNKNOWN),
            id="as-without-organization",
        ),
        pytest.param(
            GLOBAL_AND_AR, "AR", unknown(UnknownReason.ORIGIN_ASES_DIFFER), id="origins-differ"
        ),
        pytest.param(UNCOVERED, "AR", unknown(UnknownReason.NO_PREFIX), id="no-prefix"),
        pytest.param(None, "AR", unknown(UnknownReason.NO_ADDRESS), id="no-address"),
    ],
)
def test_control_of_one_request(
    tmp_path: Path, ip: str | None, country: str | None, expected: ControlVerdict
) -> None:
    (share,) = classify(tmp_path, [har_entry(ip)], country).shares
    assert share.verdict == expected
    assert (share.traffic.requests, share.traffic.request_share) == (1, 1.0)


@pytest.mark.behaviour
@pytest.mark.parametrize(
    ("country", "expected"),
    [
        ("CL", ControlVerdict(Control.REGIONAL)),
        ("AR", ControlVerdict(Control.LOCAL)),
        (None, unknown(UnknownReason.SITE_COUNTRY_UNKNOWN)),
    ],
)
def test_regional_needs_a_list_entry_and_a_foreign_registration(
    tmp_path: Path, country: str | None, expected: ControlVerdict
) -> None:
    rules = synthetic_rules(REGIONAL)
    (share,) = classify(tmp_path, [har_entry(UNLISTED_AR)], country, rules).shares
    assert share.verdict == expected


@pytest.mark.behaviour
def test_several_origins_under_the_same_control_keep_it(tmp_path: Path) -> None:
    rules = synthetic_rules(CDN.replace("[64496]", "[64496, 64500]"))
    (share,) = classify(tmp_path, [har_entry(GLOBAL_AND_AR)], "AR", rules).shares
    assert share.verdict == ControlVerdict(Control.GLOBAL)
    assert [system.asn for system in share.ases] == [64496, 64500]


@pytest.mark.behaviour
def test_a_registration_outside_the_iso_codes_is_unknown() -> None:
    organization = Organization("EX-1", "Example", "EU")
    system = control_of_as(
        AutonomousSystem(64500, None), organization, serving("AR"), synthetic_rules()
    )
    assert system.verdict == unknown(UnknownReason.REGISTRATION_COUNTRY_UNKNOWN)
    assert system.registration_country is None


@pytest.mark.behaviour
def test_records_say_what_the_category_rests_on(tmp_path: Path) -> None:
    report = classify(tmp_path, [har_entry(STATE_AR), har_entry(UNLISTED_AR, 50)], "AR")
    state, local = report.host_records("www.site.test")
    assert state == {
        "control": "state",
        "state": "AR",
        "unknown_reason": None,
        "requests": 1,
        "transfer_bytes": 100,
        "ases": [
            {
                "asn": 64497,
                "name": "Example State Network",
                "control": "state",
                "registration_country": "AR",
                "list_entry": "exstate",
                "list_source": "https://exstate.test/law",
                "list_checked": "2026-12-17",
            }
        ],
    }
    assert local["control"] == "local"
    assert local["ases"] == [
        {
            "asn": 64500,
            "name": "Example Hosting S.A.",
            "control": "local",
            "registration_country": "AR",
            "list_entry": None,
            "list_source": None,
            "list_checked": None,
        }
    ]
    assert report.host_records("failed.site.test") == []
    assert report.site_record() == {"country": "AR", "source": "option", "tld": "test"}


@pytest.mark.behaviour
def test_without_a_state_entry_a_state_network_looks_local(tmp_path: Path) -> None:
    (share,) = classify(tmp_path, [har_entry(STATE_AR)], "AR", synthetic_rules(CDN)).shares
    assert share.verdict == ControlVerdict(Control.LOCAL)
    (listed,) = classify(tmp_path, [har_entry(STATE_AR)], "AR", synthetic_rules(STATE)).shares
    assert listed.verdict == ControlVerdict(Control.STATE, "AR")


@pytest.mark.behaviour
@pytest.mark.parametrize(
    ("host", "chosen", "expected"),
    [
        ("www.argentina.gob.ar", None, ("AR", CountrySource.CCTLD, "ar")),
        ("WWW.SITE.AR.", None, ("AR", CountrySource.CCTLD, "ar")),
        ("www.gov.uk", None, ("GB", CountrySource.CCTLD, "uk")),
        ("www.example.com", None, (None, CountrySource.NOT_A_CCTLD, "com")),
        ("192.0.2.1", None, (None, CountrySource.NOT_A_CCTLD, "1")),
        (None, None, (None, CountrySource.NOT_A_CCTLD, None)),
        ("www.site.zz", None, (None, CountrySource.NOT_A_CCTLD, "zz")),
        ("www.gov.co", "CO", ("CO", CountrySource.OPTION, "co")),
        ("www.site.ar", "CL", ("CL", CountrySource.OPTION, "ar")),
    ],
)
def test_site_country(
    host: str | None, chosen: str | None, expected: tuple[str | None, CountrySource, str | None]
) -> None:
    assert site_country(host, load_rules(), chosen=chosen) == SiteCountry(*expected)


@pytest.mark.behaviour
@pytest.mark.parametrize("tld", ["io", "ai", "co", "tv", "me", "eu", "ac"])
def test_generic_country_code_domains_do_not_tell_the_country(tld: str) -> None:
    found = site_country(f"www.site.{tld}", load_rules())
    assert found == SiteCountry(None, CountrySource.GENERIC_CCTLD, tld)


@pytest.mark.behaviour
def test_parse_country() -> None:
    rules = load_rules()
    assert parse_country(" ar ", rules) == "AR"
    with pytest.raises(ValueError, match="did you mean GB"):
        parse_country("uk", rules)
    with pytest.raises(ValueError, match="'Argentina' is not a two-letter"):
        parse_country("Argentina", rules)


@pytest.mark.math
@pytest.mark.parametrize("seed", range(5))
def test_control_shares_match_exact_fractions(tmp_path: Path, seed: int) -> None:
    generator = random.Random(seed)
    expected_row = {
        GLOBAL_US: ("global", None),
        STATE_AR: ("state", None),
        UNLISTED_AR: ("local", None),
        NO_COUNTRY: ("unknown", "registration_country_unknown"),
        GLOBAL_AND_AR: ("unknown", "origin_ases_differ"),
        UNCOVERED: ("unknown", "no_prefix"),
        None: ("unknown", "no_address"),
    }
    sample = [
        (generator.choice(list(expected_row)), generator.randrange(1, 10**6)) for _ in range(300)
    ]
    requests: dict[tuple[str, str | None], int] = defaultdict(int)
    sizes: dict[tuple[str, str | None], int] = defaultdict(int)
    for ip, size in sample:
        requests[expected_row[ip]] += 1
        sizes[expected_row[ip]] += size
    total = sum(size for _, size in sample)
    records = classify(
        tmp_path,
        [har_entry(ip, size, f"h{i % 7}.site.test") for i, (ip, size) in enumerate(sample)],
        "AR",
    ).to_records()
    found = {(record["control"], record["unknown_reason"]): record for record in records}
    assert len(records) == len(found)
    assert found.keys() == requests.keys()
    for key, record in found.items():
        assert (record["requests"], record["transfer_bytes"]) == (requests[key], sizes[key])
        assert record["request_share"] == pytest.approx(float(Fraction(requests[key], 300)))
        assert record["byte_share"] == pytest.approx(float(Fraction(sizes[key], total)))

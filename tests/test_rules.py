import hashlib
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from rules_data import BASE, CDN, CLOUD, STATE, synthetic_rules

import hartography
from hartography.rules import ListedControl, RulesError, load_rules, parse_rules


@pytest.mark.behaviour
def test_the_shipped_rules_are_complete() -> None:
    rules = load_rules()
    networks = set(rules.networks.values())
    assert len(rules.country_codes) == 249
    for network in networks:
        assert urlsplit(network.control_source).scheme == "https"
        assert date(2026, 12, 17) <= network.checked
        assert set(network.provider_kinds) <= {"cdn", "cloud"}
    assert {network.control for network in networks} == {ListedControl.STATE, ListedControl.GLOBAL}
    assert rules.networks[52361].name == "ARSAT"
    assert (rules.networks[52361].control, rules.networks[52361].country) == ("state", "AR")
    assert rules.networks[13335].provider_kinds == ("cdn",)


@pytest.mark.behaviour
def test_the_record_identifies_the_file() -> None:
    path = Path(hartography.__file__).parent / "networks.toml"
    assert load_rules().to_record() == {
        "file": "networks.toml",
        "version": load_rules().version,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    }


@pytest.mark.behaviour
@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("excdn.test", True),
        ("a.b.excdn.test", True),
        ("a.excdn.test.", True),
        ("notexcdn.test", False),
        ("excdn.test.other.test", False),
    ],
)
def test_suffixes_match_at_a_label_boundary(name: str, expected: bool) -> None:
    (rule,) = synthetic_rules(CDN).suffixes
    assert rule.matches(name) is expected


@pytest.mark.behaviour
@pytest.mark.parametrize(
    ("name", "value", "expected"),
    [
        ("Server", "ExCloud storage/2", True),
        ("server", "ExCloud", False),
        ("server", "my ExCloud storage", False),
        ("via", "ExCloud storage", False),
    ],
)
def test_headers_match_name_prefix_and_text(name: str, value: str, expected: bool) -> None:
    (rule,) = synthetic_rules(CLOUD).headers
    assert rule.matches(name, value) is expected


@pytest.mark.behaviour
@pytest.mark.parametrize(
    ("text", "message"),
    [
        (BASE.replace("schema = 1", "schema = 2") + CDN, "unsupported rules schema: 2"),
        (BASE + CDN + CDN, "excdn is listed twice"),
        (BASE + CDN + STATE.replace("64497", "64496"), "AS64496 is listed twice"),
        (BASE + STATE.replace('country = "AR"', ""), "needs the country"),
        (BASE + STATE.replace('"AR"', '"XX"'), "needs the country"),
        (BASE + STATE.replace('"state"', '"global"'), "only a state network has a country"),
        (BASE + STATE.replace('"state"', '"local"'), "exstate: 'local' is not a valid"),
        (BASE + CDN.replace('provider_kinds = ["cdn"]', ""), "but no provider_kinds"),
        (BASE + CDN.replace("control_source", "note"), "lacks the field 'control_source'"),
        (
            BASE + CDN.replace('source = "https://excdn.test/headers"', ""),
            "headers without a source",
        ),
    ],
)
def test_inconsistent_rules_are_rejected(text: str, message: str) -> None:
    with pytest.raises(RulesError, match=message):
        parse_rules(text.encode())

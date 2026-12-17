"""Read the list of known networks: who runs each AS, who controls it, and how to spot it."""

import hashlib
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from importlib.resources import files
from typing import Any

RULES_FILE = "networks.toml"
RULES_SCHEMA = 1


class RulesError(ValueError):
    """The rules file contradicts itself or lacks a field."""


class ListedControl(StrEnum):
    """Control categories that a network can be given in the rules file."""

    STATE = "state"
    GLOBAL = "global"
    REGIONAL = "regional"


@dataclass(frozen=True)
class ListedNetwork:
    """One organization of the rules file.

    Attributes
    ----------
    network_id : str
        Short identifier, such as ``"cloudflare"``.
    name : str
        Name to show.
    asns : tuple of int
        AS numbers that the organization runs.
    control : ListedControl
        Who controls it.
    country : str or None
        The state that controls it, for ``STATE``; otherwise ``None``.
    control_source : str
        Public URL that supports ``control``.
    checked : date
        Day on which the sources were read.
    provider_kinds : tuple of str
        What it sells, ``"cdn"`` or ``"cloud"``; empty if it is not listed as a provider.
    """

    network_id: str
    name: str
    asns: tuple[int, ...]
    control: ListedControl
    country: str | None
    control_source: str
    checked: date
    provider_kinds: tuple[str, ...]


@dataclass(frozen=True)
class SuffixRule:
    """A domain whose names point to a provider.

    Attributes
    ----------
    suffix : str
        The domain; it matches itself and every name below it.
    provider : ListedNetwork
        The provider the name suggests.
    service : str or None
        The provider's product, such as ``"CloudFront"``, or ``None`` if the domain names none.
    """

    suffix: str
    provider: ListedNetwork
    service: str | None

    def matches(self, name: str) -> bool:
        """Tell whether a host name is the domain or is below it.

        Parameters
        ----------
        name : str
            A host name in lower case.

        Returns
        -------
        bool
            True on a match at a label boundary.
        """
        return f".{name.rstrip('.')}".endswith(f".{self.suffix}")


@dataclass(frozen=True)
class HeaderRule:
    """A response header that a provider adds.

    Attributes
    ----------
    header : str
        Header name in lower case.
    prefix : str
        Start that the value must have; empty for any value.
    contains : str
        Text that the value must contain; empty for any value.
    provider : ListedNetwork
        The provider the header suggests.
    service : str or None
        The provider's product, or ``None`` if the header names none.
    """

    header: str
    prefix: str
    contains: str
    provider: ListedNetwork
    service: str | None

    def matches(self, name: str, value: str) -> bool:
        """Tell whether a response header satisfies the rule.

        Parameters
        ----------
        name : str
            Header name, in any case.
        value : str
            Header value.

        Returns
        -------
        bool
            True when the name, the prefix and the text all match.
        """
        return (
            name.lower() == self.header
            and value.startswith(self.prefix)
            and (self.contains in value)
        )


@dataclass(frozen=True)
class Rules:
    """The parsed rules file.

    Attributes
    ----------
    version : str
        Version of the file: the day of its last change.
    sha256 : str
        SHA-256 digest of the file.
    networks : Mapping of int to ListedNetwork
        Listed organization of each AS number.
    suffixes : tuple of SuffixRule
        Host name rules.
    headers : tuple of HeaderRule
        Response header rules.
    country_codes : frozenset of str
        ISO 3166-1 alpha-2 codes.
    generic_cctlds : frozenset of str
        Country-code domains that say nothing about the country, without the dot.
    cctld_exceptions : Mapping of str to str
        Country of the country-code domains that differ from the ISO code.
    """

    version: str
    sha256: str
    networks: Mapping[int, ListedNetwork]
    suffixes: tuple[SuffixRule, ...]
    headers: tuple[HeaderRule, ...]
    country_codes: frozenset[str]
    generic_cctlds: frozenset[str]
    cctld_exceptions: Mapping[str, str]

    def to_record(self) -> dict[str, str]:
        """Identify the rules, so that a classification can be repeated.

        Returns
        -------
        dict
            ``file``, ``version`` and ``sha256``.
        """
        return {"file": RULES_FILE, "version": self.version, "sha256": self.sha256}


def load_rules() -> Rules:
    """Read the rules file that ships inside the package.

    Returns
    -------
    Rules
        The parsed rules.
    """
    return parse_rules(files("hartography").joinpath(RULES_FILE).read_bytes())


def parse_rules(data: bytes) -> Rules:
    """Parse and check a rules file.

    Parameters
    ----------
    data : bytes
        The file, TOML in UTF-8.

    Returns
    -------
    Rules
        The parsed rules.

    Raises
    ------
    RulesError
        If the file has another schema, lacks a field, lists an AS number or an identifier twice,
        or gives a state network no country.
    """
    try:
        document = tomllib.loads(data.decode("utf-8"))
        if document["schema"] != RULES_SCHEMA:
            raise RulesError(f"unsupported rules schema: {document['schema']}")
        countries = document["countries"]
        country_codes = frozenset(countries["iso_codes"])
        networks: dict[int, ListedNetwork] = {}
        identifiers: set[str] = set()
        suffixes: list[SuffixRule] = []
        headers: list[HeaderRule] = []
        for record in document["networks"]:
            network = _parse_network(record, country_codes)
            if network.network_id in identifiers:
                raise RulesError(f"{network.network_id} is listed twice")
            identifiers.add(network.network_id)
            for asn in network.asns:
                if asn in networks:
                    raise RulesError(f"AS{asn} is listed twice")
                networks[asn] = network
            suffixes += [
                SuffixRule(rule["suffix"], network, rule.get("service"))
                for rule in _sourced(record, "host_suffixes", network)
            ]
            headers += [
                HeaderRule(
                    header=rule["name"],
                    prefix=rule.get("prefix", ""),
                    contains=rule.get("contains", ""),
                    provider=network,
                    service=rule.get("service"),
                )
                for rule in _sourced(record, "headers", network)
            ]
        return Rules(
            version=document["version"],
            sha256=hashlib.sha256(data).hexdigest(),
            networks=networks,
            suffixes=tuple(suffixes),
            headers=tuple(headers),
            country_codes=country_codes,
            generic_cctlds=frozenset(
                countries["generic_cctlds"] + countries["other_generic_cctlds"]
            ),
            cctld_exceptions=countries["cctld_exceptions"],
        )
    except KeyError as error:
        raise RulesError(f"the rules file lacks the field {error}") from error


def _parse_network(record: Mapping[str, Any], country_codes: frozenset[str]) -> ListedNetwork:
    """Parse one ``networks`` table.

    Parameters
    ----------
    record : Mapping
        The table.
    country_codes : frozenset of str
        Valid countries.

    Returns
    -------
    ListedNetwork
        The organization.

    Raises
    ------
    RulesError
        If the category is unknown, or the country is missing, invalid or out of place.
    """
    try:
        control = ListedControl(record["control"])
    except ValueError as error:
        raise RulesError(f"{record['id']}: {error}") from error
    country = record.get("country")
    if control is ListedControl.STATE and country not in country_codes:
        raise RulesError(f"{record['id']}: a state network needs the country of its state")
    if control is not ListedControl.STATE and country is not None:
        raise RulesError(f"{record['id']}: only a state network has a country")
    return ListedNetwork(
        network_id=record["id"],
        name=record["name"],
        asns=tuple(record["asns"]),
        control=control,
        country=country,
        control_source=record["control_source"],
        checked=record["checked"],
        provider_kinds=tuple(record.get("provider_kinds", ())),
    )


def _sourced(record: Mapping[str, Any], key: str, network: ListedNetwork) -> list[dict[str, Any]]:
    """Return the host name or header rules of a network.

    Parameters
    ----------
    record : Mapping
        The ``networks`` table.
    key : str
        ``"host_suffixes"`` or ``"headers"``.
    network : ListedNetwork
        The network of the table.

    Returns
    -------
    list of dict
        The rules.

    Raises
    ------
    RulesError
        If a rule has no source, or the network is not a provider.
    """
    rules: list[dict[str, Any]] = record.get(key, [])
    if rules and not network.provider_kinds:
        raise RulesError(f"{network.network_id} has {key} but no provider_kinds")
    if not all(rule.get("source") for rule in rules):
        raise RulesError(f"{network.network_id} has {key} without a source")
    return rules

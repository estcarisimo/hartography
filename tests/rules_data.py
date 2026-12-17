"""Synthetic rules for the networks in ``routing_data``."""

from hartography.rules import Rules, parse_rules

BASE = """
schema = 1
version = "test"

[countries]
iso_codes = ["AR", "CL", "CO", "GB", "IO", "US"]
generic_cctlds = ["co", "io", "eu"]
other_generic_cctlds = []

[countries.cctld_exceptions]
uk = "GB"
"""
CDN = """
[[networks]]
id = "excdn"
name = "Example CDN"
asns = [64496]
control = "global"
control_source = "https://excdn.test/map"
checked = 2026-12-17
provider_kinds = ["cdn"]

[[networks.host_suffixes]]
suffix = "excdn.test"
service = "Edge"
source = "https://excdn.test/names"

[[networks.headers]]
name = "x-excdn"
source = "https://excdn.test/headers"
"""
CLOUD = """
[[networks]]
id = "excloud"
name = "Example Cloud"
asns = [64510, 64511]
control = "global"
control_source = "https://excloud.test/map"
checked = 2026-12-17
provider_kinds = ["cdn", "cloud"]

[[networks.host_suffixes]]
suffix = "excloud.test"
source = "https://excloud.test/names"

[[networks.headers]]
name = "server"
prefix = "ExCloud"
contains = "storage"
service = "Storage"
source = "https://excloud.test/headers"
"""
STATE = """
[[networks]]
id = "exstate"
name = "Example State Network"
asns = [64497]
control = "state"
country = "AR"
control_source = "https://exstate.test/law"
checked = 2026-12-17
"""
REGIONAL = """
[[networks]]
id = "exregional"
name = "Example Regional"
asns = [64500]
control = "regional"
control_source = "https://exregional.test/map"
checked = 2026-12-17
"""


def synthetic_rules(*networks: str) -> Rules:
    """Parse rules with the given networks, or with a CDN, a cloud and a state network."""
    return parse_rules((BASE + "".join(networks or (CDN, CLOUD, STATE))).encode())

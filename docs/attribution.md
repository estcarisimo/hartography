# AS numbers and organizations

Each address that answered a request, as Chromium recorded it in the HAR, is matched to its
longest covering prefix with [originet](https://estcarisimo.github.io/originet/) and CAIDA's
prefix-to-AS snapshots. Each AS number is then mapped to an organization with CAIDA's AS2Org.
Addresses are looked up locally and are not sent anywhere. The [DNS lookups](dns.md) play no part
in the attribution.

## The rule

Requests and bytes are attributed **per request, by the address that answered it**. A host served
from several ASes is split among them and has no "main" organization. The host table shows the
first one and how many more there are (`+1`). Every request that got a response counts in exactly
one row of the organization table, so the shares add up to 100 % (before rounding):

| `attribution` in the summary | When | Row in the table |
| --- | --- | --- |
| `organization` | All origin ASes of the prefix belong to one organization | Its name |
| `multiple_organizations` | The origin ASes belong to different organizations | All the names, joined with `/` |
| `unknown_organization` | AS2Org names no organization for some origin AS | Its AS numbers, such as `AS64501 (unknown organization)`. Each set of origin ASes has its own row |
| `no_prefix` | No prefix in the snapshot covers the address | `unknown (no covering prefix)` |
| `no_address` | The HAR has no server address for the request | `unknown (no server address)` |

A prefix that several ASes announce keeps CAIDA's notation (`64498_64499`, or `64496,64497` for an
AS set). CAIDA does not rank those ASes, so Hartography does not pick one. Organizations are told
apart by their AS2Org identifier, not by name: two that share a name stay in separate rows and
show the identifier.

An error response counts like any other. A 404 or a 503 came from a server, so its address, AS and
organization are in the tables.

## Where the address comes from

The address is `serverIPAddress` in the HAR. Playwright writes it only when a request finishes. If a
response was cut, aborted or still open when the capture ended, Hartography reads the address with
Playwright's `response.server_addr()` and adds it to the HAR. Both values come from the same Chromium
event for the same response.

A request that got no response has no address: the name did not resolve, the connection was refused or
reset, the TLS handshake failed, or something blocked the request. It counts as failed and is in no
share. If Chromium reported no address for a host, a separate table shows the ASes of the addresses
that Hartography found by itself:

| Column | Whose address |
| --- | --- |
| `AS BY DNS` | The A and AAAA answers of [every resolver](dns.md) |
| `AS BY TLS PROBE` | The server of [Hartography's own TLS handshake](tls.md) |

They say where the host probably is, not who answered Chromium. They are in no share.

## Country and names

`REGISTERED IN` (`registration_country` in the summary) is the country that AS2Org gives for the
organization, from its registration or inferred by CAIDA from its address. **It is not where the
servers are.** A `?` means that AS2Org has no country for it. AS names also come from AS2Org, which
has none for LACNIC.

## Snapshots and the cache

Snapshots are downloaded once (about 10 MB), before the page is loaded, and then read from the
[cache directory](options.md#capture-options). After six hours the lists of available snapshots are
checked again:

- **CAIDA cannot be reached and there is cached data**: the newest cached snapshots are used. A
  warning says so, the `Routing:` line too, and `update_check` in the summary is `failed` (`ok`
  after a normal check, `skipped` with `--routing-offline`). The snapshots' dates are recorded as
  always.
- **There is no usable data at all**: the command exits with code 1 without loading the page.
  `--no-routing` captures without it.

## Gaps in AS2Org

Some AS2Org releases lack a whole registry: those of July and August 2026 have no organization for
any LACNIC AS number. Those ASes are shown by their number. Hartography warns when a release has none for at least half of a registry's
AS numbers and records it under `incomplete_registries`.

CAIDA has published AS2Org in the format Hartography reads every month since September 2024, and less
often before, with no release between January 2016 and July 2020. With `--routing-date`, Hartography
warns when the newest release on or before that day is more than 120 days older than the day.

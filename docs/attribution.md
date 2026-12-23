# AS numbers and organizations

Each address that answered a request, as Chromium recorded it in the HAR, is matched to its
longest covering prefix with [originet](https://estcarisimo.github.io/originet/) and CAIDA's
prefix-to-AS snapshots. Each AS number is then mapped to an organization with CAIDA's AS2Org, or
with [Borges](#borges-instead-of-as2org) if you ask for it.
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
| `unknown_organization` | The chosen dataset names no organization for some origin AS | Its AS numbers, such as `AS64501 (unknown organization)`. Each set of origin ASes has its own row |
| `no_prefix` | No prefix in the snapshot covers the address | `unknown (no covering prefix)` |
| `no_address` | The HAR has no server address for the request | `unknown (no server address)` |

A prefix that several ASes announce keeps CAIDA's notation (`64498_64499`, or `64496,64497` for an
AS set). CAIDA does not rank those ASes, so Hartography does not pick one. Organizations are told
apart by their identifier in the dataset, not by name: two that share a name stay in separate rows
and show the identifier.

An error response counts like any other. A 404 or a 503 came from a server, so its address, AS and
organization are in the tables.

## Where the address comes from

The address is `serverIPAddress` in the HAR. Playwright writes it only when a request finishes. If a
response was cut, aborted or still open when the capture ended, Hartography reads the address with
Playwright's `response.server_addr()` and adds it to the HAR. Both values come from the same Chromium
event for the same response.

A request that got no response has no address: the name did not resolve, the connection was refused or
reset, the TLS handshake failed, or something blocked the request. It counts as failed and is in no
share. If Chromium reported no address for a host and Hartography found one by itself, a separate
table shows its AS:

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

## Borges instead of AS2Org

One company can register its ASes under several organizations. AS2Org keeps those organizations
apart. [Borges](https://github.com/NU-AquaLab/borges) starts from AS2Org and PeeringDB, and merges
the organizations that it infers to be one company from PeeringDB text, website redirects and shared
favicons. `--org-source borges` shares requests and bytes out by its organizations:

```bash
hartography capture example.com -o out --org-source borges
```

**Borges can merge unrelated companies.** Hartography downloads the
[archive of its runs](https://huggingface.co/datasets/estcarisimo/borges). The authors publish that
archive as an example of what the tool produces. They do not correct it by hand or keep it current.
Hartography does not run Borges or correct its output, so the organizations are only as good and as
recent as the published run. In the run of December 2026, Google's AS15169 and Meta's AS32934 belong
to one organization, named `WhatsApp`. AS2Org is therefore the default.

What changes with Borges:

- **Organizations.** The name is the one that Borges chose. The other names it merged are printed
  below the organization table, as in `Borges merges into Cloudflare, Inc.: Cloudflare London, LLC`,
  and are in `other_names` in the summary.
- **`REGISTERED IN` is always `?`.** Borges gives no country.
- **AS names and [control](providers-and-control.md#control) stay the same.** They describe who
  registered each AS, so they come from AS2Org, which is downloaded too.
- **Neither dataset fills the gaps of the other.** An AS that Borges lacks has an unknown
  organization, even if AS2Org names one. An AS that Borges lists in two organizations, or in one
  without a name, is unknown too, with a warning. The run of September 2025 has 829 organizations
  without a name.

The `Routing:` line, the report and [`routing`](output.md#hostsummaryjson) in the summary name the
dataset behind the organizations and its date, which for Borges is the day of the run. If Borges
cannot be loaded, the command fails and does not use AS2Org instead.

## Snapshots and the cache

Snapshots are downloaded once (about 10 MB, and 5 MB more for Borges), before the page is loaded, and
then read from the [cache directory](options.md#capture-options). After six hours the lists of
available snapshots are checked again:

- **The publisher cannot be reached and there is cached data**: the newest cached snapshots are used. A
  warning says so, the `Routing:` line too, and `update_check` in the summary is `failed` (`ok`
  after a normal check, `skipped` with `--routing-offline`). The snapshots' dates are recorded as
  always.
- **There is no usable data at all**: the command exits with code 1 without loading the page.
  `--no-routing` captures without it.

The files of Borges are checked against the digests that Hugging Face lists for them. A cached file
that does not match is downloaded again. If the newest run cannot be downloaded or read, Hartography
uses the newest intact run in the cache, with a warning and `update_check` as `failed`. If there is
none, it fails. CAIDA publishes no current checksums.

## Gaps in AS2Org

Some AS2Org releases lack a whole registry: those of July and August 2026 have no organization for
any LACNIC AS number. Those ASes are shown by their number. Hartography warns when a release has
none for at least half of a registry's AS numbers and records it under `incomplete_registries`.
With Borges, the gap affects only [control](providers-and-control.md#control), which can be unknown.

CAIDA has published AS2Org in the format Hartography reads every month since September 2024, and less
often before, with no release between January 2016 and July 2020. With `--routing-date`, Hartography
warns when the newest release on or before that day is more than 120 days older than the day. It does
the same with Borges, whose archive has two runs: 29 September 2025 and 18 December 2026.

## Terms and citations

The data is downloaded at run time and is not part of the repository, the package or the container
image.

| Data | Terms | Cite |
| --- | --- | --- |
| CAIDA prefix-to-AS and AS2Org | [CAIDA's agreement for public datasets](https://www.caida.org/about/legal/aua/public_aua/): use, not redistribution | The datasets, as the [README](https://github.com/estcarisimo/hartography#-acknowledgments) lists them |
| Borges | [Its terms](https://huggingface.co/datasets/estcarisimo/borges/blob/main/LICENSE.md): the groups are under CC BY 4.0. The names and identifiers in them stay under the terms of CAIDA and [PeeringDB](https://www.peeringdb.com/aup) | The paper below, and CAIDA's AS2Org |

> Carlos Selmo, Esteban Carisimo, Fabián E. Bustamante and J. Ignacio Alvarez-Hamelin. *Learning
> AS-to-Organization Mappings with Borges*. ACM Internet Measurement Conference (IMC) 2025.
> [doi:10.1145/3730567.3732918](https://doi.org/10.1145/3730567.3732918)

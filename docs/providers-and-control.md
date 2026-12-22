# CDN, cloud provider and network control

`hartography capture` answers two more questions about each request: which CDN or cloud served it,
and who controls the network behind it. Both answers rest on the
[AS of the address that answered](attribution.md) and on a list that ships with Hartography,
[`networks.toml`](https://github.com/estcarisimo/hartography/blob/main/src/hartography/networks.toml). What the list does not cover is reported as
unknown or not classified. With `--no-routing`, neither is computed.

## Providers

The address decides. A request belongs to a provider if every AS that originates the address's prefix
is listed for that provider. Other evidence can suggest a provider, but it never replaces the address:

| Evidence | Summary `kind` | What it shows |
| --- | --- | --- |
| AS of the server address | `origin_as` | Whose network answered |
| Name in the host's CNAME chain | `cname` | Where DNS pointed when it was looked up, after the page loaded |
| Host name in the URL | `host_name` | Whose domain the URL uses |
| Response header | `response_header` | Who handled the response at some point. An origin or an inner CDN can add it too |

For example, a response from a Cloudflare address with CloudFront's `x-amz-cf-id` header was served by
Cloudflare. The header suggests that Amazon is behind it.

Each request gets one `basis`:

| `basis` | When | `PROVIDER` in the table |
| --- | --- | --- |
| `address` | Every origin AS belongs to one listed provider | Its name |
| `multiple_providers` | The origin ASes belong to different listed providers | All the names, joined with `/` |
| `suggested_only` | The address has no listed provider, but other evidence names one | `unknown (suggested: …)` |
| `no_rule` | Nothing matches a rule | `unknown (no rule)` |
| `no_prefix` | Nothing matches, and no prefix covers the address | `unknown (no covering prefix)` |
| `no_address` | Nothing matches, and the HAR has no server address | `unknown (no server address)` |

If only some of the origin ASes of a prefix are listed, they count as a suggestion.

`ALSO SUGGESTED` shows conflicts: the providers that other evidence names although the address belongs
to someone else, with the number of requests. A conflict is not an error. It can mean a CDN in front
of another provider, a CDN that rents servers from another one, or a DNS answer that changed after the
page loaded. In the summary, `conflicting_requests` counts them, and also counts the requests without a
listed provider whose evidence names several.

`KIND` is what the provider sells, not the product that answered. Amazon, for example, announces
CloudFront and its cloud from the same AS. `service` in the evidence names the product when a name or a
header does.

A CDN server inside an Internet provider's network has that provider's address. It shows as
`unknown (suggested: …)` if a name or a header gives the CDN away, and as `unknown (no rule)` if not.

## Control

The categories say who controls a network, **not where its servers are**. They follow the taxonomies of
our [IMC 2024](https://doi.org/10.1145/3646547.3688447) and
[PAM 2026](https://doi.org/10.1007/978-3-032-18268-5_4) papers. The first one that applies is used:

| `control` | When | IMC 2024 | PAM 2026 |
| --- | --- | --- | --- |
| `state` | The list says that a government or a state-owned company runs it | Govt&SOE | Sovereign |
| `global` | The list says that it operates on several continents | 3P Global | Global |
| `local` | AS2Org says that it is registered in the country the site serves | 3P Local | Local |
| `regional` | It is registered elsewhere, and the list says that it stays within one continent | 3P Regional | |
| `foreign_not_classified` | It is registered elsewhere and is not on the list | | |
| `unknown` | The data does not say | | |

- A global network is `global` even in the country where it is registered.
- The table shows which state controls a `state` network, such as `state (AR)`. It can be another
  country's. The papers' category covers only the government that the site belongs to.
- One capture cannot show how many continents a network covers. Hartography therefore never calls a
  foreign network `regional` without evidence in the list. The list has no regional network yet.
- If the ASes that originate a prefix differ in control, the result is `unknown`. Other reasons, under
  `unknown_reason`, are no address, no covering prefix, and no known country for the site or for the
  registration.

**The list is incomplete.** A state-owned network that is missing from it shows as `local` or
`foreign, not classified`. Absence from the list is not proof of private ownership.

### The country of the site

`local` needs the country that the site serves. The `Country:` line and `site_country` in the summary
say which one was used and where it came from:

1. `--site-country`, a two-letter ISO code such as `AR`.
2. The country-code domain of the page after redirects: `.ar` is Argentina.

Domains such as `.com` name no country. Some country-code domains, such as `.io`, `.ai`, `.co` and
`.tv`, are used by sites of any country, so Hartography does not derive one from them. The list has the
domains that [Google treats as generic](https://developers.google.com/search/docs/specialty/international/managing-multi-regional-sites)
and ten more, such as `.to`, whose Wikipedia pages describe use by sites of other countries. For all of
them the country is unknown unless you set it:

```bash
hartography capture www.gov.co -o out --site-country CO
```

`state` and `global` do not depend on the country.

## The shares

Every request that got a response counts in one row of each table, so each table adds up to 100 %
(before rounding). The shares cover **all the resources of the page, third parties included**: fonts,
analytics and ads count too. The papers count first-party government content, so their figures and these
shares are not comparable.

## The list

Each entry has its AS numbers, its control category, a public source for that category and the day the
source was read. Each name or header rule has its own source, which is the provider's documentation if
it describes the rule. The `server` values of CDN77, bunny.net and Amazon S3 were seen in the responses
of the provider's own site, so their source is that site. The source for Imperva's `x-iinfo` is a
third-party reference. The holder of every AS was checked in
[RIPEstat](https://stat.ripe.net/) on the same day. The summary records the list's version and SHA-256
under `rules`.

The state networks are Argentine: ARSAT, ARCA, ANSES, the Agencia de Sistemas de Información of the
City of Buenos Aires, and ALTEC of the Province of Río Negro.

To add an entry, open its sources first, set `checked` to that day and change `version`. Leave out what
you cannot source.

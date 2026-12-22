# DNS lookups and resolvers

After the page has loaded, every host name in the HAR is looked up through four resolvers: the
system's (the first nameserver in `/etc/resolv.conf`; the others are its fallbacks and are not
used), Cloudflare (`1.1.1.1`), Google (`8.8.8.8`) and Quad9 (`9.9.9.9`).

> **Privacy:** this sends the host names of the page, and their parent domains, to those
> resolvers in unencrypted DNS queries. If the page or its hosts are not public, pass `--no-dns`,
> or `--dns-resolver system` to ask only your own resolver.

These answers describe DNS, **not who served the page**. `IPS`, `AS`, `ORGANIZATION` and the
organization shares come only from the addresses Chromium connected to. A lookup made seconds
later can return other addresses, and the two are kept apart in the tables and in the
[summary](output.md). If Chromium reported no address for a host, a
[separate table](attribution.md#where-the-address-comes-from) shows the ASes of these answers.

## The DNS table

| Column | What it shows |
| --- | --- |
| `DNS ZONE` | The zone that holds the name: the closest parent, or the name itself, with its own NS records |
| `NAMESERVERS` | The zone's authoritative nameservers: the first one, and how many more |
| `CNAME TO` | Where the host's CNAME chain ends; `-` if it has none |
| `A` | The IPv4 addresses: the first one and how many more, or why there is none |
| `SAME ADDRESSES` | `yes` if the resolvers that answered returned the same A and AAAA sets, `no` if not, `-` with fewer than two answers to compare |

All but `SAME ADDRESSES` show the first resolver's answers; the summary has every resolver's.
Different addresses are normal for a CDN, which answers by location or rotates its servers. They
can also mean that a resolver filters names: one that blocks advertising may answer `0.0.0.0` or
deny that the name exists, and then the zone it reports can be a parent such as `com`.

TTLs are what each resolver reported, which is usually the time left in its cache.

## Outcomes

Each lookup ends in one `outcome`, and no resolver stands in for another that failed:

| `outcome` | Meaning |
| --- | --- |
| `answer` | Records were returned |
| `no_data` | The name exists without records of that type. Some DNS operators also answer this for names that do not exist |
| `nxdomain` | The name, or the end of its CNAME chain, does not exist |
| `servfail` | The resolver could not complete the lookup |
| `timeout` | No reply within `--dns-timeout` |
| `error` | Anything else, such as a refusal or an unreachable network; `detail` says what |
| `not_queried` | Not asked, because the resolver had timed out 8 times in a row |

## Failures and limits

Each resolver gets each name and record type once, at most 20 queries per second and 8 at a time,
with no retries, so one lost packet counts as a timeout. A resolver that never replies is given
up on after 8 timeouts in a row, a little over twice `--dns-timeout` however many hosts the page
has. A warning says so, and the `DNS:` line counts the lookups that failed. Failed lookups do not
fail the capture.

If `/etc/resolv.conf` has no nameserver, the command exits with code 1 without loading the page,
unless `--dns-resolver` names others or `--no-dns` is given.

## In a container

The system's resolver is the one Docker configures: `127.0.0.11` on a user-defined network, or a
copy of the host's nameservers on the default one.

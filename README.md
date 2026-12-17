# 🗺️ Hartography

**Mapping the infrastructure behind the Web.**

Hartography brings a little more software engineering to the Internet measurement tools and
methodologies we used in our academic research. It started as a tool set: the building block we
ran for the investigations in our [IMC 2024](https://doi.org/10.1145/3646547.3688447) and
[PAM 2026](https://doi.org/10.1007/978-3-032-18268-5_4) papers. Now, with a little bit of
software engineering, it packages those years of research into a reusable, containerized toolkit
for understanding the infrastructure behind a web page.

The methodology builds on those two papers; the code is a rewrite. The numbers published in the
papers came from the original tools, not from this package.

[![CI](https://github.com/estcarisimo/hartography/actions/workflows/ci.yml/badge.svg)](https://github.com/estcarisimo/hartography/actions/workflows/ci.yml)
[![Python 3.12+](https://img.shields.io/badge/python-3.12+-blue.svg)](https://www.python.org/downloads/)
[![Playwright 1.66](https://img.shields.io/badge/playwright-1.66-2EAD33.svg)](https://playwright.dev/python/)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

> **Status: pre-alpha.** Capture works: the HAR, the server IP of every request with its
> AS number and organization, the DNS records of every host, and the TLS certificate of every
> HTTPS host, checked with a handshake of our own. The report is not implemented yet; see
> [CHANGELOG.md](CHANGELOG.md).

## ✨ Features

- 📼 **HAR Capture**: `hartography capture` loads a page in headless Chromium and writes its HAR
  with the server IP address of every request and the TLS details of every HTTPS response.
  Bodies are left out; their sizes are kept.
- 🧼 **Sanitized by Default**: cookies, `Authorization` headers and submitted form fields are
  removed before the HAR is saved.
- 🧾 **Per-Host Summary**: requests, failed requests, bytes, server IPs, TLS protocol (a TLS
  version, or QUIC for HTTP/3) and certificate issuer per host, as a table on the terminal and
  as JSON next to the HAR. Requests that never got a response count as failed only.
- 🏢 **Organizations**: the AS number and organization behind every server IP, and the share of
  requests and bytes each organization served, from CAIDA's prefix-to-AS and AS2Org datasets.
  The summary names the snapshots used.
- 🧭 **DNS from Several Resolvers**: the CNAME chain, addresses, TTLs and authoritative
  nameservers of every host, as seen by the system's resolver, Cloudflare, Google and Quad9,
  and whether they agree.
- 🔐 **TLS Checks of Our Own**: after the page has loaded, a separate handshake with every HTTPS
  server says whether its certificate is valid or why not, when it expires, which CA issued it,
  and whether the server accepts TLS 1.2 and 1.3. It is kept apart from what Chromium saw.
- 🛡️ **Safe Re-runs**: a failed capture writes no HAR and leaves an earlier capture of the
  same host as it was, even with `--force`.
- 🐳 **Container with Chromium**: built on the official Playwright for Python image, with the
  browser version tied to the Playwright version, running as a non-root user.
- 🧱 **Chromium Sandbox On**: pages load inside Chromium's own sandbox, in the container too; if
  the sandbox cannot start, the capture fails instead of running without it.
- 🩺 **Doctor Command**: `hartography doctor` launches headless Chromium and prints its version
  and executable, so a new host can be checked in one command.
- 🔒 **No Telemetry**: Hartography adds no telemetry of its own. It loads the page you ask for and
  whatever that page itself requests, and downloads public routing data from CAIDA; addresses
  are looked up locally and are not sent anywhere. It does send the page's **host names** to
  public DNS resolvers, unless you pass `--no-dns` (see [DNS](#dns)), and opens a few **extra TLS
  connections** to the page's own servers, unless you pass `--no-tls-probe` (see
  [TLS Probes](#tls-probes)).

## 🚀 Quick Start

### Installation

Using [uv](https://docs.astral.sh/uv/) (recommended):

```bash
# Install uv if you haven't already
curl -LsSf https://astral.sh/uv/install.sh | sh

# Clone and install
git clone https://github.com/estcarisimo/hartography.git
cd hartography
uv sync --locked

# Download the Chromium build that matches the Playwright version
uv run playwright install chromium
```

Traditional pip installation:

```bash
git clone https://github.com/estcarisimo/hartography.git
cd hartography
pip install -e .
playwright install chromium
```

> **Note:** the package is not on PyPI. Install it from a clone, as shown above, or use the
> container image.

### System Requirements

- Python 3.12 or higher
- The libraries Chromium needs. On a fresh Linux host, Playwright can install them:

  ```bash
  # Ubuntu/Debian
  uv run playwright install --with-deps chromium
  ```

- A non-root user that may create user namespaces, for Chromium's sandbox; Ubuntu 23.10 and
  later need one more step (see [Chromium Sandbox](#chromium-sandbox)).
- Or only Docker, if you use the container image (see [Docker Usage](#-docker-usage)).

## 📖 Usage

### Basic Usage

```bash
# Capture a page: writes example.com.har and example.com.summary.json in ./out
uv run hartography capture example.com -o out

# A full URL works too; a bare host name gets https://
uv run hartography capture https://www.example.com/path -o out
```

### Capture Options

```bash
# Keep recording for 5 s after the load event, wait up to 60 s for it
uv run hartography capture https://www.example.com/ -o out --settle 5 --timeout 60

# Overwrite an earlier capture of the same host
uv run hartography capture example.com -o out --force

# Do not look up AS numbers and organizations; nothing is downloaded from CAIDA
uv run hartography capture example.com -o out --force --no-routing

# Use CAIDA's newest snapshots on or before a day
uv run hartography capture example.com -o out --force --routing-date 2026-11-30

# Use only routing data that an earlier run downloaded
uv run hartography capture example.com -o out --force --routing-offline

# Do not send the page's host names to any DNS resolver
uv run hartography capture example.com -o out --force --no-dns

# Ask only the system's resolver, or choose others by name or IP address
uv run hartography capture example.com -o out --force --dns-resolver system
uv run hartography capture example.com -o out --force --dns-resolver quad9 --dns-resolver 1.0.0.1

# Do not open extra TLS connections to the page's servers
uv run hartography capture example.com -o out --force --no-tls-probe

# Wait longer for servers that are slow to answer the TLS probes
uv run hartography capture example.com -o out --force --tls-timeout 10

# Debug logging on stderr
uv run hartography -v capture example.com -o out
```

| Option | Default | What it does |
| --- | --- | --- |
| `-o`, `--output-dir` | current directory | Where the HAR and the summary go |
| `--timeout` | 30 | Seconds to wait for the page's load event |
| `--settle` | 2 | Seconds to keep recording after the load event |
| `--ignore-https-errors` | off | Load a page whose certificate Chromium rejects |
| `--force` | off | Overwrite an earlier capture of the same host |
| `--no-routing` | off | Do not look up AS numbers and organizations |
| `--routing-date` | newest | Use CAIDA's newest snapshots on or before this day (`YYYY-MM-DD`) |
| `--routing-offline` | off | Use only routing data that is already cached |
| `--cache-dir` | `~/.cache/hartography` | Where the routing data is kept; also `HARTOGRAPHY_CACHE_DIR` |
| `--no-dns` | off | Do not look up the DNS records of the page's hosts |
| `--dns-resolver` | all four | `system`, `cloudflare`, `google`, `quad9` or an IP address; repeat it for several |
| `--dns-timeout` | 3 | Seconds to wait for each DNS reply |
| `--no-tls-probe` | off | Do not open extra TLS connections to the page's HTTPS servers |
| `--tls-timeout` | 5 | Seconds to wait for each connection and each handshake of the TLS probes |

Chromium refuses a page whose certificate it does not trust (expired, self-signed, wrong
name), and the capture then fails. Add `--ignore-https-errors` to load such a page anyway; its
TLS details still show who signed the certificate.

### AS Numbers and Organizations

Each address that answered a request, as Chromium recorded it in the HAR, is matched to its
longest covering prefix with [originet](https://estcarisimo.github.io/originet/) and CAIDA's
prefix-to-AS snapshots. Each AS number is then mapped to an organization with CAIDA's AS2Org.
The [DNS lookups](#dns) play no part in it.

Requests and bytes are attributed **per request, by the address that answered it**. A host served
from several ASes is split among them and has no "main" organization; the host table shows the
first one and how many more there are (`+1`). Every request that got a response counts in exactly
one row of the organization table, so the shares add up to 100 % (before rounding):

| `attribution` in the summary | When | Row in the table |
| --- | --- | --- |
| `organization` | All origin ASes of the prefix belong to one organization | Its name |
| `multiple_organizations` | The origin ASes belong to different organizations | All the names, joined with `/` |
| `unknown_organization` | AS2Org names no organization for some origin AS | `unknown (AS without organization)` |
| `no_prefix` | No prefix in the snapshot covers the address | `unknown (no covering prefix)` |
| `no_address` | The HAR has no server address for the request | `unknown (no server address)` |

A prefix that several ASes announce keeps CAIDA's notation (`64498_64499`, or `64496,64497` for an
AS set). CAIDA does not rank those ASes, so Hartography does not pick one. Organizations are told
apart by their AS2Org identifier, not by name: two that share a name stay in separate rows and
show the identifier.

`REGISTERED IN` (`registration_country` in the summary) is the country that AS2Org gives for the
organization, from its registration or inferred by CAIDA from its address. **It is not where the
servers are.** A `?` means that AS2Org has no country for it. AS names also come from AS2Org, which
has none for LACNIC.

Snapshots are downloaded once (about 10 MB), before the page is loaded, and then read from the
cache. After six hours the lists of available snapshots are checked again:

- **CAIDA cannot be reached and there is cached data**: the newest cached snapshots are used. A
  warning says so, the `Routing:` line too, and `update_check` in the summary is `failed` (`ok`
  after a normal check, `skipped` with `--routing-offline`). The snapshots' dates are recorded as
  always.
- **There is no usable data at all**: the command exits with code 1 without loading the page.
  `--no-routing` captures without it.

Some AS2Org releases lack a whole registry: those of July and August 2026 have no organization for
any LACNIC AS number. Hartography warns when a release has none for at least half of a registry's
AS numbers and records it under `incomplete_registries`.

CAIDA has published AS2Org in the format Hartography reads every month since September 2024, and less
often before, with no release between January 2016 and July 2020. With `--routing-date`, Hartography
warns when the newest release on or before that day is more than 120 days older than the day.

### DNS

After the page has loaded, every host name in the HAR is looked up through four resolvers: the
system's (the first nameserver in `/etc/resolv.conf`; the others are its fallbacks and are not
used), Cloudflare (`1.1.1.1`), Google (`8.8.8.8`) and Quad9 (`9.9.9.9`).

> **Privacy:** this sends the host names of the page, and their parent domains, to those
> resolvers in unencrypted DNS queries. If the page or its hosts are not public, pass `--no-dns`,
> or `--dns-resolver system` to ask only your own resolver.

These answers describe DNS, **not who served the page**. `IPS`, `AS`, `ORGANIZATION` and the
organization shares come only from the addresses Chromium connected to. A lookup made seconds
later can return other addresses, and the two are kept apart in the tables and in the summary.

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

Each resolver gets each name and record type once, at most 20 queries per second and 8 at a time,
with no retries, so one lost packet counts as a timeout. A resolver that never replies is given
up on after 8 timeouts in a row, a little over twice `--dns-timeout` however many hosts the page
has. A warning says so, and the `DNS:` line counts the lookups that failed. Failed lookups do not
fail the capture. If `/etc/resolv.conf` has no nameserver, the command exits with code 1 without
loading the page, unless `--dns-resolver` names others or `--no-dns` is given.

In a container, the system's resolver is the one Docker configures: `127.0.0.11` on a user-defined
network, or a copy of the host's nameservers on the default one.

TTLs are what each resolver reported, which is usually the time left in its cache.

### TLS Probes

After the page has loaded, Hartography makes its own TLS handshakes with the page's HTTPS servers,
at the address Chromium connected to.

> **Extra connections:** each server gets one to three more TCP connections from your address, one
> after the other, with the host name in clear text (SNI). Only handshakes are made; no HTTP request
> is sent. Pass `--no-tls-probe` to make none.

These results are **not what Chromium saw**. `TLS` and `ISSUER` in the table, and `tls` in the
summary, are Chromium's. `PROBE` in the table, and `tls_probes` in the summary, are Hartography's
own. They can differ: a server may choose another certificate or version for another client.

| `PROBE` | Meaning |
| --- | --- |
| `valid, 73d left` | The chain leads to the trust store, the certificate covers the host, and it expires in 73 days |
| `expired`, `not_yet_valid` | A certificate of the chain is outside its validity dates |
| `self_signed` | The server's certificate signs itself |
| `unknown_issuer` | The chain does not lead to the trust store |
| `name_mismatch` | The certificate does not cover the host name |
| `other` | Any other OpenSSL error; `validation.message` in the summary has its text |
| `connection_refused`, `timeout`, `handshake_failure`, `unreachable`, `name_resolution_failed` | The probe got no certificate to judge |
| `malformed_certificate` | The certificate passed validation but could not be read |
| `-` | Not probed |

OpenSSL stops at the first problem, so a certificate with several shows one. The summary still has
the details of a certificate that fails: subject, issuer and its organization, validity, days left
when the capture started and number of SAN entries. `accepts_tls_1_2` and `accepts_tls_1_3` are
`false` only if the server refused that version, and `null` if the probe could not tell.

Servers are probed if Chromium connected to them, or if it rejected their certificate or failed
the TLS handshake. In the second case the HAR has no address, so the system's resolver is asked for
it, even with `--no-dns`. Other failed requests, such as blocked ones, are not probed. Probes are
not retried, so one dropped connection counts as a failure. A failed probe does not fail the
capture; the `Probes:` line counts them.

**Trust store.** Certificates are checked against OpenSSL's default trust store, which is normally
the operating system's CA bundle; `SSL_CERT_FILE` and `SSL_CERT_DIR` change it. Chromium has its
own root store and stricter rules, so the two can disagree. Revocation is not checked. If the trust
store is empty, the command exits with code 1 without loading the page, unless `--no-tls-probe` is
given.

### Output Files

- `<host>.har`: the sanitized HAR. Response bodies and submitted data (`postData`) are left out,
  the `cookies` lists are empty, and the `Cookie`, `Set-Cookie`, `Authorization` and
  `Proxy-Authorization` headers are removed. Other headers, sizes, server IPs and TLS details
  are kept. URLs are kept whole and so are custom headers, so a token that a site puts in a
  query string or in a header such as `X-Api-Key` is still there: look before you share it.
- `<host>.summary.json`: one record per host with requests, failed requests, bytes, server IPs,
  TLS details and, under `addresses`, the prefix, origin ASes and organizations of each IP.
  `organizations` has the requests, bytes and shares (fractions from 0 to 1) per organization, and
  `routing` the snapshots used, with their dates and URLs, and `update_check`. The host's `dns`
  has each resolver's CNAME chain, addresses, TTLs, zone and nameservers, with the UTC time of
  each query, and `a_differs` and `aaaa_differs`; hosts that are not DNS names have the reason
  under `skipped`. The top-level `dns` lists the resolvers and how their lookups ended. The host's
  `tls_probes` has the result of [Hartography's own handshake](#tls-probes), one per port, and the
  top-level `tls_probes` the trust store, the timeout and how the probes ended. Fields the browser
  did not report are `null`, and so are the routing fields with `--no-routing`, the DNS fields with
  `--no-dns` and the `tls_probes` fields with `--no-tls-probe`.

The files are named after the host, and after the port too when the URL has one.

### Chromium Sandbox

Hartography always starts Chromium with its sandbox on, and there is no option to turn it off.
The sandbox needs a non-root user that may create user namespaces. `hartography doctor` shows
whether it starts on a host.

- **Docker**: the default seccomp profile blocks user namespaces. Pass
  [`security/seccomp-chromium.json`](security/seccomp-chromium.json), as in
  [Docker Usage](#-docker-usage). It is Docker's default profile
  ([moby/profiles `seccomp/v0.3.0`](https://github.com/moby/profiles/blob/seccomp/v0.3.0/seccomp/default.json))
  plus one rule that allows `clone` and `unshare`.
- **Ubuntu 23.10 and later, without Docker**: AppArmor restricts user namespaces. Install the
  profile that allows them for Playwright's Chromium only, from the clone:

  ```bash
  sudo cp security/apparmor-chromium /etc/apparmor.d/hartography-chromium
  sudo apparmor_parser --replace /etc/apparmor.d/hartography-chromium
  ```

  The profile matches Playwright's default download directory, `~/.cache/ms-playwright`; edit
  its path if you set `PLAYWRIGHT_BROWSERS_PATH`.

### Additional Commands

```bash
# Show the version
uv run hartography --version

# Check that Chromium starts on this host
uv run hartography doctor

# Show help
uv run hartography --help
```

### 🐳 Docker Usage

```bash
# Build the image
docker build -t hartography .

# Check that Chromium starts inside it
docker run --rm --ipc=host --security-opt seccomp=security/seccomp-chromium.json \
  hartography doctor

# Capture into ./out on the host, and keep CAIDA's routing data in a volume
mkdir -p out
docker run --rm --ipc=host --security-opt seccomp=security/seccomp-chromium.json \
  --user "$(id -u):$(id -g)" -v "$PWD/out:/out" -v hartography-cache:/cache \
  hartography capture example.com
```

The image keeps routing data in `/cache`, which any user can write to. Without the volume each
run downloads it again. The cached files belong to the user who downloaded them, so use one volume
per `--user`.

Run these from the clone: Docker reads the seccomp profile from the host. Without it Chromium
cannot start its sandbox and the command fails. The image runs as the non-root `pwuser` from the
Playwright base image, or as the user given with `--user`, which must not be root. The image is
built for `linux/amd64` today; `linux/arm64` (Raspberry Pi) is planned.

## 🏗️ Architecture

```txt
src/hartography/
├── __init__.py     # package version
├── __main__.py     # python -m hartography
├── browser.py      # launches headless, sandboxed Chromium through Playwright
├── capture.py      # loads a page and saves its sanitized HAR
├── har.py          # reads a HAR, sanitizes it and summarizes it per host
├── as2org.py       # AS → organization: downloads, caches and reads CAIDA AS2Org
├── routing.py      # IP → AS with originet, and the share of each organization
├── dns.py          # CNAME, A, AAAA, TTLs and zone of each host, per resolver
├── tls.py          # own TLS handshakes: certificate, validation, versions
├── summary.py      # summary JSON and the terminal tables
└── cli.py          # Typer CLI: --version, doctor, capture
```

## 🧪 Development

### Setup Development Environment

```bash
# Clone and install with the development dependencies
git clone https://github.com/estcarisimo/hartography.git
cd hartography
uv sync --locked
uv run playwright install chromium

# Install the pre-commit hooks (ruff lint and format on staged files, mypy on the project)
uv run pre-commit install
```

### Running Tests

```bash
# Run all tests with coverage
uv run pytest

# Only the tests marked math, or behaviour
uv run pytest -m math --no-cov
uv run pytest -m behaviour --no-cov
```

`pytest` enforces a 90 % coverage floor and requires every test to carry exactly one of the
markers `math` or `behaviour`. Tests never touch the internet: captures run against a local
HTTP and HTTPS server, DNS lookups against local DNS servers, and TLS probes against local TLS
servers with throwaway CAs.

### Code Quality

```bash
# Lint and check the format
uv run ruff check . && uv run ruff format --check .

# Type checking (strict)
uv run mypy
```

### Building the Image

```bash
docker build -t hartography .
docker run --rm --ipc=host --security-opt seccomp=security/seccomp-chromium.json \
  hartography doctor
```

## 📊 Example Output

```console
$ uv run hartography --version
hartography 0.1.0.dev0
```

A capture of www.argentina.gob.ar from the container (December 17, 2026, 00:51 UTC). `--dns 1.1.1.1`
makes Cloudflare's resolver the container's system resolver, so `system` and `cloudflare` are the
same resolver here:

```console
$ docker run --rm --ipc=host --dns 1.1.1.1 \
    --security-opt seccomp=security/seccomp-chromium.json \
    --user "$(id -u):$(id -g)" -v "$PWD/out:/out" -v hartography-cache:/cache \
    hartography capture www.argentina.gob.ar
https://www.argentina.gob.ar/ -> https://www.argentina.gob.ar/
chromium 160.0.8195.19, 10 hosts, 82 requests, 0 failed, 1815488 bytes

HOST                           IPS              AS        ORGANIZATION      REQUESTS  FAILED   BYTES  TLS      ISSUER                                          PROBE
www.argentina.gob.ar           172.67.75.35     AS13335   Cloudflare, Inc.        56       0  777501  TLS 1.3  YE1                                             valid, 73d left
www.googletagmanager.com       142.251.154.11   AS15169   Google LLC               2       0  382683  TLS 1.3  WR2                                             valid, 67d left
static.botmaker.com            185.93.1.247     AS60068   Datacamp Limited         5       0  354640  TLS 1.3  YE2                                             valid, 62d left
fonts.gstatic.com              172.217.72.94    AS15169   Google LLC               4       0  105805  QUIC     WR2                                             valid, 67d left
storage.googleapis.com         34.153.2.27      AS396982  Google LLC               1       0   97083  TLS 1.3  WR2                                             valid, 67d left
cdnjs.cloudflare.com           104.17.25.14     AS13335   Cloudflare, Inc.         3       0   85152  QUIC     WE1                                             valid, 48d left
fonts.googleapis.com           192.178.220.95   AS15169   Google LLC               6       0    9723  TLS 1.3  WR2                                             valid, 67d left
go.botmaker.com                35.190.124.183   AS396982  Google LLC               2       0    2340  TLS 1.3  Sectigo Public Server Authentication CA DV R36  valid, 191d left
www.google-analytics.com       142.250.114.139  AS15169   Google LLC               1       0     561  TLS 1.3  WR2                                             valid, 67d left
pagead2.googlesyndication.com  142.251.150.155  AS15169   Google LLC               2       0       0  QUIC     WR2                                             valid, 67d left

ORGANIZATION               REGISTERED IN  AS                              REQUESTS  REQ %   BYTES  BYTES %
Cloudflare, Inc.           US             AS13335 CLOUDFLARENET                 59   72.0  862653     47.5
Google LLC [GOGL-ARIN]     US             AS15169 GOOGLE                        15   18.3  498772     27.5
Datacamp Limited           GB             AS60068 CDN77                          5    6.1  354640     19.5
Google LLC [GOOGL-2-ARIN]  US             AS396982 GOOGLE-CLOUD-PLATFORM         3    3.7   99423      5.5

HOST                           DNS ZONE               NAMESERVERS                    CNAME TO                   A                   SAME ADDRESSES
www.argentina.gob.ar           argentina.gob.ar       michelle.ns.cloudflare.com +1  -                          104.26.4.183 +2     yes
www.googletagmanager.com       googletagmanager.com   ns1.google.com +3              -                          142.251.150.11 +7   yes
static.botmaker.com            botmaker.com           pdns07.domaincontrol.com +1    botmaker-static.b-cdn.net  185.93.1.242        no
fonts.gstatic.com              gstatic.com            ns1.google.com +3              -                          173.194.208.94      no
storage.googleapis.com         googleapis.com         ns1.google.com +3              -                          34.3.0.27 +7        no
cdnjs.cloudflare.com           cdnjs.cloudflare.com   dylan.ns.cloudflare.com +1     -                          104.17.24.14 +1     yes
fonts.googleapis.com           googleapis.com         ns1.google.com +3              -                          142.250.113.95      no
go.botmaker.com                botmaker.com           pdns07.domaincontrol.com +1    -                          35.190.124.183      yes
www.google-analytics.com       google-analytics.com   ns1.google.com +3              -                          172.253.135.100 +5  no
pagead2.googlesyndication.com  googlesyndication.com  ns1.google.com +3              -                          142.251.150.155 +7  yes

Routing: CAIDA prefix-to-AS ipv4 2026-12-15, ipv6 2026-12-15; CAIDA AS2Org 2026-12-01
DNS:     system 1.1.1.1, cloudflare 1.1.1.1, google 8.8.8.8, quad9 9.9.9.9
Probes:  own TLS handshakes with 10 servers; trust store: OpenSSL default (/usr/lib/ssl/cert.pem, /usr/lib/ssl/certs)
HAR:     /out/www.argentina.gob.ar.har
Summary: /out/www.argentina.gob.ar.summary.json
```

`static.botmaker.com` shows why DNS and hosting are kept apart: Chromium was served by
`185.93.1.247`, an address that none of the lookups made after the page loaded returned. The TLS
probe connected to the address Chromium used.

`QUIC` in the TLS column means the response came over HTTP/3: Chromium reports the connection's
protocol, and for HTTP/3 that is QUIC (which carries TLS 1.3) rather than a TLS version.
Chromium does not use HTTP/3 on every run, so the same host can show `TLS 1.3` in another.

## 🤝 Contributing

Contributions are welcome. Please read the [Contributing Guidelines](CONTRIBUTING.md) for the
setup, the checks CI runs and what a pull request needs.

1. Fork the repository
2. Create a feature branch (`git checkout -b feat/my-change`)
3. Commit your changes (`git commit -m 'feat: add my change'`)
4. Push the branch (`git push origin feat/my-change`)
5. Open a pull request

### Project Documentation

| Document | Contents |
| --- | --- |
| [CONTRIBUTING.md](CONTRIBUTING.md) | Development setup, the checks CI runs, PR expectations |
| [CHANGELOG.md](CHANGELOG.md) | What changed, release by release |
| [AGENTS.md](AGENTS.md) | Guidance for AI coding agents working in this repo |
| [SECURITY.md](SECURITY.md) | How to report a vulnerability, and what the tool does |
| [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) | Community standards |
| [.github/REVIEW.md](.github/REVIEW.md) | The checklist every pull request is reviewed against |
| [CITATION.cff](CITATION.cff) | Citation metadata for research use |
| [LICENSE](LICENSE) | MIT License |

## 📝 Citation

If you use Hartography in your research, please cite it and the IMC 2024 and PAM 2026
papers its method follows. GitHub's "Cite this repository" button reads
[`CITATION.cff`](CITATION.cff).

```bibtex
@software{carisimo2026hartography,
  author  = {Carisimo, Esteban},
  title   = {Hartography},
  year    = {2026},
  version = {0.1.0.dev0},
  url     = {https://github.com/estcarisimo/hartography}
}

@inproceedings{kumar2024choices,
  author    = {Kumar, Rashna and Carisimo, Esteban and De Angelis Riva, Lukas and
               Buzzone, Mauricio and Bustamante, Fabi{\'a}n E. and Qazi, Ihsan Ayyub and
               Beir{\'o}, Mariano G.},
  title     = {Of Choices and Control -- A Comparative Analysis of Government Hosting},
  booktitle = {Proceedings of the 2024 ACM Internet Measurement Conference},
  series    = {IMC '24},
  year      = {2024},
  doi       = {10.1145/3646547.3688447}
}

@inproceedings{carisimo2026union,
  author    = {Carisimo, Esteban and Beir{\'o}, Mariano G. and De Angelis Riva, Lukas and
               Buzzone, Mauricio and Bustamante, Fabi{\'a}n E.},
  title     = {En Uni{\'o}n y Libertad: Subnational Strategies for Hosting Government Services},
  booktitle = {Passive and Active Measurement},
  series    = {Lecture Notes in Computer Science},
  publisher = {Springer Nature Switzerland},
  pages     = {73--102},
  year      = {2026},
  doi       = {10.1007/978-3-032-18268-5_4}
}
```

## 📄 License

Hartography is released under the [MIT License](LICENSE).

## 🔗 Related Resources

- [Playwright for Python: recording a HAR with `new_context`](https://playwright.dev/python/docs/api/class-browser#browser-new-context-option-record-har-path)
- [originet](https://estcarisimo.github.io/originet/): IP-to-AS lookups on CAIDA's prefix-to-AS snapshots
- [CAIDA Routeviews Prefix to AS mappings](https://www.caida.org/catalog/datasets/routeviews-prefix2as/)
- [CAIDA AS Organizations](https://www.caida.org/catalog/datasets/as-organizations/)
- [HTTP Archive (HAR) format, W3C draft](https://w3c.github.io/web-performance/specs/HAR/Overview.html)
- [Who Hosts the Government? Exploring the Infrastructure of Digital Public Services](https://pulse.internetsociety.org/en/blog/who-hosts-the-government-exploring-the-infrastructure-of-digital-public-services/) (Internet Society Pulse)

## 🙏 Acknowledgments

The measurements this tool will report follow our work on government web hosting:

- **Paper**: Of Choices and Control – A Comparative Analysis of Government Hosting<br>
  **Authors**: Rashna Kumar, Esteban Carisimo, Lukas De Angelis Riva, Mauricio Buzzone,
  Fabián E. Bustamante, Ihsan Ayyub Qazi, Mariano G. Beiró<br>
  **Conference**: ACM Internet Measurement Conference (IMC) 2024<br>
  **Link**: https://doi.org/10.1145/3646547.3688447
- **Paper**: En Unión y Libertad: Subnational Strategies for Hosting Government Services<br>
  **Authors**: Esteban Carisimo, Mariano G. Beiró, Lukas De Angelis Riva, Mauricio Buzzone,
  Fabián E. Bustamante<br>
  **Conference**: Passive and Active Measurement Conference (PAM) 2026<br>
  **Link**: https://doi.org/10.1007/978-3-032-18268-5_4

Captures run on [Playwright](https://playwright.dev/python/) and Chromium.

AS numbers and organizations come from two CAIDA datasets, used under CAIDA's
[Acceptable Use Agreement](https://www.caida.org/about/legal/aua/public_aua/). It asks
publications that use the data to cite it and to be
[reported to CAIDA](https://www.caida.org/catalog/datasets/publications/report-publication).
The data itself is not part of this repository or of the container image:

- Routeviews Prefix to AS mappings Dataset for IPv4 and IPv6, `<dates used>`,
  https://www.caida.org/catalog/datasets/routeviews-prefix2as/
- The CAIDA AS Organizations Dataset, `<date range used>`,
  https://www.caida.org/catalog/datasets/as-organizations,
  doi:10.21986/CAIDA.DATA.AS-TO-ORG-MAPPING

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

<!-- site: badges start -->
[![PyPI](https://img.shields.io/pypi/v/hartography.svg)](https://pypi.org/project/hartography/)
[![Docs](https://img.shields.io/badge/docs-estcarisimo.github.io%2Fhartography-blue.svg)](https://estcarisimo.github.io/hartography/)
[![CI](https://github.com/estcarisimo/hartography/actions/workflows/ci.yml/badge.svg)](https://github.com/estcarisimo/hartography/actions/workflows/ci.yml)
[![Python 3.12+](https://img.shields.io/badge/python-3.12+-blue.svg)](https://www.python.org/downloads/)
[![Playwright 1.66](https://img.shields.io/badge/playwright-1.66-2EAD33.svg)](https://playwright.dev/python/)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](https://github.com/estcarisimo/hartography/blob/main/LICENSE)
<!-- site: badges end -->

> **Status: alpha (0.1.1).** Capture works: the HAR, the server IP of every request with its
> AS number and organization, the DNS records of every host, and the TLS certificate of every
> HTTPS host. A [one-page report](docs/report.md) sums it up; see [CHANGELOG.md](https://github.com/estcarisimo/hartography/blob/main/CHANGELOG.md).

The [documentation site](https://estcarisimo.github.io/hartography/) has every page of `docs/`.
Its [`llms.txt`](https://estcarisimo.github.io/hartography/llms.txt) is the index for AI agents.

## ✨ Features

- 📼 **HAR Capture**: loads a page in headless Chromium and saves its HAR without bodies, cookies or
  `Authorization` headers.
- 🧾 **Per-Host Summary**: requests, bytes, server IPs, TLS protocol and certificate issuer, on the
  terminal and as JSON.
- 🏢 **Organizations**: the AS and organization behind every server IP, and the share of requests and
  bytes each one served, from CAIDA's data or, if you choose it, from
  [Borges](docs/attribution.md#borges-instead-of-as2org).
- 🛰️ **Providers and Control**: which CDN or cloud served each request, on what evidence, and whether a
  state, global or local network is behind it.
- 🧭 **DNS from Several Resolvers**: the CNAME chain, addresses, TTLs and nameservers of every host,
  and whether the resolvers agree.
- 🔐 **TLS Checks of Our Own**: a separate handshake with each HTTPS server of the page says whether
  its certificate is valid and when it expires.
- 📄 **One-Page Report**: where the site is hosted, as a self-contained HTML file and a PDF.
- 🧱 **Chromium Sandbox On**: in the container too. If the sandbox cannot start, the capture fails.
- 🐳 **Container with Chromium**: built on the official Playwright for Python image, with the
  browser version tied to the Playwright version.
- 🔒 **No Telemetry**: Hartography adds none of its own. It contacts the page's servers, CAIDA, the
  DNS resolvers and, with `--org-source borges`, Hugging Face. Its [TLS probes](docs/tls.md) open extra connections to the page's HTTPS servers
  unless you pass `--no-tls-probe`.

<!-- site: install start -->
## 🚀 Quick Start

### Installation

The container image is the simpler path. It holds Chromium and the seccomp profile that Chromium's
sandbox needs, so you install only Docker. Docker Usage, below, shows the commands.

To install the package from PyPI with [uv](https://docs.astral.sh/uv/):

```bash
# Install hartography and Playwright's command
uv tool install hartography --with-executables-from playwright

# Download the Chromium build that matches the Playwright version
playwright install chromium
```

With [pipx](https://pipx.pypa.io/):

```bash
pipx install hartography
pipx run --spec hartography playwright install chromium
```

To work on the code, install from a clone as
[CONTRIBUTING.md](https://github.com/estcarisimo/hartography/blob/main/CONTRIBUTING.md#setup) says,
and put `uv run` in front of the commands below.

### System Requirements

- Python 3.12 or higher
- The libraries Chromium needs. On a fresh Ubuntu or Debian host, Playwright installs them when you
  add `--with-deps` to the `playwright install` command above. If it reports that `libatomic.so.1`
  is missing, as on a minimal Ubuntu image, install the `libatomic1` package first.
- A non-root user that may create user namespaces, for Chromium's sandbox. Ubuntu 23.10 and later
  need [one more step](docs/chromium-sandbox.md#ubuntu-2310-and-later-without-docker).
- Or only Docker, if you use the [container image](docs/container.md).

## 📖 Usage

### Basic Usage

> **DNS lookups send the page's host names to public resolvers** (Cloudflare, Google and Quad9)
> unless you pass `--no-dns`. See [DNS lookups](docs/dns.md).
>
> **A saved HAR can still hold a token**, because URLs and custom headers are kept. Look through it
> before you share it. See [Output files](docs/output.md).

```bash
# Check that Chromium starts on this host
hartography doctor

# Capture a page: writes example.com.har and example.com.summary.json in ./out
hartography capture example.com -o out

# Write its report: example.com.report.html and example.com.report.pdf
hartography report out/example.com.summary.json
```

The first capture downloads about 10 MB of routing data from CAIDA. To capture the same host again,
add `--force`.

### Reference

| Document | Contents |
| --- | --- |
| [Commands, options and exit codes](docs/options.md) | Every option with its default, examples and exit codes |
| [Walking internal pages and robots.txt](docs/walk.md) | `--depth`: which links are followed, `robots.txt`, the pace and how the numbers add up |
| [AS numbers and organizations](docs/attribution.md) | How requests are attributed, AS2Org or Borges, and the snapshots |
| [CDN, cloud provider and network control](docs/providers-and-control.md) | CDN and cloud rules, control categories and their limits |
| [DNS lookups and resolvers](docs/dns.md) | Resolvers, the DNS table, outcomes and limits |
| [TLS probes and certificates](docs/tls.md) | The extra handshakes, the `PROBE` column and the trust store |
| [HTML and PDF report](docs/report.md) | What the HTML and the PDF show, and what to check before sharing them |
| [Output files: HAR and summary JSON](docs/output.md) | What the HAR and the summary hold |
| [Chromium sandbox, seccomp and AppArmor](docs/chromium-sandbox.md) | What the sandbox needs in Docker and on Ubuntu |
| [Docker container image](docs/container.md) | Tags, pinning by digest, the seccomp profile and what CI checks |

### 🐳 Docker Usage

With Docker you need no clone. Each release is published as
`ghcr.io/estcarisimo/hartography:<version>` and `latest`, and each commit on `main` with the tag
`main`, for `linux/amd64` and `linux/arm64`. [Container image](docs/container.md) lists the tags.

Docker reads a seccomp profile from the host. Without it Chromium cannot start its
[sandbox](docs/chromium-sandbox.md) and the command fails. The image holds the profile, so copy
it out first:

```bash
# Pull the image and pin it by its digest
docker pull ghcr.io/estcarisimo/hartography:latest
IMAGE=$(docker image inspect --format '{{index .RepoDigests 0}}' ghcr.io/estcarisimo/hartography:latest)

# Copy the seccomp profile of this image to the host
docker run --rm --entrypoint cat "$IMAGE" /usr/share/hartography/seccomp-chromium.json > seccomp-chromium.json

# Check that Chromium starts inside the image
docker run --rm --ipc=host --security-opt seccomp=seccomp-chromium.json "$IMAGE" doctor

# Capture into ./out on the host, and keep CAIDA's routing data in a volume
mkdir -p out
docker run --rm --ipc=host --security-opt seccomp=seccomp-chromium.json \
  --user "$(id -u):$(id -g)" -v "$PWD/out:/out" -v hartography-cache:/cache \
  "$IMAGE" capture example.com
```

To build the image from a clone instead, run `docker build -t hartography .` and set
`IMAGE=hartography`.

The image runs as the non-root `pwuser` of the Playwright base image, or as the user given with
`--user`, which must not be root. It keeps routing data in `/cache`, which any user can write to.
Without the volume each run downloads the data again. The cached files belong to the user who
downloaded them, so use one volume per `--user`.

<!-- site: install end -->

## 🏗️ Architecture

The code is in `src/hartography/`. The [layout table in AGENTS.md](https://github.com/estcarisimo/hartography/blob/main/AGENTS.md#layout) says what each
file does.

## 🧪 Development

[CONTRIBUTING.md](https://github.com/estcarisimo/hartography/blob/main/CONTRIBUTING.md) has the development setup, the tests and the checks that CI runs.

## 📊 Example Output

A capture of www.argentina.gob.ar from the container (December 17, 2026, 17:30 UTC). `--dns 1.1.1.1`
makes Cloudflare's resolver the container's system resolver, so `system` and `cloudflare` are the
same resolver here:

```console
$ docker run --rm --ipc=host --dns 1.1.1.1 \
    --security-opt seccomp=security/seccomp-chromium.json \
    --user "$(id -u):$(id -g)" -v "$PWD/out:/out" -v hartography-cache:/cache \
    hartography capture www.argentina.gob.ar
https://www.argentina.gob.ar/ -> https://www.argentina.gob.ar/
page status: HTTP 200
chromium 160.0.8195.19, 10 hosts, 80 requests, 2 failed, 1690842 bytes

HOST                           IPS              AS        ORGANIZATION      REQUESTS  FAILED   BYTES  TLS      ISSUER                                          PROBE
www.argentina.gob.ar           172.67.75.35     AS13335   Cloudflare, Inc.        56       0  779746  TLS 1.3  YE1                                             valid, 72d left
www.googletagmanager.com       142.251.154.11   AS15169   Google LLC               2       0  382793  TLS 1.3  WR2                                             valid, 66d left
static.botmaker.com            185.93.1.246     AS60068   Datacamp Limited         5       0  354668  TLS 1.3  YE2                                             valid, 61d left
cdnjs.cloudflare.com           104.17.24.14     AS13335   Cloudflare, Inc.         3       0   85156  QUIC     WE1                                             valid, 48d left
fonts.gstatic.com              142.250.115.94   AS15169   Google LLC               3       1   75808  QUIC     WR2                                             valid, 66d left
fonts.googleapis.com           142.250.114.95   AS15169   Google LLC               6       0    9746  TLS 1.3  WR2                                             valid, 66d left
go.botmaker.com                35.190.124.183   AS396982  Google LLC               2       0    2364  TLS 1.3  Sectigo Public Server Authentication CA DV R36  valid, 191d left
www.google-analytics.com       142.250.138.138  AS15169   Google LLC               1       0     561  TLS 1.3  WR2                                             valid, 66d left
pagead2.googlesyndication.com  142.251.152.155  AS15169   Google LLC               2       0       0  QUIC     WR2                                             valid, 66d left
storage.googleapis.com         -                -         -                        0       1       0  -        -                                               -

ORGANIZATION               REGISTERED IN  AS                              REQUESTS  REQ %   BYTES  BYTES %
Cloudflare, Inc.           US             AS13335 CLOUDFLARENET                 59   73.8  864902     51.2
Google LLC [GOGL-ARIN]     US             AS15169 GOOGLE                        14   17.5  468908     27.7
Datacamp Limited           GB             AS60068 CDN77                          5    6.2  354668     21.0
Google LLC [GOOGL-2-ARIN]  US             AS396982 GOOGLE-CLOUD-PLATFORM         2    2.5    2364      0.1

PROVIDER          KIND        REQUESTS  REQ %   BYTES  BYTES %  ALSO SUGGESTED
Cloudflare        CDN               59   73.8  864902     51.2  -
Google            CDN, cloud        16   20.0  471272     27.9  -
CDN77 (Datacamp)  CDN                5    6.2  354668     21.0  Google (5), bunny.net (5)

CONTROL  NETWORKS       REQUESTS  REQ %    BYTES  BYTES %
global   Cloudflare +2        80  100.0  1690842    100.0

HOST                           DNS ZONE               NAMESERVERS                    CNAME TO                   A                   SAME ADDRESSES
www.argentina.gob.ar           argentina.gob.ar       michelle.ns.cloudflare.com +1  -                          104.26.4.183 +2     yes
www.googletagmanager.com       googletagmanager.com   ns1.google.com +3              -                          142.251.150.11 +7   yes
static.botmaker.com            botmaker.com           pdns07.domaincontrol.com +1    botmaker-static.b-cdn.net  185.93.1.247        no
cdnjs.cloudflare.com           cdnjs.cloudflare.com   dylan.ns.cloudflare.com +1     -                          104.17.24.14 +1     yes
fonts.gstatic.com              gstatic.com            ns1.google.com +3              -                          142.250.26.94       no
fonts.googleapis.com           googleapis.com         ns1.google.com +3              -                          142.250.115.95      no
go.botmaker.com                botmaker.com           pdns07.domaincontrol.com +1    -                          35.190.124.183      yes
www.google-analytics.com       google-analytics.com   ns1.google.com +3              -                          142.250.115.100 +5  no
pagead2.googlesyndication.com  googlesyndication.com  ns1.google.com +3              -                          142.251.150.155 +7  yes
storage.googleapis.com         googleapis.com         ns1.google.com +3              -                          142.250.114.207 +5  no

Routing: CAIDA prefix-to-AS ipv4 2026-12-15, ipv6 2026-12-16; CAIDA AS2Org 2026-12-01
Country: AR, from the domain .ar
DNS:     system 1.1.1.1, cloudflare 1.1.1.1, google 8.8.8.8, quad9 9.9.9.9
Probes:  own TLS handshakes with 9 servers; trust store: OpenSSL default (/usr/lib/ssl/cert.pem, /usr/lib/ssl/certs)
HAR:     /out/www.argentina.gob.ar.har
Summary: /out/www.argentina.gob.ar.summary.json
```

`fonts.gstatic.com` shows why DNS and hosting are kept apart: Chromium was served by
`142.250.115.94`, an address that none of the lookups made after the page loaded returned.

`static.botmaker.com` shows conflicting evidence. Its address belongs to CDN77, while its CNAME and
headers point to bunny.net, and another header to Google. CDN77 counts as the provider because
[the address decides](docs/providers-and-control.md#providers).

`QUIC` in the TLS column means that the response came over HTTP/3. See
[the `TLS` column](docs/output.md#the-tls-column).

## 🤝 Contributing

Contributions are welcome. Please read the [Contributing Guidelines](https://github.com/estcarisimo/hartography/blob/main/CONTRIBUTING.md) for what a
pull request needs.

### Project Documentation

| Document | Contents |
| --- | --- |
| [CHANGELOG.md](https://github.com/estcarisimo/hartography/blob/main/CHANGELOG.md) | What changed, release by release |
| [AGENTS.md](https://github.com/estcarisimo/hartography/blob/main/AGENTS.md) | Guidance for AI coding agents working in this repo |
| [SECURITY.md](https://github.com/estcarisimo/hartography/blob/main/SECURITY.md) | How to report a vulnerability, and what the tool does |
| [CODE_OF_CONDUCT.md](https://github.com/estcarisimo/hartography/blob/main/CODE_OF_CONDUCT.md) | Community standards |
| [.github/REVIEW.md](https://github.com/estcarisimo/hartography/blob/main/.github/REVIEW.md) | The checklist every pull request is reviewed against |

## 📝 Citation

If you use Hartography in your research, please cite it and the IMC 2024 and PAM 2026
papers its method follows. GitHub's "Cite this repository" button reads
[`CITATION.cff`](https://github.com/estcarisimo/hartography/blob/main/CITATION.cff).

```bibtex
@software{carisimo2026hartography,
  author  = {Carisimo, Esteban},
  title   = {Hartography},
  year    = {2026},
  version = {0.1.1},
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

Hartography is released under the [MIT License](https://github.com/estcarisimo/hartography/blob/main/LICENSE).

## 🔗 Related Resources

- [Playwright for Python: recording a HAR with `new_context`](https://playwright.dev/python/docs/api/class-browser#browser-new-context-option-record-har-path)
- [originet](https://estcarisimo.github.io/originet/): IP-to-AS lookups on CAIDA's prefix-to-AS snapshots
- [HTTP Archive (HAR) format, W3C draft](https://w3c.github.io/web-performance/specs/HAR/Overview.html)
- [Who Hosts the Government? Exploring the Infrastructure of Digital Public Services](https://pulse.internetsociety.org/en/blog/who-hosts-the-government-exploring-the-infrastructure-of-digital-public-services/) (Internet Society Pulse)

## 🙏 Acknowledgments

The measurements this tool will report follow our work on government web hosting, in the
[IMC 2024](https://doi.org/10.1145/3646547.3688447) and
[PAM 2026](https://doi.org/10.1007/978-3-032-18268-5_4) papers. Captures run on
[Playwright](https://playwright.dev/python/) and Chromium.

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

With `--org-source borges`, organizations come from the
[Borges run archive](https://huggingface.co/datasets/estcarisimo/borges), which asks you to cite
[its IMC 2025 paper](https://doi.org/10.1145/3730567.3732918).

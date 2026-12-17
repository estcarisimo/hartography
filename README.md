# 🗺️ Hartography

Load a website in Chrome, capture its HAR, and report where it is hosted: which providers serve
its bytes, who signed its certificates, and which resolvers answered its DNS. It brings the
method of our government hosting studies to any site, in one container that runs on a laptop,
a cloud VM or a Raspberry Pi. It is the successor of the private `where-is-hosted` prototype
("Dominico").

[![CI](https://github.com/estcarisimo/hartography/actions/workflows/ci.yml/badge.svg)](https://github.com/estcarisimo/hartography/actions/workflows/ci.yml)
[![Python 3.12+](https://img.shields.io/badge/python-3.12+-blue.svg)](https://www.python.org/downloads/)
[![Playwright 1.66](https://img.shields.io/badge/playwright-1.66-2EAD33.svg)](https://playwright.dev/python/)
[![License: not chosen yet](https://img.shields.io/badge/license-not%20chosen%20yet-lightgrey.svg)](#-license)

> **Status: pre-alpha, private.** Capture works: the HAR, the server IP of every request, its
> origin AS and organization, and the TLS certificate of every HTTPS host. DNS, IP
> geolocation and the report are not implemented yet; see [CHANGELOG.md](CHANGELOG.md).

## ✨ Features

- 📼 **HAR Capture**: `hartography capture` loads a page in headless Chromium and writes its HAR
  with the server IP address of every request and the TLS details of every HTTPS response.
  Response bodies are left out; their sizes are kept.
- 🧾 **Per-Host Summary**: requests, failed requests, bytes, server IPs, TLS protocol (a TLS
  version, or QUIC for HTTP/3) and certificate issuer per host, as a table on the terminal and
  as JSON next to the HAR. Requests that never got a response count as failed only.
- 🗺️ **Origin AS and Organization**: each server IP is matched to its BGP prefix and origin
  AS with [originet](https://github.com/estcarisimo/originet) on CAIDA's RouteViews
  prefix-to-AS snapshots, and each AS to its name and organization with CAIDA's AS
  Organizations dataset. A second table shows how many requests and bytes each organization
  served, and the summary records which snapshots were used.
- 🛡️ **Safe Re-runs**: a failed capture writes no HAR and leaves an earlier capture of the
  same host as it was, even with `--force`.
- 🐳 **Container with Chromium**: built on the official Playwright for Python image, with the
  browser version tied to the Playwright version, running as a non-root user.
- 🩺 **Doctor Command**: `hartography doctor` launches headless Chromium and prints its version
  and executable, so a new host can be checked in one command.
- 🔒 **No Telemetry**: Hartography adds no telemetry of its own. It loads only the page you ask
  for and whatever that page itself requests, plus CAIDA's public datasets for the AS lookup,
  which `--no-asn` or `--offline` turn off.

## 🚀 Quick Start

### Installation

Using [uv](https://docs.astral.sh/uv/) (recommended):

```bash
# Install uv if you haven't already
curl -LsSf https://astral.sh/uv/install.sh | sh

# Clone and install
git clone git@github.com:estcarisimo/hartography.git
cd hartography
uv sync --locked

# Download the Chromium build that matches the Playwright version
uv run playwright install chromium
```

Traditional pip installation:

```bash
git clone git@github.com:estcarisimo/hartography.git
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

# Skip the AS lookup, or use only the datasets already cached
uv run hartography capture example.com -o out --no-asn
uv run hartography capture example.com -o out --offline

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
| `--asn` / `--no-asn` | on | Look up each server IP's origin AS, AS name and organization |
| `--cache-dir` | `~/.cache/hartography` | Where CAIDA's datasets are kept; also `HARTOGRAPHY_CACHE_DIR` |
| `--offline` | off | Use only cached datasets; never download them |

Chromium refuses a page whose certificate it does not trust (expired, self-signed, wrong
name), and the capture then fails. Add `--ignore-https-errors` to load such a page anyway; its
TLS details still show who signed the certificate.

The first capture with the AS lookup downloads CAIDA's newest prefix-to-AS snapshots and AS
Organizations file into the cache directory (`$XDG_CACHE_HOME/hartography` when that is set).
The AS Organizations listing is checked again at most once a week. If the datasets cannot be
loaded, the capture still writes its HAR and summary, prints `ASN lookup skipped: <reason>` on
stderr and records the reason under `routing.error`.

The origin AS is the AS that announces the address's longest matching prefix in BGP; for a
multi-origin prefix the first origin is used and the summary lists them all. The country is
where the organization is registered, not where the server is.

### Output Files

- `<host>.har`: the HAR, with request and response headers but no bodies. It includes any
  `Set-Cookie` the site sends to the fresh browser profile; treat it as data from that site
  before you share it.
- `<host>.summary.json` (schema 2): one record per host with requests, failed requests, bytes,
  server IPs and TLS details; one per server IP with its hosts, requests, bytes, prefix, origin
  AS, AS name, organization and country; one per organization with its ASes, hosts, requests,
  bytes and `byte_share`; and `routing` with the dataset snapshots used (or `null` with
  `--no-asn`). Fields that are not known are `null`.

The files are named after the host, and after the port too when the URL has one.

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
docker run --rm --ipc=host hartography doctor

# Capture into ./out on the host, keeping CAIDA's datasets in a named volume
mkdir -p out
docker run --rm --ipc=host --user "$(id -u):$(id -g)" -v "$PWD/out:/out" \
  -v hartography-cache:/cache hartography capture example.com
```

The image keeps the routing datasets in `/cache` (`HARTOGRAPHY_CACHE_DIR`). Without a volume
there, every run downloads them again.

The image runs as the non-root `pwuser` from the Playwright base image. Playwright starts
Chromium without its own sandbox, so the container is the boundary: capture untrusted sites in
the container. The image is built for `linux/amd64` today; `linux/arm64` (Raspberry Pi) is
planned.

## 🏗️ Architecture

```txt
src/hartography/
├── __init__.py     # package version
├── __main__.py     # python -m hartography
├── browser.py      # launches headless Chromium through Playwright
├── capture.py      # loads a page and records its HAR
├── har.py          # reads a HAR and summarizes it per host and per server IP
├── routing.py      # origin AS (originet, CAIDA pfx2as) and organization (CAIDA AS2Org)
├── summary.py      # summary JSON and the terminal tables
└── cli.py          # Typer CLI: --version, doctor, capture
```

## 🧪 Development

### Setup Development Environment

```bash
# Clone and install with the development dependencies
git clone git@github.com:estcarisimo/hartography.git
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
HTTP and HTTPS server.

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
docker run --rm --ipc=host hartography doctor
```

## 📊 Example Output

```console
$ uv run hartography --version
hartography 0.1.0.dev0
```

A capture of example.com from the container in CI (GitHub Actions run 49909354108,
December 16, 2026):

```console
$ docker run --rm --ipc=host --user "$(id -u):$(id -g)" -v "$PWD/capture:/out" \
    hartography:ci capture example.com
https://example.com/ -> https://example.com/
chromium 160.0.8195.19, 1 host, 2 requests, 0 failed, 2146 bytes

HOST         IPS             REQUESTS  FAILED  BYTES  TLS   ISSUER
example.com  172.66.147.243         2       0   2146  QUIC  Cloudflare TLS Issuing ECC CA 3

HAR:     /out/example.com.har
Summary: /out/example.com.summary.json
```

`QUIC` in the TLS column means the response came over HTTP/3: Chromium reports the connection's
protocol, and for HTTP/3 that is QUIC (which carries TLS 1.3) rather than a TLS version. Other
CI runs against the same site showed `TLS 1.3`: Chromium does not use HTTP/3 on every run.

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

## 📝 Citation

If you use Hartography in your research, please cite it and the IMC 2024 paper its method
follows. GitHub's "Cite this repository" button reads [`CITATION.cff`](CITATION.cff).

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
```

## 📄 License

Not licensed yet: the repository is private. A license is chosen before it goes public.

## 🔗 Related Resources

- [Playwright for Python: recording a HAR with `new_context`](https://playwright.dev/python/docs/api/class-browser#browser-new-context-option-record-har-path)
- [HTTP Archive (HAR) format, W3C draft](https://w3c.github.io/web-performance/specs/HAR/Overview.html)
- [originet](https://github.com/estcarisimo/originet): IP-to-ASN lookups on CAIDA's prefix-to-AS snapshots
- [CAIDA RouteViews Prefix-to-AS mappings](https://www.caida.org/catalog/datasets/routeviews-prefix2as/)
- [CAIDA AS Organizations dataset](https://www.caida.org/catalog/datasets/as-organizations/)
- [Who Hosts the Government? Exploring the Infrastructure of Digital Public Services](https://pulse.internetsociety.org/en/blog/who-hosts-the-government-exploring-the-infrastructure-of-digital-public-services/) (Internet Society Pulse)

## 🙏 Acknowledgments

The measurements this tool will report follow our work on government web hosting:

- **Paper**: Of Choices and Control – A Comparative Analysis of Government Hosting<br>
  **Authors**: Rashna Kumar, Esteban Carisimo, Lukas De Angelis Riva, Mauricio Buzzone,
  Fabián E. Bustamante, Ihsan Ayyub Qazi, Mariano G. Beiró<br>
  **Conference**: ACM Internet Measurement Conference (IMC) 2024<br>
  **Link**: https://doi.org/10.1145/3646547.3688447
- **Paper**: En Unión y Libertad: Subnational Strategies for Hosting Government Services<br>
  **Conference**: Passive and Active Measurement Conference (PAM) 2026<br>
  **Link**: https://cnet.fi.uba.ar/mariano.beiro/news/20260310.html (announcement)

Captures run on [Playwright](https://playwright.dev/python/) and Chromium. AS lookups use
the Routeviews Prefix to AS mappings Dataset (pfx2as) for IPv4 and IPv6 and The CAIDA UCSD AS
to Organization Mapping Dataset; publications that use their output should cite them with the
snapshot dates recorded in the summary, as CAIDA's
[Acceptable Use Agreement](https://www.caida.org/about/legal/aua/public_aua) asks.

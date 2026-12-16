# 🗺️ Hartography

Load a website in Chrome, capture its HAR, and report where it is hosted: which providers serve
its bytes, who signed its certificates, and which resolvers answered its DNS. It is the successor
of the private `where-is-hosted` prototype ("Dominico").

![CI](https://github.com/estcarisimo/hartography/actions/workflows/ci.yml/badge.svg)
![Python](https://img.shields.io/badge/python-3.12%2B-blue)

> **Status: pre-alpha, private.** Capture works: the HAR, the server IP of every request and the
> TLS certificate of every HTTPS host. AS numbers and names, DNS and the report are not
> implemented yet; see `CHANGELOG.md`.

## ✨ Features

- 🐳 **Container with Chromium**: built on the official Playwright for Python image, with the
  browser version tied to the Playwright version.
- 📼 **HAR capture**: `hartography capture` loads a page in headless Chromium and writes its HAR
  with the server IP address of every request and the TLS details of every HTTPS response.
  Response bodies are left out; their sizes are kept.
- 🧾 **Per-host summary**: requests, failed requests, bytes, server IPs, TLS protocol (a TLS
  version, or QUIC for HTTP/3) and certificate issuer per host, as a table on the terminal and
  as JSON next to the HAR. Requests that never got a response count as failed only.
- 🩺 **Doctor command**: `hartography doctor` launches headless Chromium and prints its
  version and executable, so a new host can be checked in one command.

## 🚀 Quick Start

With [uv](https://docs.astral.sh/uv/):

```bash
git clone git@github.com:estcarisimo/hartography.git && cd hartography
uv sync --locked
uv run playwright install chromium
```

On a fresh Linux host, `uv run playwright install --with-deps chromium` also installs the
system libraries Chromium needs.

Requirements: Python 3.12 or newer and uv.

## 📖 Usage

```bash
# Show the version
uv run hartography --version

# Check that Chromium starts on this host
uv run hartography doctor

# Capture a page: writes example.com.har and example.com.summary.json in ./out
uv run hartography capture example.com -o out

# Keep recording for 5 s after the load event, wait up to 60 s for it
uv run hartography capture https://www.example.com/ -o out --settle 5 --timeout 60

# Overwrite an earlier capture of the same host
uv run hartography capture example.com -o out --force

# Debug logging on stderr
uv run hartography -v doctor
```

Chromium refuses a page whose certificate it does not trust (expired, self-signed, wrong
name), and the capture then fails. Add `--ignore-https-errors` to load such a page anyway; its
TLS details still show who signed the certificate. A failed capture writes
no HAR and leaves an earlier capture of the same host as it was, even with `--force`.

### 🐳 Docker Usage

```bash
docker build -t hartography .
docker run --rm hartography --version
docker run --rm --ipc=host hartography doctor

# Capture into ./out on the host
mkdir -p out
docker run --rm --ipc=host --user "$(id -u):$(id -g)" -v "$PWD/out:/out" \
  hartography capture example.com
```

The output files are named after the host (and the port, if the URL has one). An existing file
is not overwritten unless `--force` is given. The HAR holds request and response headers,
including any `Set-Cookie` the site sends to the fresh browser profile; treat it as data from
that site before you share it.

The image runs as the non-root `pwuser` from the Playwright base image. It is built for
`linux/amd64` today; `linux/arm64` (Raspberry Pi) is planned.

## 🏗️ Architecture

```txt
src/hartography/
├── __init__.py     # package version
├── __main__.py     # python -m hartography
├── browser.py      # launches headless Chromium through Playwright
├── capture.py      # loads a page and records its HAR
├── har.py          # reads a HAR and summarizes it per host
├── summary.py      # summary JSON and the terminal table
└── cli.py          # Typer CLI: --version, doctor, capture
```

## 🧪 Development

```bash
uv sync --locked
uv run playwright install chromium
uv run ruff check . && uv run ruff format --check .
uv run mypy
uv run pytest
```

`pytest` enforces a 90 % coverage floor and requires every test to carry exactly one of the
markers `math` or `behaviour`.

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
runs against the same site showed `TLS 1.3`, since Chromium tries HTTP/3 only once it has
learned the site offers it.

## 🤝 Contributing

Contributions follow `CONTRIBUTING.md`:

1. Fork the repository
2. Create a feature branch (`git checkout -b feat/my-change`)
3. Commit your changes
4. Push the branch
5. Open a pull request

## 📄 License

Not licensed yet: the repository is private. A license is chosen before it goes public.

## 🙏 Acknowledgements

The measurements this tool will report follow our work on government web hosting:

- **Paper**: Of Choices and Control – A Comparative Analysis of Government Hosting<br>
  **Authors**: Rashna Kumar, Esteban Carisimo, Lukas De Angelis Riva, Mauricio Buzzone,
  Fabián E. Bustamante, Ihsan Ayyub Qazi, Mariano G. Beiró<br>
  **Conference**: ACM Internet Measurement Conference (IMC) 2024<br>
  **Link**: https://doi.org/10.1145/3646547.3688447
- **Paper**: En Unión y Libertad: Subnational Strategies for Hosting Government Services<br>
  **Conference**: Passive and Active Measurement Conference (PAM) 2026

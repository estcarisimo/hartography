# 🗺️ Hartography

Load a website in Chrome, capture its HAR, and report where it is hosted: which providers serve
its bytes, who signed its certificates, and which resolvers answered its DNS. It is the successor
of the private `where-is-hosted` prototype ("Dominico").

![CI](https://github.com/estcarisimo/hartography/actions/workflows/ci.yml/badge.svg)
![Python](https://img.shields.io/badge/python-3.12%2B-blue)

> **Status: pre-alpha, private.** Today the package installs, its CLI runs, and the container
> starts Chromium. Capture and the report are not implemented yet; see `CHANGELOG.md`.

## ✨ Features

- 🐳 **Container with Chromium**: built on the official Playwright for Python image, with the
  browser version tied to the Playwright version.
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

# Debug logging on stderr
uv run hartography -v doctor
```

### 🐳 Docker Usage

```bash
docker build -t hartography .
docker run --rm hartography --version
docker run --rm --ipc=host hartography doctor
```

The image runs as the non-root `pwuser` from the Playwright base image. It is built for
`linux/amd64` today; `linux/arm64` (Raspberry Pi) is planned.

## 🏗️ Architecture

```txt
src/hartography/
├── __init__.py     # package version
├── __main__.py     # python -m hartography
├── browser.py      # launches headless Chromium through Playwright
└── cli.py          # Typer CLI: --version, doctor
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

The measurements this tool will report follow two papers on government web hosting:

- **Paper**: Of Choices and Control – A Comparative Analysis of Government Hosting<br>
  **Authors**: Rashna Kumar, Esteban Carisimo, Lukas De Angelis Riva, Mauricio Buzzone,
  Fabián E. Bustamante, Ihsan Ayyub Qazi, Mariano G. Beiró<br>
  **Conference**: ACM Internet Measurement Conference (IMC) 2024<br>
  **Link**: https://doi.org/10.1145/3646547.3688447
- **Paper**: En Unión y Libertad: Subnational Strategies for Hosting Government Services<br>
  **Conference**: Passive and Active Measurement Conference (PAM) 2026

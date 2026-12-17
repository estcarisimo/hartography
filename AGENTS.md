# Instructions for coding agents

Read this before changing anything. `CLAUDE.md` includes this file.

## What this is

A Python CLI that loads a website in headless Chromium (Playwright), captures its HAR, and
reports where it is hosted. It is pre-alpha: `--version`, `doctor` and `capture` (with origin
AS and organization per server IP) exist; DNS, the TLS handshake and the report do not yet.

## Layout

| Path | Purpose |
| --- | --- |
| `src/hartography/cli.py` | Typer CLI: options, logging setup, exit codes |
| `src/hartography/browser.py` | Launches Chromium; `BrowserUnavailableError` with an install hint |
| `src/hartography/capture.py` | Loads a page and records its HAR (no bodies) |
| `src/hartography/har.py` | Reads a HAR and summarizes it per host and per server IP |
| `src/hartography/routing.py` | Origin AS (originet, CAIDA pfx2as) and organization (CAIDA AS2Org), cached |
| `tests/routing_data.py` | Small prefix-to-AS and AS Organizations datasets for tests |
| `src/hartography/summary.py` | Summary JSON and the terminal table |
| `tests/sites.py` | Local HTTP and HTTPS sites (throwaway CA) for capture tests |
| `tests/` | pytest suite; `conftest.py` enforces exactly one kind marker per test |
| `Dockerfile` | Image on `mcr.microsoft.com/playwright/python`, pinned by tag and digest |
| `.github/` | CI, Dependabot, review brief, issue forms, ruleset JSON |

## Commands

```bash
uv sync --locked
uv run playwright install chromium
uv run ruff check . && uv run ruff format --check .
uv run mypy
uv run pytest
docker build -t hartography . && docker run --rm --ipc=host hartography doctor
```

## Conventions

- American English (US spelling) in identifiers, docs, agent instructions and the changelog.
- No code comments; NumPy-style docstrings on every public module, class and function.
- Type hints everywhere; `mypy --strict` must pass.
- `logging` with a module-level logger; `typer.echo` only for the CLI's own output.
- Fail loudly: no silent fallbacks, no swallowed exceptions. A missing browser raises
  `BrowserUnavailableError` with install instructions.
- Every test carries exactly one marker: `math` (compared against an independent computation)
  or `behaviour` (pins current behavior).
- The `playwright` pin in `pyproject.toml` and the base image tag in the `Dockerfile` move
  together. Dependabot opens them as separate PRs; the `lint` CI job fails until both match,
  because the image's browsers belong to one Playwright version.
- Tests do not reach the Internet. Pages under test are served locally.
- `CHANGELOG.md`: a bullet under `[Unreleased]` for every user-visible change.
- Every documented command is run before it is written down; example output is a real capture.
- Never push to `main`; feature branch and PR; review per `.github/REVIEW.md`; squash merge.
- Workflows: actions pinned to SHAs, `permissions: contents: read`, `uv sync --locked`.

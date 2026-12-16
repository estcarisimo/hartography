# Changelog

All notable changes to this project are documented in this file.
Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versioning: [SemVer](https://semver.org).

## [Unreleased]

### Added

- `hartography capture URL`: loads the page in headless Chromium and writes `<host>.har` (no
  response bodies) and `<host>.summary.json` with, per host, requests, bytes, server IP
  addresses and TLS version, subject, issuer and validity. Prints the same as a table. Options
  `--output-dir`, `--timeout`, `--settle`, `--ignore-https-errors` and `--force`.
- The container image has a `/out` directory owned by `pwuser` for captures.
- CI builds the image with the runner's own Docker daemon, so the build pulls nothing from
  Docker Hub and its rate limit cannot fail the `docker` job.
- Project skeleton: `src/` layout, uv lockfile, Typer CLI with `--version` and `doctor`.
- `hartography doctor` launches the full Chromium build in headless mode through Playwright and
  prints its version and executable. A missing browser and a browser that fails to start get
  different hints.
- Container image on the Playwright for Python base image (`v1.66.0-resolute`, pinned by digest),
  running as a non-root user.
- CI: ruff, mypy (strict), pytest on Python 3.12 and 3.14 with a 90 % coverage floor, pip-audit on
  the lockfile, a check that the `playwright` pin matches the base image tag, and a Docker build
  that starts Chromium inside the image.
- Community files, review brief (`.github/REVIEW.md`), Dependabot, and the `protect-main`
  ruleset as `.github/rulesets/protect-main.json`.
- Successor of the private `where-is-hosted` prototype, started with a fresh history.

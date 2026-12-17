# Changelog

All notable changes to this project are documented in this file.
Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versioning: [SemVer](https://semver.org).

## [Unreleased]

### Added

- `hartography capture` looks up the origin AS of every server IP address with
  [originet](https://github.com/estcarisimo/originet) on CAIDA's RouteViews prefix-to-AS
  snapshots, and the AS name, organization and registration country with CAIDA's AS
  Organizations dataset. The table gets an ASN column and a second table with the requests,
  bytes and share of bytes of each organization. Both datasets are downloaded on first use into
  a cache directory (`--cache-dir`, `HARTOGRAPHY_CACHE_DIR`, default `~/.cache/hartography`).
  `--no-asn` skips the lookup and `--offline` uses only cached data. If the data cannot be
  loaded, the capture still finishes and reports why.
- The summary JSON is schema 2: it adds `addresses` (per server IP, with prefix, origin ASes,
  AS name, organization and country), `organizations` (with `byte_share`) and `routing` (the
  dataset snapshots used, the error, or `null`).
- The container image keeps the routing datasets in `/cache`, writable by any user, so a named
  volume there saves the download between runs.

- README rewritten in the house style: installation with uv or pip, an options table, output
  files, development sections, a project documentation table, a BibTeX citation and related
  resources.
- CodeQL code scanning workflow for Python; it runs once the repository is public.
- `hartography capture URL`: loads the page in headless Chromium and writes `<host>.har` (no
  response bodies) and `<host>.summary.json` with, per host, requests, failed requests, bytes,
  server IP addresses and the TLS protocol (a TLS version, or QUIC for HTTP/3), subject, issuer
  and validity. Fields the browser did not report are `null`. Requests that never got a response
  count as failed and add nothing else. Prints the same as a table. Options `--output-dir`,
  `--timeout`, `--settle`, `--ignore-https-errors` and `--force`. URLs with a user name or
  password, or an invalid port, are refused, and a failed capture leaves no HAR and keeps an earlier
  one, even with `--force`.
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

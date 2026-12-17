# Security Policy

## Scope

In scope: the `hartography` CLI and package, the Dockerfile and the GitHub Actions workflows.
Vulnerabilities in Chromium or Playwright belong to their upstream projects; this project
tracks them by moving its Playwright pin and base image.

## Supported versions

Only `main`. There are no releases yet and no maintained older branches.

## Reporting a vulnerability

Please do not open a public issue. Use GitHub's private vulnerability reporting:
[Report a vulnerability](https://github.com/estcarisimo/hartography/security/advisories/new).
Only you and the maintainer can read the report.

Include what is affected, how to reproduce it, the impact, and whether it is already public. You
will get an acknowledgment within 7 days and an assessment within 14. Please allow up to 90 days
before public disclosure.

## What the tool does today

- `hartography doctor` launches headless Chromium and closes it without opening any page.
- `hartography capture` loads the URL it is given in a fresh browser profile and writes a HAR
  and a JSON summary into the output directory. Playwright starts Chromium without its own
  sandbox by default, so the container is the boundary: run captures of untrusted sites there.
  It overwrites files only with `--force`. `--ignore-https-errors` turns off certificate checks
  for that one page load.
- It sends no telemetry.

## What is in place

- `uv.lock` committed and enforced (`--locked`); `pip-audit` on the exported lockfile in CI;
  Dependabot for uv, Docker and GitHub Actions; actions pinned to commit SHAs;
  `permissions: contents: read` by default.
- CodeQL code scanning for Python (`.github/workflows/codeql.yml`) on pull requests, on pushes
  to `main` and once a week.
- Repository settings, checked with the GitHub API on 2026-12-17 (UTC): Dependabot alerts and
  security updates, secret scanning with push protection, and private vulnerability reporting
  are enabled.
- Container: official Playwright base image pinned by tag and digest, non-root user.
- Process: no direct pushes to `main` (`protect-main` ruleset), independent review of every PR
  (`.github/REVIEW.md`), CI green before merge.

# Security Policy

## Scope

In scope: the `hartography` CLI and package, the Dockerfile and the GitHub Actions workflows.
Vulnerabilities in Chromium or Playwright belong to their upstream projects; this project
tracks them by moving its Playwright pin and base image.

## Supported versions

Only `main`. There are no releases yet and no maintained older branches.

## Reporting a vulnerability

The repository is private, so GitHub's private vulnerability reporting is not available yet.
Contact the maintainer listed in `.github/CODEOWNERS` through GitHub with the subject
`[hartography security]`. Include what is affected, how to reproduce it, the impact, and whether
it is already public. You will get an acknowledgment within 7 days and an assessment within 14.
Please allow up to 90 days before public disclosure.

When the repository becomes public, private vulnerability reporting will be enabled and this
section will link to it.

## What the tool does today

- `hartography doctor` launches headless Chromium and closes it without opening any page.
- `hartography capture` loads the URL it is given in a fresh browser profile and writes a HAR
  and a JSON summary into the output directory. Playwright starts Chromium without its own
  sandbox by default, so the container is the boundary: run captures of untrusted sites there.
  It overwrites files only with `--force`. `--ignore-https-errors` turns off certificate checks
  for that one page load.
- With the AS lookup on (the default), it downloads CAIDA's public prefix-to-AS and AS
  Organizations datasets over HTTPS into the cache directory and reads them from there. It
  sends nothing about the capture to CAIDA. `--no-asn` or `--offline` keep it from going
  online for them.
- It sends no telemetry.

## What is in place

- `uv.lock` committed and enforced (`--locked`); `pip-audit` on the exported lockfile in CI;
  Dependabot for uv, Docker and GitHub Actions; actions pinned to commit SHAs;
  `permissions: contents: read` by default.
- CodeQL code scanning for Python (`.github/workflows/codeql.yml`) on pull requests and pushes
  to `main`. Code scanning on a private repository needs GitHub Code Security, so the job
  checks the repository's visibility and is skipped while it is private. A weekly scheduled run
  is added when the repository goes public, since a scheduled event does not report the
  visibility.
- To turn on in the repository settings (an owner's step): Dependabot alerts and security
  updates, secret scanning with push protection, and, when the repository is public, private
  vulnerability reporting.
- Container: official Playwright base image pinned by tag and digest, non-root user.
- Process: no direct pushes to `main` (`protect-main` ruleset), independent review of every PR
  (`.github/REVIEW.md`), CI green before merge.

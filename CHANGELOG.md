# Changelog

All notable changes to this project are documented in this file.
Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versioning: [SemVer](https://semver.org).

## [Unreleased]

### Added

- Project skeleton: `src/` layout, uv lockfile, Typer CLI with `--version` and `doctor`.
- `hartography doctor` launches headless Chromium through Playwright and prints its version and
  executable.
- Container image on the Playwright for Python base image (`v1.66.0-resolute`, pinned by digest),
  running as a non-root user.
- CI: ruff, mypy (strict), pytest with a 90 % coverage floor, pip-audit on the lockfile, and a
  Docker build that starts Chromium inside the image.
- Community files, review brief (`.github/REVIEW.md`), Dependabot, and the `protect-main`
  ruleset as `.github/rulesets/protect-main.json`.
- Successor of the private `where-is-hosted` prototype, started with a fresh history.

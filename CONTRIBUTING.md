# Contributing

Thanks for helping with hartography. Bugs and proposals go through issues; code goes through
pull requests.

## Setup

```bash
git clone https://github.com/estcarisimo/hartography.git && cd hartography
uv sync --locked
uv run playwright install chromium
uv run pre-commit install
```

The pre-commit hooks run ruff (lint and format) on the staged files and mypy (strict) on the
project.

Requirements: Python 3.12 or newer and [uv](https://docs.astral.sh/uv/).

Checks that CI runs, in the same order:

```bash
uv lock --check
uv run ruff check . && uv run ruff format --check .
uvx --from cffconvert==2.0.0 cffconvert --validate
uv run mypy
uv run pytest
uv export --locked --no-emit-project --output-file /tmp/requirements.txt
uvx pip-audit==2.10.1 --strict --require-hashes --disable-pip -r /tmp/requirements.txt
docker build -t hartography .
docker run --rm --ipc=host --security-opt seccomp=security/seccomp-chromium.json hartography doctor
```

## Tests

```bash
# All tests, with coverage
uv run pytest

# Only the tests marked math, or behaviour
uv run pytest -m math --no-cov
uv run pytest -m behaviour --no-cov
```

`pytest` enforces a 90 % coverage floor and requires every test to carry exactly one of the
markers `math` or `behaviour`. Tests never touch the Internet: captures run against a local
HTTP and HTTPS server, DNS lookups against local DNS servers, and TLS probes against local TLS
servers with throwaway CAs.

## Pull requests

- If you cannot push to this repository, fork it and open the pull request from your fork.
- Branch from `main` (`feat/...`, `fix/...`, `chore/...`); never push to `main` directly. The
  `protect-main` ruleset requires a pull request with green checks. Never force-push `main`;
  undo a merged change with a revert pull request.
- Every PR gets an independent review following `.github/REVIEW.md` and is merged only after
  `VERDICT: APPROVE` on its final commit with CI green. Merges are squash merges; the branch is
  deleted on merge.
- Open one PR at a time when PRs touch `CHANGELOG.md`.
- Add a bullet under `[Unreleased]` in `CHANGELOG.md` for user-visible changes.
- American English in identifiers, docs and the changelog. No code comments; NumPy-style
  docstrings.
- Every documented command is run before it is written down; example output is a real capture.
- Workflows pin actions to commit SHAs and keep `permissions: contents: read`.

## Ethics of measurement

Hartography loads real websites. Keep it to one visit per site at a low rate, never bypass
logins or paywalls, and never commit a HAR or report that holds cookies, tokens or personal
data.

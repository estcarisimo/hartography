# Instructions for coding agents

Read this before changing anything. `CLAUDE.md` includes this file.

## What this is

A Python CLI that loads a website in headless Chromium (Playwright), captures its HAR, and
reports where it is hosted. It is alpha, at 0.1.0: `--version`, `doctor` and `capture` (with AS,
organization, provider, control and DNS lookups, TLS probes and an opt-in walk of internal pages)
and `report` exist.

## Layout

| Path | Purpose |
| --- | --- |
| `src/hartography/__init__.py` | Package version |
| `src/hartography/__main__.py` | `python -m hartography` |
| `src/hartography/cli.py` | Typer CLI: options, logging setup, exit codes |
| `src/hartography/browser.py` | Launches Chromium, sandbox on; `BrowserUnavailableError` with a hint |
| `src/hartography/capture.py` | Loads a page, or walks its internal pages, and saves the sanitized HAR |
| `src/hartography/walk.py` | Link rules, `robots.txt`, the breadth-first frontier and the walk record |
| `src/hartography/har.py` | Reads a HAR, sanitizes it and summarizes it per host |
| `src/hartography/as2org.py` | Downloads, caches and reads CAIDA AS2Org (AS → organization) |
| `src/hartography/borges.py` | Downloads, checks, caches and reads the Borges run archive (AS → merged organization) |
| `src/hartography/routing.py` | IP → AS with `originet`; requests and bytes per organization |
| `src/hartography/networks.toml` | Known networks: ASes, control category, provider rules, sources |
| `src/hartography/rules.py` | Reads and checks `networks.toml` |
| `src/hartography/providers.py` | CDN or cloud of each request, with its evidence and conflicts |
| `src/hartography/control.py` | Country of the site; state, global, local or foreign networks |
| `src/hartography/dns.py` | CNAME chain, A, AAAA, TTLs and zone of each host, per resolver |
| `src/hartography/tls.py` | Own TLS handshakes: certificate, validation and versions per server |
| `src/hartography/lookups.py` | ASes of the addresses that DNS and the TLS probes gave, apart from the HAR |
| `src/hartography/summary.py` | Summary JSON and the terminal tables |
| `src/hartography/report.py` | Reads a summary and decides what the report shows |
| `src/hartography/render.py` | Report to HTML with Jinja2, HTML to PDF with Chromium |
| `src/hartography/templates/report.html` | The report's page and its styles |
| `tests/sites.py` | Local HTTP, HTTPS and TLS servers with throwaway CAs |
| `tests/nameservers.py` | Local DNS servers for DNS tests |
| `tests/routing_data.py` | Synthetic pfx2as, AS2Org and Borges files for routing tests |
| `tests/rules_data.py` | Synthetic `networks.toml` for provider and control tests |
| `tests/report_data.py` | Synthetic captures for report tests |
| `tests/` | pytest suite; `conftest.py` enforces exactly one kind marker per test |
| `Dockerfile` | Image on `mcr.microsoft.com/playwright/python`, pinned by tag and digest |
| `.github/workflows/pypi.yml` | Uploads the sdist and wheel to PyPI from a `v*` tag on `main`, or to TestPyPI by hand |
| `.github/scripts/check-release-tag.sh` | Checks that a release tag is on `main` and names the package version, for both publish workflows |
| `.github/scripts/check-dist.sh` | Checks what the sdist and the wheel hold, and that the wheel installs |
| `.github/workflows/publish.yml` | Pushes the multi-arch image to `ghcr.io/estcarisimo/hartography` from `main` and `v*` tags |
| `.github/scripts/check-image.sh` | Offline checks of a built image, shared by CI and the publish workflow |
| `security/` | seccomp and AppArmor profiles that let Chromium start its sandbox |
| `docs/` | Reference, one topic per file: options, walking internal pages, attribution, providers and control, report, DNS, TLS probes, output files, sandbox, container image, releasing. Its other pages include root files for the site |
| `mkdocs.yml` | The documentation site; its `llmstxt` plugin writes `llms.txt` and `llms-full.txt` |
| `mkdocs_hooks.py` | Page descriptions from `llmstxt.sections`, and the home page's JSON-LD from `CITATION.cff` |
| `overrides/` | Theme templates: titles, Open Graph and Twitter card tags, and a repository link that calls no API |
| `.github/scripts/check_site.py` | Checks the built site's crawler and agent files and each page's metadata, for CI and `pages.yml` |
| `context7.json` | Context7's index of `docs/` and the rules it gives to coding agents |
| `.github/workflows/pages.yml` | Builds the site from `main` and deploys it to GitHub Pages |
| `.github/` | CI, Dependabot, review brief, issue forms, ruleset JSON |

## Commands

```bash
uv sync --locked
uv run playwright install chromium
uv run ruff check . && uv run ruff format --check .
uv run mypy
uv run pytest
docker build -t hartography .
docker run --rm --ipc=host --security-opt seccomp=security/seccomp-chromium.json hartography doctor
uv run --locked --only-group docs mkdocs build --strict
.github/scripts/check_site.py site
```

## Conventions

- American English (US spelling) in identifiers, docs, agent instructions and the changelog.
- No code comments; NumPy-style docstrings on every public module, class and function.
- Type hints everywhere; `mypy --strict` must pass.
- `logging` with a module-level logger; `typer.echo` only for the CLI's own output.
- Fail loudly: no silent fallbacks, no swallowed exceptions. A missing browser raises
  `BrowserUnavailableError` with install instructions.
- Chromium always runs with its sandbox: never add `--no-sandbox` or an unsandboxed fallback.
- No saved file holds cookies, credentials or bodies. Chromium's raw recording stays in a private
  temporary directory; only the document that `har.sanitize` cleaned reaches the output directory.
- Every test carries exactly one marker: `math` (compared against an independent computation)
  or `behaviour` (pins current behavior).
- The `playwright` pin in `pyproject.toml` and the base image tag in the `Dockerfile` move
  together. Dependabot opens them as separate PRs; the `lint` CI job fails until both match,
  because the image's browsers belong to one Playwright version.
- Tests do not reach the Internet. Pages under test are served locally. `conftest.py` replaces
  `hartography.cli.load_routing` with synthetic data, the CLI's default resolvers with a local DNS
  server, and every TLS probe that would leave the machine with one to a local server, in every
  test.
- A walk (`--depth`) follows `<a>` and `<area>` links of the first page's origin only, honors
  `robots.txt` (RFC 9309), loads each page once in a new context, pauses between pages and stops
  at its caps or on a 429. It never submits a form or logs in. `docs/walk.md` has the rules.
- Attribution is per HAR entry, by the entry's own server address, never by a later DNS lookup.
  What the data does not say is reported as unknown; `docs/attribution.md` has the rule.
- A provider comes from the address. Names and headers only suggest one, and conflicts are reported.
- Every entry and rule in `networks.toml` has a public source that was opened on its `checked` day;
  leave out what cannot be sourced. Bump `version` on every change. `regional` needs a list entry.
- DNS results describe DNS only. No resolver stands in for another: each failure is recorded for
  the resolver it happened to.
- `tls` in the summary is what Chromium saw; `tls_probes` is Hartography's own handshake. Never fill
  one from the other. A certificate that fails validation is described, never reported as valid.
- The report comes from the summary alone. Every string in it is untrusted: leave Jinja2's autoescape
  and the `visible` finalizer on, add no scripts, links or `safe` filter, and print no resolver
  address or query string. What does not fit is counted, never dropped in silence.
- Report examples in the repository or in a PR are synthetic, never a real site with its providers.
- CAIDA data never goes into the repository, the image or the package: its terms grant use, not
  redistribution. The same goes for Borges, whose files hold names from CAIDA and PeeringDB.
  `check-image.sh` and `check-dist.sh` fail on a file named like one of their datasets.
- `--org-source` chooses who names the organizations, AS2Org by default. AS names, registration
  countries and control always come from AS2Org. No source replaces another or fills its gaps.
- The image is built and tested for `linux/amd64` and `linux/arm64` on native runners. Only
  `publish.yml` pushes it, from `main` or a `v*` tag on `main`, never from a pull request or a
  machine. It tags only a digest that passed `check-image.sh` after the push.
  `packages: write` and the attestation permissions belong to its jobs alone.
- Only `pypi.yml` uploads the package: to PyPI from a `v*` tag on `main`, to TestPyPI from a manual
  run on `main`. It uses Trusted Publishing, with no token. `id-token: write` belongs to its upload
  jobs alone, and the PyPI job runs in the `pypi` environment. `docs/releasing.md` has the steps.
- The image holds `security/seccomp-chromium.json` at `/usr/share/hartography/`, so a user without a
  clone runs the profile of the same commit. Change the profile in `security/` only.
- `CHANGELOG.md`: a bullet under `[Unreleased]` for every user-visible change.
- A rule in `context7.json` states a fact of `main`. Change it with the code or doc it describes.
- The documentation site loads nothing from other hosts: no web fonts, badges, scripts or trackers.
- The README stays short: what a newcomer needs up to a first capture. Reference detail goes in
  `docs/`, one topic per file, linked from the README.
- Every documented command is run before it is written down; example output is a real capture.
- No unmeasured claims: publish a performance or accuracy figure only with the script, data,
  parameters, hardware and commit that produced it.
- Never push to `main`; feature branch and PR; review per `.github/REVIEW.md`; squash merge.
- Workflows: actions pinned to SHAs, `permissions: contents: read`, `uv sync --locked`.

# Changelog

All notable changes to this project are documented in this file.
Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versioning: [SemVer](https://semver.org).

## [Unreleased]

## [0.1.1] - 2026-12-23

### Added

- `capture --org-source borges` shares requests and bytes out by the organizations of Borges, which
  merges the sibling ASes that AS2Org keeps apart and can also merge unrelated companies. The names
  that it merged are shown on the terminal, in the summary and in the report. AS2Org is still the
  default, and gives AS names, registration countries and control with either source.
- The documentation site has a description, Open Graph and Twitter card tags on every page, JSON-LD
  about the software and its papers on the home page, a `robots.txt`, and a link to `llms.txt` in
  the footer.
- If Chromium reported no server address for a host, the terminal and the report show the ASes of the
  addresses that DNS and Hartography's own TLS handshake gave for it, in a table of their own. They
  count in no share. The summary has them under each host's `lookup_addresses`.

### Fixed

- An AS without an organization in AS2Org is shown by its number, such as `AS64501 (unknown
  organization)`, in its own row. The report put it under `Unknown` and left the number out.
- A response that was cut, aborted or still open when the capture ended keeps its server address and
  its TLS details. Playwright leaves both out of the HAR, so its AS read as unknown.
- The terminal's tables spell out control and invisible characters in names, such as `\u0094`, as the
  report does.
- An HTTP error without a body, or a 401 that asks for a password, no longer fails the capture. Its
  status, server address and AS are reported. In a walk, `status` has its status and `error` is `null`.

### Security

- The user name and the password of a URL, as in `https://user:password@example.com/`, are removed
  from the saved HAR and from `final_url` in the summary. A redirect, a link or a subresource could
  put them there. A HAR or a summary that an earlier version saved can still have them.

### Changed

- The summary's `schema` is 4. Schema 3 added `lookup_addresses` to each host and gave every AS
  without an organization its own record. Schema 4 says in `routing` which dataset named the
  organizations (`source` in `as_to_organization`) and which AS2Org release gave AS names and
  countries (`as_registration`), and organizations have `other_names`. `hartography report` still
  reads schemas 1 to 3.
- The report's table of hosts shows the AS next to the organization, and an unknown control lists its
  networks. The warning on an error page says that the site's normal page can use other networks.
- If Chromium received no bytes, the report's main answer names the network that answered the most
  requests.
- Hartography depends on `arro3-core` and `arro3-io`, which read the Parquet files of Borges.
- Pages of the documentation site have titles that name what they cover, such as "Chromium sandbox,
  seccomp and AppArmor". Their addresses are the same.
- The documentation site no longer loads fonts from Google, badge images or data from GitHub's API.

## [0.1.0] - 2026-12-18

The first release, on PyPI as `hartography` and on GHCR as `0.1.0` and `latest`.

### Security

- The saved HAR is sanitized: `Cookie`, `Set-Cookie`, `Authorization` and `Proxy-Authorization`
  headers, the `cookies` lists and the request's `postData` (submitted form fields) are removed.
  Chromium's raw recording never enters the output directory.
- Chromium runs with its sandbox on, and fails with a hint when the sandbox cannot start; there is
  no unsandboxed fallback. In Docker, pass
  `--security-opt seccomp=security/seccomp-chromium.json`; on Ubuntu 23.10 and later without
  Docker, install `security/apparmor-chromium`.

### Changed

- The sdist holds the package, the sandbox profiles and the project files, no longer the tests or
  the workflows. CI fails if the wheel or the sdist holds any other file, or a file named like a
  CAIDA dataset.
- The missing-browser hint names the install command after `uv tool install`, after `pipx install`
  and in a clone.
- The status is alpha.
- The container image no longer holds uv's download cache, 205 MB unpacked. Its compressed size went
  from 1.29 GB to 1.22 GB on `linux/amd64` and from 1.27 GB to 1.20 GB on `linux/arm64`.
- The README is shorter. Its reference detail is in `docs/`: options, AS and organization
  attribution, DNS lookups, TLS probes, output files and the Chromium sandbox. The hint for a
  sandbox that cannot start names `docs/chromium-sandbox.md`.

### Fixed

- `hartography capture` no longer passes an error page off as the site. It prints the HTTP status of
  the page and, from 400 up, a warning that the tables describe the error page the server returned.
  The summary JSON gains `page_status`, which is `null` if Chromium reported none. The HAR and the
  summary are still written, and the exit code is still 0.
- The container image works with any non-root `--user`. Chromium failed to start for a user ID that the
  base image does not define, because it had no writable home directory.

### Added

- `uv tool install hartography --with-executables-from playwright` or `pipx install hartography`
  installs the package from PyPI. `.github/workflows/pypi.yml` uploads it with Trusted Publishing
  when a `v*` tag on `main` is pushed, the same tag that publishes the image.
  The README on PyPI links to the documentation site.
- A documentation site at https://estcarisimo.github.io/hartography/, built from `docs/` with MkDocs
  and deployed from `main`. It has `llms.txt` and `llms-full.txt` for language models, generated on
  every build. `context7.json` tells Context7 what to index and gives coding agents rules about the
  tool. `pyproject.toml` links the site and the issue tracker.
- A walk (`capture --depth`) no longer follows links whose path starts with `/cdn-cgi/`, which
  Cloudflare serves on every site it proxies. A capture of a Cloudflare site spent one of its page
  slots on `/cdn-cgi/content`. The summary counts these links as `cdn_cgi` in `links_skipped`, and
  the terminal and the report count them too. The summary stays at schema 2. `hartography report`
  reads summaries without the new key. See `docs/walk.md`.
- `hartography capture --depth N` also loads the pages that the page links to, breadth first, up to
  `N` links away. It follows `<a>` and `<area>` links of the same origin only (scheme, host name and
  port), loads each page once in a new browser context, honors `robots.txt` as RFC 9309 reads it,
  waits `--pause` seconds (5 by default, at least 1) before each page, loads at most `--max-pages`
  pages (10 by default) and stops if the site answers 429. A page that fails is recorded and the
  walk goes on. The HAR holds every page, and every table and the report add up all of them. The
  summary JSON goes to schema 2 and gains `walk`, which is `null` without `--depth`: the pages with
  their depth and status but no query string, why the walk stopped, and counts of the pages and
  links that were left out. `hartography report` reads schemas 1 and 2, and after a walk it says how
  many pages the numbers cover. Without `--depth` the capture is as before. See `docs/walk.md`.
- The container image is built for `linux/amd64` and `linux/arm64`, and each commit on `main` is
  published as `ghcr.io/estcarisimo/hartography:main`, with a `sha-<commit>` tag and a build
  provenance attestation. Release tags `v<version>` will publish `<version>`, and `latest` for a
  version without a suffix. The image holds its seccomp profile at
  `/usr/share/hartography/seccomp-chromium.json`, so it runs without a clone. See
  `docs/container.md`.
- `hartography report <host>.summary.json` writes a one-page report that says where the site is hosted,
  as a self-contained HTML file and an A4 PDF, from an earlier capture and without the network.
  `hartography capture --report` writes it right after the capture. It opens with who served most of
  the bytes, warns if the page is an error page, and counts what it leaves out. It shows no query
  strings and no resolver addresses. See `docs/report.md`.
- `hartography capture` says which CDN or cloud served each request and who controls the network behind
  it, from a list of networks that ships with the package. The provider comes from the server's
  address; CNAME targets, host names and response headers that point to another one are shown as
  suggestions. Control is `state`, `global`, `local`, `regional`, `foreign_not_classified` or
  `unknown`, and is not the location of the servers. `--site-country` sets the country that the site
  serves; without it, the page's country-code domain does, unless that domain is used generically. The
  summary JSON gains `rules`, `site_country`, `providers` and `control`, and the last two per host.
  **The list is incomplete**: a network that is missing from it can still be state-owned. See
  `docs/providers-and-control.md`.
- `hartography capture` makes its own TLS handshakes with the page's HTTPS servers, at the address
  Chromium used, and shows the result in the `PROBE` column: days until the certificate expires, or
  why it is not valid (expired, not yet valid, self-signed, unknown issuer, name mismatch), or how
  the connection failed. The summary JSON gains `tls_probes` (the trust store and how the probes
  ended) and, per host, `tls_probes`: issuer and its organization, validity, number of SAN entries,
  negotiated version and whether TLS 1.2 and 1.3 are accepted. Chromium's `tls` is unchanged.
  Servers whose certificate Chromium rejected are included. Validation uses OpenSSL's default trust
  store, not Chromium's; without CA certificates the command stops before loading the page. **This
  opens one to three extra connections to each server**; `--no-tls-probe` turns it off and
  `--tls-timeout` sets the wait.
- `hartography capture` looks up the DNS of every host of the page through the system's resolver,
  Cloudflare, Google and Quad9: the CNAME chain, A and AAAA records with their TTLs, and the
  zone that holds the name with its nameservers. It prints a DNS table and says whether the
  resolvers returned the same addresses. Missing names, missing records, SERVFAIL, timeouts and
  other errors are told apart, and no resolver stands in for another. A resolver that times out
  8 times in a row is not asked again, which is logged and recorded. The summary JSON gains `dns`
  (the resolvers and how their lookups ended) and, per host, `dns`. Server addresses and
  organization shares still come only from the HAR. **The page's host names are sent to those
  resolvers**; `--no-dns` turns the lookups off, `--dns-resolver` chooses the resolvers and
  `--dns-timeout` sets the wait for each reply.
- `hartography capture` looks up the AS number and organization of every server IP address, with
  `originet` on CAIDA's prefix-to-AS snapshots and with CAIDA's AS2Org, and prints the share of
  requests and bytes per organization. Each request is attributed by the address that answered
  it; addresses without a covering prefix, AS numbers without an organization and prefixes
  announced by several organizations are reported as such, never guessed. AS names and the
  country where each organization is registered (not where its servers are) are shown too. The
  summary JSON gains `routing` (the snapshots used), `organizations` and, per host, `addresses`.
  The data is downloaded once, before the page is loaded. If CAIDA cannot be reached, the newest
  cached data is used, with a warning and `update_check: failed` in the summary; with no cached
  data the command stops. Options `--no-routing`, `--routing-date`, `--routing-offline` and
  `--cache-dir` (also `HARTOGRAPHY_CACHE_DIR`).
- The container image keeps routing data in `/cache`, writable by any user.
- README rewritten in the house style: installation with uv or pip, an options table, output
  files, development sections, a project documentation table, a BibTeX citation and related
  resources.
- CodeQL code scanning workflow for Python, on pull requests, pushes to `main` and once a week.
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
- MIT license. The wheel and the container image include the `LICENSE` file.
- README introduction with the origin of the project, and the PAM 2026 paper in the README
  citation and `CITATION.cff`.
- Vulnerabilities are reported through GitHub's private vulnerability reporting (`SECURITY.md`).
- Successor of the private `where-is-hosted` prototype, started with a fresh history.

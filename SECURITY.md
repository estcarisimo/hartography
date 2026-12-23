# Security Policy

## Scope

In scope: the `hartography` CLI and package, the Dockerfile and the GitHub Actions workflows.
Vulnerabilities in Chromium or Playwright belong to their upstream projects; this project
tracks them by moving its Playwright pin and base image.

## Supported versions

The latest release and `main`. There are no maintained older branches.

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
  and a JSON summary into the output directory. It overwrites files only with `--force`.
  `--ignore-https-errors` turns off certificate checks for that one page load.
- Every command starts Chromium with its sandbox on. There is no option to turn it off and no
  fallback: if the sandbox cannot start, the command fails. In the container the sandbox needs
  `security/seccomp-chromium.json`, which is Docker's default seccomp profile plus permission to
  create user namespaces. That opens more of the host's kernel to code in the container than the
  default profile does; in exchange, a page's renderer runs in its own namespaces with
  Chromium's stricter seccomp filter. `security/apparmor-chromium` gives the same permission, on
  Ubuntu hosts, to Playwright's Chromium only.
- The saved HAR has no bodies, no submitted form data, no cookies and no `Cookie`, `Set-Cookie`,
  `Authorization` or `Proxy-Authorization` headers. Chromium's unsanitized recording is written
  to a temporary directory that only the current user can read, and deleted when the capture
  ends or fails; a process killed with `SIGKILL` can leave it there. The user name and the
  password of a URL are removed from request URLs, `redirectURL`, page titles and the other headers.
  `docs/output.md` lists the passwords that this step misses in titles and in some headers.
  Paths, query strings and the rest of those headers are kept as they are, so a token in a query
  string or in a custom header stays in the HAR.
- Unless `--no-routing` or `--routing-offline` is given, `hartography capture` also downloads
  public datasets over HTTPS from `publicdata.caida.org` (prefix-to-AS through `originet`, and
  AS2Org) before it loads the page. CAIDA sees the request's IP address and which files were
  fetched; addresses and hosts from the capture are looked up locally and never sent. The files
  are kept in the cache directory (`~/.cache/hartography`, `--cache-dir` or
  `HARTOGRAPHY_CACHE_DIR`). CAIDA publishes no current checksums, so their integrity rests on TLS;
  the summary records the SHA-256 of the AS2Org file. With `--org-source borges` it also downloads
  the Borges run archive from `huggingface.co`, which redirects large files to download servers
  under `hf.co`. They see the same things. The files are checked against the digests that
  Hugging Face lists. In the container image `/cache` is writable by any user, with the sticky bit
  set.
- Unless `--no-dns` is given, `hartography capture` looks up every host name the page requested,
  after the page has loaded, through the system's resolver, Cloudflare (`1.1.1.1`), Google
  (`8.8.8.8`) and Quad9 (`9.9.9.9`). The queries are plain DNS over UDP or TCP port 53, not
  encrypted: those operators and anyone on the path can see the host names and parent domains,
  and the address they came from. That includes internal host names, if the page uses them.
  Hosts that are IP addresses and names under `localhost` are not looked up. URLs, paths and
  page content are never sent. `--dns-resolver` replaces the list, so `--dns-resolver system`
  asks only the system's own resolver.
- Unless `--no-tls-probe` is given, `hartography capture` opens one to three extra TCP connections
  to each HTTPS server the page used, after the page has loaded, and makes a TLS handshake on each.
  The server sees the same address as for the page load, and anyone on the path can see the host
  name (SNI). No HTTP request is sent. Some of these handshakes accept any certificate, in order to
  describe the ones that fail validation; nothing is sent over them. If Chromium rejected a
  server's certificate, its host name is resolved again with the system's resolver, even with
  `--no-dns`.
- `hartography report`, and `capture --report`, read the JSON summary and write an HTML file and a PDF.
  They open no network connections. Text from the page, DNS and certificates is escaped, the HTML
  has no scripts and a content security policy that forbids scripts and requests, and Chromium prints
  the PDF offline with scripts off. The report leaves out query strings and the addresses of the DNS
  resolvers.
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
- Container: official Playwright base image pinned by tag and digest, non-root user,
  Chromium's sandbox on. Only `.github/workflows/publish.yml` pushes the image, from `main` or a
  `v*` tag on `main`. It tags only a digest that passed its checks after the push, and attests its
  build provenance.
- Process: no direct pushes to `main` (`protect-main` ruleset), independent review of every PR
  (`.github/REVIEW.md`), CI green before merge.

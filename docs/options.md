# Commands, options and exit codes

These commands run `hartography` as PyPI installs it. In a clone, put `uv run` in front of them.

| Command | What it does |
| --- | --- |
| `hartography --version` | Prints the version |
| `hartography --help` | Prints the help |
| `hartography doctor` | Launches headless Chromium and prints its version and executable |
| `hartography capture <url>` | Loads a page, saves its HAR and a summary, and prints the tables |
| `hartography report <summary>` | Writes the [report](report.md) of an earlier capture from its summary, without loading the page |

`python -m hartography` runs the same program. To log debug messages to stderr, put `-v` or
`--verbose` before the command: `hartography -v capture example.com -o out`.

## Capture options

`capture` takes a full URL or a bare host name, which gets `https://`.

| Option | Default | What it does |
| --- | --- | --- |
| `-o`, `--output-dir` | current directory | Where the [HAR and the summary](output.md) go |
| `--timeout` | 30 | Seconds to wait for each page's load event |
| `--settle` | 2 | Seconds to keep recording after each load event |
| `--ignore-https-errors` | off | Load a page whose certificate Chromium rejects |
| `--depth` | 0 | [Follow links](walk.md) to pages of the same origin, up to this many links away |
| `--max-pages` | 10 | Load at most this many pages, the first one included |
| `--pause` | 5 | Seconds to wait before each page after the first, at least 1 |
| `--force` | off | Overwrite an earlier capture of the same host |
| `--no-routing` | off | Do not look up [AS numbers and organizations](attribution.md), nor [providers and control](providers-and-control.md) |
| `--org-source` | `as2org` | Dataset that maps ASes to organizations: `as2org` or [`borges`](attribution.md#borges-instead-of-as2org) |
| `--routing-date` | newest | Use the newest routing data on or before this day (`YYYY-MM-DD`) |
| `--routing-offline` | off | Use only routing data that is already cached |
| `--cache-dir` | `~/.cache/hartography` | Where the routing data is kept; also `HARTOGRAPHY_CACHE_DIR` |
| `--site-country` | from the page's domain | [Country that the site serves](providers-and-control.md#the-country-of-the-site), as a two-letter ISO code |
| `--no-dns` | off | Do not look up the [DNS records](dns.md) of the page's hosts |
| `--dns-resolver` | all four | `system`, `cloudflare`, `google`, `quad9` or an IP address; repeat it for several |
| `--dns-timeout` | 3 | Seconds to wait for each DNS reply |
| `--no-tls-probe` | off | Do not open [extra TLS connections](tls.md) to the page's HTTPS servers |
| `--tls-timeout` | 5 | Seconds to wait for each connection and each handshake of the TLS probes |
| `--report` | off | Also write the [report](report.md), as HTML and PDF |

These options cannot be combined:

- `--no-routing` with `--org-source`, `--routing-date`, `--routing-offline` or `--site-country`
- `--no-dns` with `--dns-resolver` or `--dns-timeout`
- `--no-tls-probe` with `--tls-timeout`
- `--max-pages` or `--pause` without `--depth 1` or more

Chromium refuses a page whose certificate it does not trust (expired, self-signed, wrong
name), and the capture then fails. Add `--ignore-https-errors` to load such a page anyway. Its
TLS details still show who signed the certificate.

## Report options

`report` takes the path of a `<host>.summary.json` file.

| Option | Default | What it does |
| --- | --- | --- |
| `-o`, `--output-dir` | the summary's directory | Where the HTML and the PDF go |
| `--force` | off | Overwrite an earlier report |

## When the page is an error

`capture` prints the HTTP status of the page below its URLs. If the status is 400 or higher, it
also prints a warning: the tables describe the error page the server returned, not the site's
normal page. The status does not say why. A block on automated browsers, a rule for your IP address
or country, and an outage can look the same.

The HAR and the summary are still written, because they record what the server sent, and the exit
code is 0. A script should read [`page_status`](output.md#hostsummaryjson) in the summary.

Chromium does not load an error that has no body, or a 401 that asks for a password. The capture still
succeeds. It keeps the status, the server's address and its AS, with 0 bytes received.

If no server answers the page's request, for example because the connection is reset or the TLS
handshake fails, the capture fails with exit code 1 and writes no files.

## Examples

```bash
# A full URL; the files are still named after the host
hartography capture https://www.example.com/path -o out

# Keep recording for 5 s after the load event, wait up to 60 s for it
hartography capture https://www.example.com/ -o out --force --settle 5 --timeout 60

# Overwrite an earlier capture of the same host
hartography capture example.com -o out --force

# Do not look up AS numbers and organizations; no routing data is downloaded
hartography capture example.com -o out --force --no-routing

# Use the newest routing data on or before a day
hartography capture example.com -o out --force --routing-date 2026-11-30

# Share traffic out by the organizations of Borges, which merges sibling ASes
hartography capture example.com -o out --force --org-source borges

# Use only routing data that an earlier run downloaded
hartography capture example.com -o out --force --routing-offline

# Say which country the site serves, to tell local networks from foreign ones
hartography capture example.com -o out --force --site-country US

# Do not send the page's host names to any DNS resolver
hartography capture example.com -o out --force --no-dns

# Ask only the system's resolver, or choose others by name or IP address
hartography capture example.com -o out --force --dns-resolver system
hartography capture example.com -o out --force --dns-resolver quad9 --dns-resolver 1.0.0.1

# Do not open extra TLS connections to the page's servers
hartography capture example.com -o out --force --no-tls-probe

# Wait longer for servers that are slow to answer the TLS probes
hartography capture example.com -o out --force --tls-timeout 10

# Load the page and the pages of the same origin that it links to
hartography capture example.com -o out --force --depth 1

# Go two links deep, load at most 20 pages, and wait 10 s before each page
hartography capture example.com -o out --force --depth 2 --max-pages 20 --pause 10

# Write the report too, or write it later from the summary
hartography capture example.com -o out --force --report
hartography report out/example.com.summary.json --force
```

## Exit codes

- **0**: the command finished. Failed DNS lookups, failed TLS probes, a page that answers with an
  [HTTP error](#when-the-page-is-an-error) and a page of a [walk](walk.md) that fails do not change
  the exit code.
- **1**: the command failed, and the message says why:
  - Chromium or its [sandbox](chromium-sandbox.md) did not start, or the page did not load.
  - An earlier capture or report of the same host exists and `--force` is not given.
  - There is no usable [routing data](attribution.md#snapshots-and-the-cache).
  - The system has no [DNS resolver](dns.md#failures-and-limits).
  - The [trust store](tls.md#trust-store) for the TLS probes is empty.
  - The summary given to `report` cannot be read, or its `schema` is not supported.
  - Chromium could not print the report, or its files could not be written. With `capture --report`, the HAR and the summary are kept.
- **2**: the URL or an option is not valid, or the summary file does not exist.

The page is not loaded if an earlier file, the routing data, the resolver or the trust store is the
reason.

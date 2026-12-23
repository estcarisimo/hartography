# Output files: HAR and summary JSON

`hartography capture` writes two files. They are named after the host, and after the port too when
the URL has one. With `--report`, or from `hartography report`, there are two more: the
[report](report.md) as HTML and as PDF. A failed capture writes no HAR and leaves an earlier capture of the same host as
it was, even with `--force`.

## `<host>.har`

The sanitized HAR. With [`--depth`](walk.md), it holds every page that was loaded, each one under
`log.pages` with its requests under `log.entries`. Response bodies and submitted data (`postData`)
are left out, the `cookies` lists are empty, and the `Cookie`, `Set-Cookie`, `Authorization` and
`Proxy-Authorization` headers are removed. The user name and the password of a URL, as in
`https://user:password@example.com/`, are removed from request URLs, `redirectURL`, page titles and
the headers that are kept, such as `Location` and `Referer`. Other headers, sizes, server IPs and TLS
details are kept. Hartography adds the server IP and the TLS details of a response that did not finish, because
[Playwright leaves them out](attribution.md#where-the-address-comes-from).

> **Before you share a HAR, look through it.** Paths, query strings and custom headers are kept, so a
> token that a site puts in a query string or in a header such as `X-Api-Key` is still there. A path or
> a query string can also hold another URL with its password.
>
> In page titles, and in headers other than `Location`, `Content-Location` and `Referer`, Hartography
> looks for URLs inside the text. A password stays there if it has an unencoded space, tab, `"`, `<` or
> `>`, or if the URL has no slashes after its scheme, as in `https:user:password@example.com`. If an
> `@` follows a URL's host without a space or a slash between them, as in
> `https://a.example,me@b.example`, the text before the `@` is removed too.

## `<host>.summary.json`

- **`schema`** is 4. Schema 1 had no `walk`. Schema 2 had no `lookup_addresses`, and its
  `organizations` had one record for all the ASes without an organization. Schema 3 had no `source`,
  `as_registration` or `other_names`, and its organizations always came from AS2Org.
  `hartography report` reads all four.
- **`page_status`** is the HTTP status of the page at `final_url`, after redirects. Statuses of
  subresources and iframes are only in the HAR. If it is 400 or higher, the rest of the summary
  describes the [error page](options.md#when-the-page-is-an-error) the server returned.
- **`walk`** is `null` unless [`--depth`](walk.md) is 1 or more. Then it has the limits
  (`max_depth`, `max_pages`, `pause`), the `origin` whose links were followed, `robots_txt` and
  one record per page in the order they were loaded. A page has its `url`, `final_url`, `depth`,
  `status`, `error` (why it did not load, such as `ERR_CONNECTION_REFUSED` or `timeout`), the
  number of `links` read on it, and its requests, failed requests and bytes. The URLs have no query
  string or fragment, and `query_removed` says whether one was left out. The path stays, so check
  it before you share the summary: some sites put a token in the path. `stopped_by` is `depth`,
  `max_pages`, `too_many_requests` or `null`. `not_visited` and `links_skipped` count what was left
  out, with every reason and zeros included. A summary written before the `cdn_cgi` reason was added
  has no `cdn_cgi` key, and `hartography report` reads it as zero.
- **Every other field adds up all the pages.** With a walk, the hosts, organizations, providers,
  control, DNS and TLS probes cover every page that was loaded. `url`, `final_url` and
  `page_status` are those of the first page. The URLs keep their query string, but no user name or
  password.
- **One record per host** has requests, failed requests, bytes, server IPs, TLS details and, under
  `addresses`, the prefix, origin ASes and organizations of each IP. Requests that never got a
  response count as failed only. A 403 or a 500 is a response, so it does not count as failed.
- **`organizations`** has the requests, bytes and shares (fractions from 0 to 1) per
  [organization](attribution.md). ASes without an organization have one record per set of origin ASes.
  `other_names` has the names that Borges merged into an organization, and is empty with AS2Org.
- **`routing`** has the snapshots used, with their dates and URLs, and `update_check`.
  `as_to_organization` is the dataset that names the organizations, and its `source` is `as2org` or
  `borges`. `as_registration` is the AS2Org release that gives AS names and registration countries.
  With AS2Org, the two are the same release.
- **`providers`** and **`control`** have the requests, bytes and shares per
  [provider and per control category](providers-and-control.md). Those of each host also have the
  evidence for the provider. `site_country` is the country that `local` refers to, and `rules`
  identifies the list that was used.
- **The host's `dns`** has each resolver's CNAME chain, addresses, TTLs, zone and nameservers, with
  the UTC time of each query, and `a_differs` and `aaaa_differs`. Hosts that are not DNS names have
  the reason under `skipped`.
- **The top-level `dns`** lists the [resolvers](dns.md) and how their lookups ended.
- **The host's `tls_probes`** has the results of [Hartography's own handshakes](tls.md), one per
  port. The TLS details above are Chromium's.
- **The host's `lookup_addresses`** has the prefix, origin ASes and organizations of each address that
  DNS or a TLS probe gave, whether or not Chromium used it. `sources` says which: `dns`, `tls_probe`
  or both. They are [in no share](attribution.md#where-the-address-comes-from).
- **The top-level `tls_probes`** has the trust store, the timeout and how the probes ended.

Fields the browser did not report are `null`. With `--no-routing`, so are the routing, provider and
control fields and `lookup_addresses`. The DNS fields are `null` with `--no-dns`, and the `tls_probes`
fields with `--no-tls-probe`.

## The `TLS` column

The terminal table shows the TLS protocol and the certificate issuer of each host, as Chromium saw them. The protocol is
a TLS version or `QUIC`. `QUIC` means the response came over HTTP/3: Chromium reports the
connection's protocol, and for HTTP/3 that is QUIC (which carries TLS 1.3) rather than a TLS
version. Chromium does not use HTTP/3 on every run, so the same host can show `TLS 1.3` in another.

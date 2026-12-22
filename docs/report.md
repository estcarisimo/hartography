# HTML and PDF report

The report is one page that says where a website is hosted. It is written twice: as an HTML file that
works on its own, and as a PDF on A4 paper.

```bash
# Capture a page and write its report
hartography capture example.com -o out --report

# Write the report of an earlier capture, without loading the page again
hartography report out/example.com.summary.json
```

Both commands write `<host>.report.html` and `<host>.report.pdf`. The second one puts them next to
the summary, or in `--output-dir`. Everything in the report comes from the
[summary](output.md#hostsummaryjson). Making it uses no network.

## What it shows

1. **The main answer**: the organization that served the most bytes, and its share. An AS without an
   organization is named by its number. If more bytes are unattributed than any of them served, the
   sentence says that first.
   After a [walk](walk.md), the answer is about the bytes of every page, and `Pages` comes first
   among the numbers. A note below them says which origin was walked, how deep, how each page
   ended, why the walk stopped, what `robots.txt` allowed and what was left out. The summary lists
   every page.
2. **Shares of bytes and requests** per [organization](attribution.md), per
   [provider and per control category](providers-and-control.md). Each table adds up to the whole
   page and always has a row for what is unknown. `Top three's bytes` is the share of the three
   organizations with the most bytes. Organizations that originate the same prefix share one row,
   which counts as one. So does an AS without an organization. A summary of schema 1 or 2 adds up those
   ASes, so if it has several, the report keeps them under what is unknown and lists their numbers.
   With [Borges](attribution.md#borges-instead-of-as2org), the first names that it merged into each
   organization follow its ASes, and the **Limits** section says that it can join unrelated companies.
3. **Hosts by protocol**: how many hosts use each one. `QUIC (HTTP/3)` is explained under
   [the `TLS` column](output.md#the-tls-column).
4. **Conflicting provider evidence**, if there is any: hosts whose names or headers point to another
   provider than their address does.
5. **The main hosts**, with the AS and organization of their addresses, the protocol and the certificate issuer that Chromium saw, and the result
   of [Hartography's own TLS check](tls.md).
6. **DNS**: zones, nameservers, CNAMEs and whether the [resolvers](dns.md) agree. They can give
   different addresses because a CDN answers each one differently, or because one blocks the name.
   The report does not say which cause applies. Names come from any of the resolvers. If they
   disagree about the zone of a host, the most specific one counts.
7. **Hosts without a server address**, if there are any: the ASes of the addresses that
   [Hartography's own lookups](attribution.md#where-the-address-comes-from) gave. They are not in the
   shares. The report puts DNS and the TLS check in one column; the terminal and the summary keep
   them apart.
8. **TLS certificates**: how many are valid, which one expires first and what is wrong with the
   others.

If the server answered with an [HTTP error](options.md#when-the-page-is-an-error), the report opens with
a warning that it describes the error page and not the site. The tables are the same as for any other
page: they say which networks sent the error page and what it loaded. If Chromium reported no status, it says
that the status is unknown. If part of the capture was turned off, as with `--no-dns`, its section says
so.

## When there is too much for a page

The text never shrinks to fit. The report shows the first rows of each list, says how many are left
out and names the summary file that has them:

| List | Rows |
| --- | --- |
| Organizations, providers | 5, then one row that adds up the others, then the unknown part |
| Hosts | 10: the page's own host, then the ones with the most bytes |
| Conflicts, DNS zones, CNAMEs, certificate problems | 5 each |
| Hosts without a server address | 3 |

Long names are cut in the middle with `…`. An ordinary capture fits on one A4 page, and so does one
after a walk. One that fills most of the lists, or has very long names, takes two.

## Before you share it

The report names every host it lists and their nameservers. If you captured an internal site, that
includes internal names. It leaves out:

- The query string, the fragment and any user name of the page's URL, because they can hold a token.
  After a walk, the report names no page but the first one.
- The addresses of the DNS resolvers. The system's resolver is shown as `system`, and one that you gave
  by IP address as `another resolver`. The report does not say which resolver gave which answer.
- Your IP address. Hartography does not look it up.

The path of the URL stays. Check it, because some sites put tokens there.

The [summary](output.md) and the HAR do hold the first two, except the user name.

## How it is made

- The HTML has its styles inside, no scripts, no links and no external files. Its content security
  policy forbids scripts and requests.
- Host names, URLs, DNS answers and certificate fields are untrusted. They are escaped, and invisible
  characters or ones that change the direction of the text are spelled out, such as `\u202e`.
- The PDF is printed by the same [sandboxed Chromium](chromium-sandbox.md) that captures pages, offline
  and with scripts off.
- If either file cannot be made or written, neither is. With `capture --report`, the HAR and the summary
  stay.
- `capture --force` without `--report` leaves an earlier report as it was. The capture time at its top
  says which capture it describes.

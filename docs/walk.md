# Walking internal pages and robots.txt

By default `hartography capture` loads one page. With `--depth N` it also loads the pages that the
page links to, and the pages those pages link to, up to `N` links away. The tables, the summary
and the report then add up the requests of every page that was loaded.

```bash
# Load example.com and the pages of https://example.com that it links to
hartography capture example.com -o out --depth 1

# Go two links deep, load at most 20 pages, and wait 10 s before each page
hartography capture example.com -o out --force --depth 2 --max-pages 20 --pause 10
```

| Option | Default | What it does |
| --- | --- | --- |
| `--depth` | 0 | How many links away from the first page to go. 0 loads the first page alone |
| `--max-pages` | 10 | The most pages to load, the first page included |
| `--pause` | 5 | Seconds to wait before each page after the first. The lowest value is 1 |

`--max-pages` and `--pause` need `--depth 1` or more.

## Which links are followed

Hartography reads the links of each page after it has rendered and settled. It follows a link only
when all of these are true:

- The link is an `<a href>` or an `<area href>` in the page itself, not in an iframe. Forms, buttons,
  scripts and resources such as images are never followed, and no form is ever submitted.
- The link has no `download` attribute, and it is more than a fragment such as `#top`.
- The link is `http` or `https`.
- The link has the same origin as the first page after its redirects: the same scheme, host name and
  port. `example.com` and `www.example.com` are different sites, and so are `http://example.com` and
  `https://example.com`.
- The path does not start with `/cdn-cgi/`.
- The site's `robots.txt` allows it.

The origin rule needs no list of public suffixes, and it keeps out subdomains that another company
runs for the site, such as a shop or a status page. Those subdomains still count when a page that
was loaded requests something from them.

Cloudflare adds `/cdn-cgi/` to every site it proxies, and Cloudflare serves those paths, not the
site. Its [documentation of the endpoint](https://developers.cloudflare.com/fundamentals/reference/cdn-cgi-endpoint/)
says that crawlers mistake those paths for the site's content and advises `Disallow: /cdn-cgi/`.
Hartography skips them even when `robots.txt` does not. The match is literal and case-sensitive.
The first page is loaded even if its path is under `/cdn-cgi/`, because you asked for it by name.

Each page is loaded once. Two links lead to the same page when they differ only in the case of the
scheme or the host, a default port (`:443`, `:80`) or the fragment. A different query string is a
different page. A page that redirects counts under the URL it ended on too, so a later link to that
URL is not loaded again.

The links of a page are read only if the page answered with a status below 400 and ended on the same
origin, on a URL that `robots.txt` allows. The first page needs no permission from `robots.txt`,
but each of its links does. An error page, a block page or a page that redirected out of those
bounds leads nowhere.

A redirect is known only after the page has loaded. A link that redirects to another site, or to a
URL that `robots.txt` disallows, is therefore loaded once. Its requests are in the HAR and in the
tables, and its `final_url` in the summary shows where it ended.

The walk is breadth first. Hartography loads every page one link away, in the order the links appear,
then every page two links away, and so on.

## `robots.txt`

Hartography reads `robots.txt` once, from the origin of the first page, before it loads the second
page. It reads the file as [RFC 9309](https://www.rfc-editor.org/rfc/rfc9309) says:

- It uses the group for `hartography`, and the group for `*` if no group names `hartography`.
- `*` and a final `$` in a rule work as RFC 9309 defines them. The longest matching rule wins, and
  `Allow` wins a tie.
- An answer from 400 to 499 means that there is no `robots.txt`, and every page may be loaded.
- An answer of 500 or more, a network error or too many redirects means that `robots.txt` cannot be
  read. Then no page but the first one is loaded.
- `Crawl-delay` is not read. `--pause` sets the pace.

The first page is always loaded, because you asked for it by name. `robots.txt` is fetched outside
the recording, so it is not in the HAR and does not count in the tables.

## The pace and the limits

A walk is an automated crawl of somebody else's site. These rules keep it small:

- One visit per page. A page that fails is not loaded again.
- At most `--max-pages` page loads, 10 by default.
- At least one second between page loads, 5 by default.
- One page at a time.
- The walk stops if a page answers `429 Too Many Requests`.
- Each page is loaded in a new browser context, with no cookies, cache or storage from the other
  pages. Hartography does not log in, does not accept a cookie banner, and does not try to get past a
  paywall or a block.

Each page is still a full page load: its scripts, images, fonts and third-party requests are all
made.

## How the numbers add up

Every page is recorded into the same HAR, so the tables count every request of every page. Each
request is still attributed by the address that answered it, as for one page
([the rule](attribution.md#the-rule)).

- A host that several pages use is one row, with the requests and bytes of all of them.
- A file that several pages load counts once per page, because no page shares a cache with another.
- The [DNS lookups](dns.md) are made once per host, after the last page.
- The [TLS probes](tls.md) are made once per server, after the last page.
- The page status at the top is the status of the first page. The status of every page is in the
  `walk` section of the [summary](output.md#hostsummaryjson).

A page that fails does not stop the walk. Its error is recorded, and the requests it made before it
failed stay in the HAR. If the first page fails, the capture fails as it does without `--depth`.

## What the terminal shows

`capture` prints the walk below the totals. These are the walk lines of a capture of example.com
with `--depth 1`, on December 18, 2026:

```console
walk:    1 page, to depth 1, at most 10, 5 s apart, on https://example.com; every page found was visited
robots:  HTTP 404, so every page may be visited
links skipped: 1 to other sites

DEPTH  STATUS  REQUESTS  FAILED  BYTES  URL
    0  200            2       0   2000  https://example.com/
```

The table lists every page that was loaded. `STATUS` is the error code of a page that did not
load. A URL never shows its query string: `?…` marks one that had a query string.

The line `pages not visited` counts the pages that links pointed to and that were left out:

- `beyond the depth`: they are more than `--depth` links away.
- `over the page cap`: the walk reached `--max-pages` first.
- `left after the stop`: the site answered 429.

The line `links skipped` counts the links that could not lead to a page of the site, by reason. Each
target counts once.

## What a walk misses

- Pages that only a form, a script, a sitemap or another site leads to.
- Pages that need a login or a cookie that a banner sets.
- Pages beyond the limits. The summary counts them, but it does not list them.

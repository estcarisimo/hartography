#!/usr/bin/env python3
"""Check the built documentation site: its files for crawlers and agents, and every page."""

import json
import re
import sys
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

SITE_URL = "https://estcarisimo.github.io/hartography/"
FILES = ("robots.txt", "sitemap.xml", "llms.txt", "llms-full.txt", "assets/social-card.png")
METADATA = (
    "description",
    "og:title",
    "og:description",
    "og:url",
    "og:image",
    "twitter:card",
    "twitter:title",
    "twitter:description",
    "twitter:image",
)
LINKS_THAT_LOAD_NOTHING = {"canonical", "describedby", "next", "prev"}
CSS_LOAD = re.compile(r"""(?:url\(\s*|@import\s*(?!\s|url\())["']?([^"')\s]+)""", re.IGNORECASE)
SCRIPT_URL = re.compile(r"""["'`]((?:https?:)?//[^"'`\s]+)""")


def is_remote(url: str) -> bool:
    """Tell whether a URL names a host other than the site's."""
    host = urlsplit(url.strip()).netloc
    return bool(host) and host != urlsplit(SITE_URL).netloc


class PageParser(HTMLParser):
    """Collect the metadata of a page and the URLs that a browser loads for it."""

    def __init__(self) -> None:
        super().__init__()
        self.metadata: dict[str, str] = {}
        self.links: dict[str, str] = {}
        self.loads: list[str] = []
        self.json_ld: list[str] = []
        self.calls_github_api = False
        self._raw_text = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Read the attributes of a tag."""
        values = {name: value or "" for name, value in attrs}
        self._raw_text = ""
        if tag == "script":
            self._raw_text = values.get("type") or "script"
        elif tag == "style":
            self._raw_text = "style"
        if tag == "meta":
            self.metadata[values.get("name") or values.get("property", "")] = values.get(
                "content", ""
            )
        if tag == "link":
            self.links[values.get("rel", "").lower()] = values.get("href", "")
        if values.get("data-md-component") == "source":
            self.calls_github_api = True
        self.loads += [values[name] for name in ("src", "data", "poster") if name in values]
        self.loads += [
            candidate.split()[0]
            for candidate in values.get("srcset", "").split(",")
            if candidate.strip()
        ]
        self.loads += CSS_LOAD.findall(values.get("style", ""))
        follows = tag in ("a", "area") or (
            tag == "link" and values.get("rel", "").lower() in LINKS_THAT_LOAD_NOTHING
        )
        if not follows:
            self.loads += [values[name] for name in ("href", "xlink:href") if name in values]

    def handle_endtag(self, tag: str) -> None:
        """Leave the text of a script or a style."""
        self._raw_text = ""

    def handle_data(self, data: str) -> None:
        """Read the text of a script or a style."""
        if self._raw_text == "application/ld+json":
            self.json_ld.append(data)
        elif self._raw_text == "style":
            self.loads += CSS_LOAD.findall(data)
        elif self._raw_text:
            self.loads += SCRIPT_URL.findall(data)


def check_page(name: str, page: PageParser) -> list[str]:
    """List what is wrong with one page."""
    problems = [f"{name} lacks {key}" for key in METADATA if not page.metadata.get(key)]
    if page.links.get("describedby") != f"{SITE_URL}llms.txt":
        problems.append(f"{name} does not link llms.txt")
    if name == "index.html" and not any(
        json.loads(text)["@type"] == "SoftwareSourceCode" for text in page.json_ld
    ):
        problems.append(f"{name} has no JSON-LD about the software")
    return problems


def check_site(site: Path) -> list[str]:
    """List what is wrong with the built site."""
    problems = [
        f"{name} is missing or empty"
        for name in FILES
        if not (site / name).is_file() or not (site / name).stat().st_size
    ]
    if problems:
        return problems
    if f"Sitemap: {SITE_URL}sitemap.xml" not in (site / "robots.txt").read_text().splitlines():
        problems.append("robots.txt does not name the sitemap")
    sitemap = (site / "sitemap.xml").read_text(encoding="utf-8")
    index = (site / "llms.txt").read_text(encoding="utf-8")

    for path in sorted(site.rglob("*.html")):
        name = path.relative_to(site).as_posix()
        page = PageParser()
        page.feed(path.read_text(encoding="utf-8"))
        page.close()
        problems += [f"{name} loads {url}" for url in page.loads if is_remote(url)]
        if page.calls_github_api:
            problems.append(f"{name} has the component that calls GitHub's API")
        if path.name == "index.html":
            problems += check_page(name, page)
            url = SITE_URL + name.removesuffix("index.html")
            if f"<loc>{url}</loc>" not in sitemap:
                problems.append(f"sitemap.xml lacks {url}")
            if f"({url}index.md): " not in index:
                problems.append(f"llms.txt lacks a described link to {url}index.md")

    for path in sorted(site.rglob("*.css")):
        loads = CSS_LOAD.findall(path.read_text(encoding="utf-8"))
        problems += [f"{path.relative_to(site)} loads {url}" for url in loads if is_remote(url)]
    if not (site / "index.html").is_file():
        problems.append("the site has no home page")
    return problems


if __name__ == "__main__":
    found = check_site(Path(sys.argv[1]))
    for problem in found:
        print(f"::error::{problem}")
    if found:
        sys.exit(1)
    print("The site has its files, every page has its metadata, and no page loads another host")

"""MkDocs hooks that fill in the metadata of the documentation site."""

from html import escape
from pathlib import Path
from typing import Any

import yaml
from mkdocs.config.defaults import MkDocsConfig
from mkdocs.exceptions import PluginError
from mkdocs.structure.files import Files
from mkdocs.structure.pages import Page


def _authors(people: list[dict[str, str]]) -> list[dict[str, str]]:
    return [
        {
            "@type": "Person",
            "givenName": person["given-names"],
            "familyName": person["family-names"],
        }
        for person in people
    ]


def on_config(config: MkDocsConfig) -> MkDocsConfig:
    """
    Describe the software and its papers as JSON-LD, from ``CITATION.cff``.

    Parameters
    ----------
    config : MkDocsConfig
        Configuration of the site.

    Returns
    -------
    MkDocsConfig
        The configuration, with the JSON-LD document in ``extra.structured_data``.
    """
    citation = yaml.safe_load(
        Path(config.config_file_path).with_name("CITATION.cff").read_text(encoding="utf-8")
    )
    config.extra["structured_data"] = {
        "@context": "https://schema.org",
        "@type": "SoftwareSourceCode",
        "name": config.site_name,
        "description": config.site_description,
        "url": config.site_url,
        "codeRepository": citation["repository-code"],
        "license": f"https://spdx.org/licenses/{citation['license']}",
        "version": citation["version"],
        "dateModified": str(citation["date-released"]),
        "programmingLanguage": "Python",
        "keywords": citation["keywords"],
        "author": _authors(citation["authors"]),
        "citation": [
            {
                "@type": "ScholarlyArticle",
                "@id": f"https://doi.org/{paper['doi']}",
                "url": f"https://doi.org/{paper['doi']}",
                "name": paper["title"],
                "author": _authors(paper["authors"]),
                "datePublished": str(paper["year"]),
                "isPartOf": {"@type": "PublicationVolume", "name": paper["collection-title"]},
            }
            for paper in citation["references"]
        ],
    }
    return config


def on_page_markdown(markdown: str, page: Page, config: MkDocsConfig, files: Files) -> None:
    """
    Give a page the description that ``llms.txt`` has for it, escaped for HTML.

    Parameters
    ----------
    markdown : str
        Source of the page, left as it is.
    page : Page
        Page whose ``description`` is set.
    config : MkDocsConfig
        Configuration of the site, with the sections of the ``llmstxt`` plugin.
    files : Files
        Files of the site, not used.

    Raises
    ------
    PluginError
        If the page has no description in the sections of the ``llmstxt`` plugin.
    """
    sections: dict[str, list[Any]] = config.plugins["llmstxt"].config.sections
    descriptions = {
        source: description
        for entries in sections.values()
        for entry in entries
        if isinstance(entry, dict)
        for source, description in entry.items()
    }
    source = page.file.src_uri
    if not descriptions.get(source):
        raise PluginError(f"{source} has no description under llmstxt.sections in mkdocs.yml")
    page.meta["description"] = escape(descriptions[source])

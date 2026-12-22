import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / ".github" / "scripts" / "check_site.py"
URL = "https://estcarisimo.github.io/hartography/"
NAMES = ("description", "twitter:card", "twitter:title", "twitter:description", "twitter:image")
PROPERTIES = ("og:title", "og:description", "og:url", "og:image")
HEAD = "".join(
    [
        *(f'<meta name="{name}" content="x">' for name in NAMES),
        *(f'<meta property="{name}" content="x">' for name in PROPERTIES),
        f'<link rel="canonical" href="{URL}">',
        f'<link rel="describedby" href="{URL}llms.txt">',
        '<script type="application/ld+json">',
        '{"@context": "https://schema.org", "@type": "SoftwareSourceCode"}</script>',
    ]
)


@pytest.fixture
def site(tmp_path: Path) -> Path:
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "social-card.png").write_bytes(b"png")
    (tmp_path / "robots.txt").write_text(f"User-agent: *\nSitemap: {URL}sitemap.xml\n")
    (tmp_path / "sitemap.xml").write_text(f"<loc>{URL}</loc>")
    (tmp_path / "llms.txt").write_text(f"- [Home]({URL}index.md): What it does\n")
    (tmp_path / "llms-full.txt").write_text("Everything\n")
    (tmp_path / "index.html").write_text(HEAD)
    return tmp_path


def check(site: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), str(site)], capture_output=True, text=True, check=False
    )


@pytest.mark.behaviour
@pytest.mark.parametrize(
    "html",
    [
        "",
        '<a href="https://example.com/">a link</a>',
        "<code>url(https://example.com/a.png)</code>",
        f'<img src="{URL}a.png"><img src="a.png">',
        "<style>a { background: url(data:image/png;base64,AAAA) }</style>",
    ],
)
def test_a_page_that_loads_no_other_host_passes(site: Path, html: str) -> None:
    (site / "index.html").write_text(HEAD + html)
    result = check(site)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.behaviour
@pytest.mark.parametrize(
    "html",
    [
        '<link href="https://example.com/a.css" rel="stylesheet">',
        "<img src='https://example.com/a.png'>",
        '<script\n src="//example.com/a.js"></script>',
        '<img srcset="a.png 1x, https://example.com/a.png 2x">',
        '<p style="background: url(https://example.com/a.png)">',
        "<style>@import 'https://example.com/a.css';</style>",
        "<style>@import'https://example.com/a.css';</style>",
        "<style>@import url('https://example.com/a.css');</style>",
        '<style>@import url("https://example.com/a.css");</style>',
        "<style>@IMPORT URL(https://example.com/a.css);</style>",
        '<script>s.src = "https://example.com/a.js"</script>',
    ],
)
def test_a_page_that_loads_another_host_fails(site: Path, html: str) -> None:
    (site / "index.html").write_text(HEAD + html)
    result = check(site)
    assert result.returncode == 1
    assert "example.com/a." in result.stdout


@pytest.mark.behaviour
def test_a_stylesheet_that_imports_from_another_host_fails(site: Path) -> None:
    (site / "a.css").write_text("@import url(https://example.com/a.css);")
    result = check(site)
    assert result.returncode == 1
    assert "a.css loads https://example.com/a.css" in result.stdout


@pytest.mark.behaviour
def test_the_component_that_calls_githubs_api_fails(site: Path) -> None:
    (site / "index.html").write_text(HEAD + '<a data-md-component="source">')
    assert "GitHub's API" in check(site).stdout


@pytest.mark.behaviour
@pytest.mark.parametrize("name", ["robots.txt", "sitemap.xml", "llms.txt", "llms-full.txt"])
def test_a_missing_or_empty_file_fails(site: Path, name: str) -> None:
    (site / name).write_text("")
    assert f"{name} is missing or empty" in check(site).stdout
    (site / name).unlink()
    assert f"{name} is missing or empty" in check(site).stdout


@pytest.mark.behaviour
def test_a_robots_txt_without_the_sitemap_fails(site: Path) -> None:
    (site / "robots.txt").write_text("User-agent: *\nAllow: /\n")
    result = check(site)
    assert result.returncode == 1
    assert "robots.txt does not name the sitemap" in result.stdout


@pytest.mark.behaviour
def test_a_site_without_a_home_page_fails(site: Path) -> None:
    (site / "index.html").unlink()
    result = check(site)
    assert result.returncode == 1
    assert "the site has no home page" in result.stdout


@pytest.mark.behaviour
def test_a_page_missing_from_the_indexes_fails(site: Path) -> None:
    (site / "dns").mkdir()
    (site / "dns" / "index.html").write_text(HEAD)
    result = check(site)
    assert f"sitemap.xml lacks {URL}dns/" in result.stdout
    assert f"llms.txt lacks a described link to {URL}dns/index.md" in result.stdout


@pytest.mark.behaviour
@pytest.mark.parametrize("name", [*NAMES, *PROPERTIES])
def test_a_page_without_its_metadata_fails(site: Path, name: str) -> None:
    (site / "index.html").write_text(HEAD.replace(f'"{name}"', '"other"'))
    assert f"index.html lacks {name}" in check(site).stdout


@pytest.mark.behaviour
def test_a_home_page_without_json_ld_or_llms_link_fails(site: Path) -> None:
    (site / "index.html").write_text(HEAD.replace("describedby", "x").replace("ld+json", "x"))
    result = check(site)
    assert "does not link llms.txt" in result.stdout
    assert "has no JSON-LD" in result.stdout

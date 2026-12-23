"""Write a report as one HTML file and print it to PDF with Chromium."""

from jinja2 import Environment, PackageLoader, StrictUndefined
from playwright.sync_api import Error, sync_playwright

from hartography.browser import launch_chromium
from hartography.report import MALFORMED, Report, ReportError, count, percent, size
from hartography.summary import visible

TEMPLATE = "report.html"
PDF_TIMEOUT_MS = 30_000


def short(text: str, limit: int) -> str:
    """Shorten a text in the middle, so that both ends stay readable.

    Parameters
    ----------
    text : str
        Untrusted text.
    limit : int
        Most characters to return.

    Returns
    -------
    str
        The text after :func:`visible`, with ``…`` in place of what was cut. The end is kept
        because it is what identifies a host name.
    """
    safe = visible(text)
    if len(safe) <= limit:
        return safe
    head = (limit - 1) // 2
    return f"{safe[:head]}…{safe[len(safe) - (limit - 1 - head) :]}"


def render_html(report: Report) -> str:
    """Return a report as one self-contained HTML document.

    Everything that comes from the summary is escaped by Jinja2, after :func:`visible`. The
    document has no scripts and no links, and its content security policy forbids both scripts
    and requests.

    Parameters
    ----------
    report : Report
        What to show.

    Returns
    -------
    str
        The document.

    Raises
    ------
    ReportError
        If a value of the summary does not have the type it should.
    """
    environment = Environment(
        loader=PackageLoader("hartography"),
        autoescape=True,
        undefined=StrictUndefined,
        finalize=lambda value: visible(value) if type(value) is str else value,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    environment.filters.update(count=count, percent=percent, short=short, size=size)
    template = environment.get_template(TEMPLATE)
    try:
        return template.render(report=report)
    except MALFORMED as error:
        raise ReportError(f"{report.source} has a malformed value: {error!r}") from error


def print_pdf(html: str) -> bytes:
    """Print an HTML document to PDF with headless Chromium, sandbox on.

    The page is offline and cannot run scripts.

    Parameters
    ----------
    html : str
        The document, whose style sheet sets the paper size and the margins.

    Returns
    -------
    bytes
        The PDF.

    Raises
    ------
    BrowserUnavailableError
        If Chromium is not installed, cannot start its sandbox or fails to start.
    ReportError
        If Chromium cannot print the document.
    """
    with sync_playwright() as playwright:
        browser = launch_chromium(playwright)
        try:
            context = browser.new_context(java_script_enabled=False, offline=True)
            page = context.new_page()
            page.set_content(html, timeout=PDF_TIMEOUT_MS)
            return page.pdf(prefer_css_page_size=True, print_background=True, tagged=True)
        except Error as error:
            raise ReportError(f"Chromium could not print the report: {error.message}") from error
        finally:
            browser.close()

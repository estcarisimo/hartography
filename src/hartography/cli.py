"""Command-line interface."""

import errno
import logging
import os
from collections.abc import Iterable, Mapping
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated
from urllib.parse import urlsplit

import typer

from hartography import __version__
from hartography.as2org import OrgSource, RoutingDataError
from hartography.browser import BrowserUnavailableError, inspect_chromium
from hartography.capture import (
    DEFAULT_MAX_PAGES,
    DEFAULT_PAUSE,
    CaptureError,
    capture,
    normalize_url,
)
from hartography.control import classify_control, parse_country, site_country
from hartography.dns import (
    DEFAULT_TIMEOUT,
    Resolver,
    ResolverConfigurationError,
    default_resolvers,
    lookup_hosts,
    parse_resolver,
)
from hartography.har import load_har, summarize
from hartography.lookups import locate_lookups
from hartography.providers import identify_providers
from hartography.render import print_pdf, render_html
from hartography.report import ReportError, file_stem, load_report
from hartography.routing import RoutingData, default_cache_dir, load_routing
from hartography.rules import load_rules
from hartography.summary import (
    build_summary,
    format_control,
    format_dns,
    format_lookups,
    format_page_status,
    format_probes,
    format_providers,
    format_resolvers,
    format_shares,
    format_site_country,
    format_sources,
    format_table,
    format_walk,
    write_summary,
)
from hartography.tls import DEFAULT_TIMEOUT as DEFAULT_TLS_TIMEOUT
from hartography.tls import (
    TrustStore,
    TrustStoreError,
    load_trust_store,
    probe_targets,
    probe_tls,
)

logger = logging.getLogger(__name__)

app = typer.Typer(
    name="hartography",
    help="Load a website in Chrome, capture its HAR, and report where it is hosted.",
    no_args_is_help=True,
    add_completion=False,
)


def _print_version(value: bool) -> None:
    """Print the package version and exit when ``--version`` is given.

    Parameters
    ----------
    value : bool
        Whether the flag was passed.

    Raises
    ------
    typer.Exit
        Always, after printing, when ``value`` is true.
    """
    if value:
        typer.echo(f"hartography {__version__}")
        raise typer.Exit


def _configure_logging(verbose: bool) -> None:
    """Send the package's log records to stderr, replacing any earlier setup.

    Parameters
    ----------
    verbose : bool
        Log ``DEBUG`` and above when true, ``WARNING`` and above otherwise.
    """
    package_logger = logging.getLogger("hartography")
    for handler in list(package_logger.handlers):
        package_logger.removeHandler(handler)
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    package_logger.addHandler(handler)
    package_logger.setLevel(logging.DEBUG if verbose else logging.WARNING)
    package_logger.propagate = False


@app.callback(help="Load a website in Chrome, capture its HAR, and report where it is hosted.")
def main(
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            callback=_print_version,
            is_eager=True,
            help="Show the version and exit.",
        ),
    ] = False,
    verbose: Annotated[
        bool, typer.Option("--verbose", "-v", help="Log debug messages to stderr.")
    ] = False,
) -> None:
    """Configure logging for every command.

    Parameters
    ----------
    version : bool
        Show the version and exit.
    verbose : bool
        Log debug messages to stderr.
    """
    _configure_logging(verbose)


@app.command(help="Check that Chromium starts, and print its version and path.")
def doctor() -> None:
    """Check that Chromium starts, and print its version and path.

    Raises
    ------
    typer.Exit
        With code 1 when Chromium cannot be launched.
    """
    logger.debug("launching headless Chromium")
    try:
        info = inspect_chromium()
    except BrowserUnavailableError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(code=1) from error
    typer.echo(f"hartography {__version__}")
    typer.echo(f"{info.name} {info.version}")
    typer.echo(info.executable)


@app.command(
    "capture",
    help="Load a page in Chromium, write its HAR and a per-host summary, and print a table.",
)
def capture_command(
    url: Annotated[str, typer.Argument(help="URL or host name to load, e.g. example.com.")],
    output_dir: Annotated[
        Path,
        typer.Option(
            "--output-dir",
            "-o",
            file_okay=False,
            dir_okay=True,
            writable=True,
            resolve_path=True,
            help="Directory for <host>.har and <host>.summary.json; created if missing.",
        ),
    ] = Path(),
    timeout: Annotated[
        float, typer.Option(min=1.0, help="Seconds to wait for the page's load event.")
    ] = 30.0,
    settle: Annotated[
        float, typer.Option(min=0.0, help="Seconds to keep recording after the load event.")
    ] = 2.0,
    ignore_https_errors: Annotated[
        bool,
        typer.Option(
            "--ignore-https-errors",
            help="Load the page even if Chromium rejects its certificate.",
        ),
    ] = False,
    depth: Annotated[
        int,
        typer.Option(
            min=0,
            help="Follow links to pages of the same origin, breadth first, up to this many "
            "levels (default: 0, the page alone).",
        ),
    ] = 0,
    max_pages: Annotated[
        int | None,
        typer.Option(
            min=1,
            help=f"Load at most this many pages, the first included (default: {DEFAULT_MAX_PAGES}"
            "). Needs --depth.",
        ),
    ] = None,
    pause: Annotated[
        float | None,
        typer.Option(
            min=1.0,
            help=f"Seconds to wait before each page after the first (default: {DEFAULT_PAUSE:g})."
            " Needs --depth.",
        ),
    ] = None,
    force: Annotated[
        bool, typer.Option("--force", help="Overwrite existing output files.")
    ] = False,
    no_routing: Annotated[
        bool,
        typer.Option("--no-routing", help="Do not look up AS numbers and organizations."),
    ] = False,
    routing_date: Annotated[
        datetime | None,
        typer.Option(
            formats=["%Y-%m-%d"],
            help="Use the newest routing data on or before this day (default: the newest).",
        ),
    ] = None,
    org_source: Annotated[
        OrgSource | None,
        typer.Option(
            help="Dataset that maps ASes to organizations: CAIDA's AS2Org, or Borges, which "
            "merges sibling ASes and can merge unrelated ones (default: as2org).",
        ),
    ] = None,
    routing_offline: Annotated[
        bool,
        typer.Option("--routing-offline", help="Use only routing data that is already cached."),
    ] = False,
    cache_dir: Annotated[
        Path | None,
        typer.Option(
            envvar="HARTOGRAPHY_CACHE_DIR",
            file_okay=False,
            help="Directory for the routing data (default: ~/.cache/hartography).",
        ),
    ] = None,
    country: Annotated[
        str | None,
        typer.Option(
            "--site-country",
            help="Country that the site serves, as a two-letter ISO code, to tell local networks "
            "from foreign ones (default: from the page's country-code domain).",
        ),
    ] = None,
    no_dns: Annotated[
        bool,
        typer.Option("--no-dns", help="Do not send the page's host names to DNS resolvers."),
    ] = False,
    dns_resolver: Annotated[
        list[str] | None,
        typer.Option(
            help="Resolver to ask: system, cloudflare, google, quad9 or an IP address. Repeat "
            "it for several (default: those four).",
        ),
    ] = None,
    dns_timeout: Annotated[
        float | None,
        typer.Option(
            min=0.1, help=f"Seconds to wait for each DNS reply (default: {DEFAULT_TIMEOUT:g})."
        ),
    ] = None,
    no_tls_probe: Annotated[
        bool,
        typer.Option(
            "--no-tls-probe", help="Do not open extra TLS connections to the page's HTTPS servers."
        ),
    ] = False,
    tls_timeout: Annotated[
        float | None,
        typer.Option(
            min=0.1,
            help="Seconds to wait for each connection and each handshake of the TLS probes "
            f"(default: {DEFAULT_TLS_TIMEOUT:g}).",
        ),
    ] = None,
    report: Annotated[
        bool,
        typer.Option("--report", help="Also write <host>.report.html and <host>.report.pdf."),
    ] = False,
) -> None:
    """Load a page in Chromium, write its HAR and a per-host summary, and print a table.

    Parameters
    ----------
    url : str
        URL or host name to load.
    output_dir : pathlib.Path
        Directory for the output files.
    timeout : float
        Seconds to wait for the page's load event.
    settle : float
        Seconds to keep recording after the load event.
    ignore_https_errors : bool
        Load the page even if Chromium rejects its certificate.
    depth : int
        Levels of links to follow from the page; 0 loads the page alone.
    max_pages : int or None
        Most pages to load, or ``None`` for the default.
    pause : float or None
        Seconds between page loads, or ``None`` for the default.
    force : bool
        Overwrite existing output files.
    no_routing : bool
        Do not look up AS numbers and organizations.
    routing_date : datetime or None
        Use the newest routing data on or before this day.
    org_source : OrgSource or None
        Dataset that maps ASes to organizations, or ``None`` for AS2Org.
    routing_offline : bool
        Use only routing data that is already cached.
    cache_dir : pathlib.Path or None
        Directory for the routing data.
    country : str or None
        Country that the site serves, or ``None`` to take it from the page's domain.
    no_dns : bool
        Do not look up the DNS records of the page's hosts.
    dns_resolver : list of str or None
        Resolvers to ask, by name or IP address, or ``None`` for the default ones.
    dns_timeout : float or None
        Seconds to wait for each DNS reply, or ``None`` for the default.
    no_tls_probe : bool
        Do not open Hartography's own TLS connections to the page's HTTPS servers.
    tls_timeout : float or None
        Seconds to wait for each connection and each handshake of the TLS probes, or ``None`` for
        the default.
    report : bool
        Also write the report, as HTML and as PDF.

    Raises
    ------
    typer.BadParameter
        If the URL is not HTTP(S), ``--no-routing``, ``--no-dns`` or ``--no-tls-probe`` is
        combined with an option for what it turns off, ``--max-pages`` or ``--pause`` is given
        without ``--depth``, the country is not an ISO code, or a resolver is unknown or repeated.
    typer.Exit
        With code 1 when an output file exists without ``--force``, the system has no DNS
        resolver configured or no CA certificates, the routing data cannot be loaded, Chromium
        cannot be launched, the page does not load or the report cannot be made. The resolvers
        are chosen and the CA certificates and the routing data are loaded before the page, so
        none of them can cost a finished capture. A report that fails leaves the HAR and the
        summary in place.
    """
    try:
        target = normalize_url(url)
    except ValueError as error:
        raise typer.BadParameter(str(error), param_hint="URL") from error
    if no_routing and (
        routing_date is not None or org_source is not None or routing_offline or country is not None
    ):
        raise typer.BadParameter(
            "--no-routing excludes --routing-date, --org-source, --routing-offline and "
            "--site-country"
        )
    rules = load_rules()
    try:
        chosen_country = parse_country(country, rules) if country is not None else None
    except ValueError as error:
        raise typer.BadParameter(str(error), param_hint="--site-country") from error
    if no_dns and (dns_resolver or dns_timeout is not None):
        raise typer.BadParameter("--no-dns excludes --dns-resolver and --dns-timeout")
    if no_tls_probe and tls_timeout is not None:
        raise typer.BadParameter("--no-tls-probe excludes --tls-timeout")
    if depth == 0 and (max_pages is not None or pause is not None):
        raise typer.BadParameter("--max-pages and --pause need --depth 1 or more")
    stem = _file_stem(target)
    har_path = output_dir / f"{stem}.har"
    summary_path = output_dir / f"{stem}.summary.json"
    report_paths = _report_paths(output_dir, stem)
    _refuse_to_overwrite((har_path, summary_path, *(report_paths if report else ())), force=force)
    resolvers = () if no_dns else _choose_resolvers(dns_resolver)
    trust_store = None if no_tls_probe else _load_trust_store()
    routing_data = (
        None
        if no_routing
        else _load_routing(
            cache_dir, routing_date, org_source or OrgSource.AS2ORG, offline=routing_offline
        )
    )
    output_dir.mkdir(parents=True, exist_ok=True)
    try:
        result = capture(
            target,
            har_path,
            timeout=timeout,
            settle=settle,
            ignore_https_errors=ignore_https_errors,
            depth=depth,
            max_pages=max_pages or DEFAULT_MAX_PAGES,
            pause=DEFAULT_PAUSE if pause is None else pause,
        )
    except (BrowserUnavailableError, CaptureError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(code=1) from error
    entries = load_har(har_path)["log"]["entries"]
    hosts = summarize(entries)
    routing = routing_data.report(entries) if routing_data else None
    dns = (
        None
        if no_dns
        else lookup_hosts(
            [host.host for host in hosts],
            resolvers=resolvers,
            timeout=dns_timeout or DEFAULT_TIMEOUT,
        )
    )
    tls = (
        probe_tls(
            probe_targets(entries),
            trust_store=trust_store,
            at=result.started_at,
            timeout=tls_timeout or DEFAULT_TLS_TIMEOUT,
        )
        if trust_store
        else None
    )
    providers = identify_providers(entries, routing, dns, rules) if routing else None
    control = (
        classify_control(
            entries,
            routing,
            site_country(urlsplit(result.final_url).hostname, rules, chosen=chosen_country),
            rules,
        )
        if routing
        else None
    )
    lookups = (
        locate_lookups(routing_data, [host.host for host in hosts], dns, tls)
        if routing_data
        else None
    )
    write_summary(
        build_summary(result, hosts, routing, dns, tls, providers, control, lookups), summary_path
    )
    total_requests = sum(host.requests for host in hosts)
    total_failed = sum(host.failed_requests for host in hosts)
    total_bytes = sum(host.transfer_bytes for host in hosts)
    typer.echo(f"{result.url} -> {result.final_url}")
    typer.echo(format_page_status(result.page_status))
    typer.echo(
        f"chromium {result.browser_version}, {_count(len(hosts), 'host')}, "
        f"{_count(total_requests, 'request')}, {total_failed} failed, "
        f"{_count(total_bytes, 'byte')}"
    )
    typer.echo("")
    if result.walk:
        typer.echo(format_walk(result.walk))
        typer.echo("")
    typer.echo(format_table(hosts, routing, tls))
    typer.echo("")
    if routing:
        typer.echo(format_shares(routing.shares))
        typer.echo("")
    if providers:
        typer.echo(format_providers(providers))
        typer.echo("")
    if control:
        typer.echo(format_control(control))
        typer.echo("")
    if dns:
        typer.echo(format_dns(dns))
        typer.echo("")
    if lookups and (unanswered := format_lookups(hosts, lookups)):
        typer.echo(unanswered)
        typer.echo("")
    if routing:
        typer.echo(f"Routing: {format_sources(routing)}")
    if control:
        typer.echo(f"Country: {format_site_country(control)}")
    if dns:
        typer.echo(f"DNS:     {format_resolvers(dns)}")
    if tls:
        typer.echo(f"Probes:  {format_probes(tls)}")
    typer.echo(f"HAR:     {har_path}")
    typer.echo(f"Summary: {summary_path}")
    if report:
        _write_report(summary_path, report_paths)


@app.command(
    "report",
    help="Write a capture's report as HTML and PDF from its summary, without loading the page.",
)
def report_command(
    summary: Annotated[
        Path,
        typer.Argument(
            exists=True,
            dir_okay=False,
            readable=True,
            resolve_path=True,
            help="The <host>.summary.json file that `capture` wrote.",
        ),
    ],
    output_dir: Annotated[
        Path | None,
        typer.Option(
            "--output-dir",
            "-o",
            file_okay=False,
            dir_okay=True,
            writable=True,
            resolve_path=True,
            help="Directory for <host>.report.html and <host>.report.pdf; created if missing "
            "(default: the summary's directory).",
        ),
    ] = None,
    force: Annotated[
        bool, typer.Option("--force", help="Overwrite existing output files.")
    ] = False,
) -> None:
    """Write a capture's report as HTML and PDF from its summary, without loading the page.

    Parameters
    ----------
    summary : pathlib.Path
        Summary that ``capture`` wrote.
    output_dir : pathlib.Path or None
        Directory for the report, or ``None`` for the directory of the summary.
    force : bool
        Overwrite existing output files.

    Raises
    ------
    typer.Exit
        With code 1 when a file of the report exists without ``--force``, the summary cannot be
        read or its ``schema`` is not supported, or Chromium cannot print the PDF.
    """
    paths = _report_paths(output_dir or summary.parent, file_stem(summary))
    _refuse_to_overwrite(paths, force=force)
    _write_report(summary, paths)


def _report_paths(directory: Path, stem: str) -> tuple[Path, Path]:
    """Return the paths of a report's files.

    Parameters
    ----------
    directory : pathlib.Path
        Where the files go.
    stem : str
        What they are named after.

    Returns
    -------
    tuple of pathlib.Path
        The HTML file and the PDF file.
    """
    return directory / f"{stem}.report.html", directory / f"{stem}.report.pdf"


def _refuse_to_overwrite(paths: Iterable[Path], *, force: bool) -> None:
    """Exit if a file would be overwritten without the user's permission.

    Parameters
    ----------
    paths : Iterable of pathlib.Path
        The files to write.
    force : bool
        Whether the user allows it.

    Raises
    ------
    typer.Exit
        With code 1 when one of the files exists and ``force`` is false.
    """
    existing = [path for path in paths if path.exists()]
    if existing and not force:
        typer.echo(f"{existing[0]} already exists; pass --force to overwrite it.", err=True)
        raise typer.Exit(code=1)


def _write_report(summary_path: Path, paths: tuple[Path, Path]) -> None:
    """Make the report of a summary and print where it is, or exit with the reason.

    Neither file is written unless both could be made. They are written to a temporary directory
    first, so a failed write leaves no half of a report.

    Parameters
    ----------
    summary_path : pathlib.Path
        The summary.
    paths : tuple of pathlib.Path
        The HTML file and the PDF file.

    Raises
    ------
    typer.Exit
        With code 1 when the summary cannot be used, Chromium cannot print the PDF or the files
        cannot be written.
    """
    html_path, pdf_path = paths
    try:
        html = render_html(load_report(summary_path))
        pdf = print_pdf(html)
    except (BrowserUnavailableError, ReportError) as error:
        typer.echo(f"No report was written. {error}", err=True)
        raise typer.Exit(code=1) from error
    try:
        _write_together({html_path: html.encode(), pdf_path: pdf})
    except OSError as error:
        typer.echo(f"No report was written. {error}", err=True)
        raise typer.Exit(code=1) from error
    typer.echo(f"Report:  {html_path}")
    typer.echo(f"PDF:     {pdf_path}")


def _write_together(files: Mapping[Path, bytes]) -> None:
    """Write several files of one directory, or none of them.

    Parameters
    ----------
    files : Mapping of pathlib.Path to bytes
        What to write. Files that exist are replaced.

    Raises
    ------
    OSError
        If the directory cannot be written to, or one of the paths is a directory.
    """
    directory = next(iter(files)).parent
    directory.mkdir(parents=True, exist_ok=True)
    for path in files:
        if path.is_dir():
            raise IsADirectoryError(errno.EISDIR, os.strerror(errno.EISDIR), str(path))
    with TemporaryDirectory(dir=directory, prefix=".report-") as temporary:
        for path, content in files.items():
            (Path(temporary) / path.name).write_bytes(content)
        for path in files:
            (Path(temporary) / path.name).replace(path)


def _load_routing(
    cache_dir: Path | None, routing_date: datetime | None, org_source: OrgSource, *, offline: bool
) -> RoutingData:
    """Load the routing data, or exit with the reason and the ways around it.

    Parameters
    ----------
    cache_dir : pathlib.Path or None
        Cache directory, or ``None`` for the default one.
    routing_date : datetime or None
        Use the newest data on or before this day.
    org_source : OrgSource
        Dataset that maps ASes to organizations.
    offline : bool
        Use only what is in the cache.

    Returns
    -------
    RoutingData
        The loaded data.

    Raises
    ------
    typer.Exit
        With code 1 when the data cannot be loaded.
    """
    try:
        return load_routing(
            cache_dir or default_cache_dir(),
            day=routing_date.date() if routing_date else None,
            offline=offline,
            org_source=org_source,
        )
    except RoutingDataError as error:
        typer.echo(str(error), err=True)
        typer.echo(
            "The page was not loaded. Pass --no-routing to capture it without AS numbers and "
            "organizations.",
            err=True,
        )
        raise typer.Exit(code=1) from error


def _load_trust_store() -> TrustStore:
    """Load the CAs for the TLS probes, or exit with the reason and the way around it.

    Returns
    -------
    TrustStore
        OpenSSL's default trust store.

    Raises
    ------
    typer.Exit
        With code 1 when there are no CA certificates.
    """
    try:
        return load_trust_store()
    except TrustStoreError as error:
        typer.echo(str(error), err=True)
        typer.echo(
            "The page was not loaded. Pass --no-tls-probe to capture it without validating the "
            "certificates.",
            err=True,
        )
        raise typer.Exit(code=1) from error


def _choose_resolvers(names: list[str] | None) -> tuple[Resolver, ...]:
    """Return the DNS resolvers to ask, or exit with the reason and the ways around it.

    Parameters
    ----------
    names : list of str or None
        Names or IP addresses given by the user, or ``None`` for the default resolvers.

    Returns
    -------
    tuple of Resolver
        The resolvers, in the order given.

    Raises
    ------
    typer.BadParameter
        If a resolver is unknown or repeated.
    typer.Exit
        With code 1 when the system's resolver is needed and none is configured.
    """
    if names and len(set(names)) != len(names):
        raise typer.BadParameter("each resolver can be given once", param_hint="--dns-resolver")
    try:
        return tuple(parse_resolver(name) for name in names) if names else default_resolvers()
    except ValueError as error:
        raise typer.BadParameter(str(error), param_hint="--dns-resolver") from error
    except ResolverConfigurationError as error:
        typer.echo(str(error), err=True)
        typer.echo(
            "The page was not loaded. Pass --dns-resolver with other resolvers, or --no-dns to "
            "capture it without DNS records.",
            err=True,
        )
        raise typer.Exit(code=1) from error


def _file_stem(url: str) -> str:
    """Return the output file stem for a URL: its host name, plus the port when one is given.

    Parameters
    ----------
    url : str
        A normalized HTTP(S) URL.

    Returns
    -------
    str
        For example ``example.com`` or ``localhost_8443``.
    """
    parts = urlsplit(url)
    host = parts.hostname or "page"
    return f"{host}_{parts.port}" if parts.port else host


def _count(number: int, noun: str) -> str:
    """Write ``number`` with ``noun`` in the singular or the plural.

    Parameters
    ----------
    number : int
        How many.
    noun : str
        Singular noun that takes an ``s`` in the plural.

    Returns
    -------
    str
        For example ``"1 host"`` or ``"2 hosts"``.
    """
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"

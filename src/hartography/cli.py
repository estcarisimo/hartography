"""Command-line interface."""

import logging
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

import typer

from hartography import __version__
from hartography.browser import BrowserUnavailableError, inspect_chromium
from hartography.capture import CaptureError, capture, normalize_url
from hartography.har import load_har, summarize, summarize_addresses
from hartography.routing import (
    RoutingError,
    RoutingResult,
    annotate,
    default_cache_dir,
    load_routing,
)
from hartography.summary import build_summary, format_organizations, format_table, write_summary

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
    force: Annotated[
        bool, typer.Option("--force", help="Overwrite existing output files.")
    ] = False,
    asn: Annotated[
        bool,
        typer.Option(
            "--asn/--no-asn",
            help="Look up each server IP's origin AS, AS name and organization.",
        ),
    ] = True,
    cache_dir: Annotated[
        Path | None,
        typer.Option(
            "--cache-dir",
            envvar="HARTOGRAPHY_CACHE_DIR",
            file_okay=False,
            dir_okay=True,
            resolve_path=True,
            help="Where CAIDA's routing datasets are kept. [default: ~/.cache/hartography]",
            show_default=False,
        ),
    ] = None,
    offline: Annotated[
        bool,
        typer.Option(
            "--offline",
            help="Use only cached routing datasets; never download them.",
        ),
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
    force : bool
        Overwrite existing output files.
    asn : bool
        Look up each server IP's origin AS, AS name and organization.
    cache_dir : pathlib.Path or None
        Where CAIDA's routing datasets are kept; ``None`` uses the default cache directory.
    offline : bool
        Use only cached routing datasets.

    Raises
    ------
    typer.BadParameter
        If the URL is not HTTP(S).
    typer.Exit
        With code 1 when an output file exists without ``--force``, Chromium cannot be
        launched or the page does not load.
    """
    try:
        target = normalize_url(url)
    except ValueError as error:
        raise typer.BadParameter(str(error), param_hint="URL") from error
    stem = _file_stem(target)
    har_path = output_dir / f"{stem}.har"
    summary_path = output_dir / f"{stem}.summary.json"
    existing = [path for path in (har_path, summary_path) if path.exists()]
    if existing and not force:
        typer.echo(f"{existing[0]} already exists; pass --force to overwrite it.", err=True)
        raise typer.Exit(code=1)
    output_dir.mkdir(parents=True, exist_ok=True)
    try:
        result = capture(
            target,
            har_path,
            timeout=timeout,
            settle=settle,
            ignore_https_errors=ignore_https_errors,
        )
    except (BrowserUnavailableError, CaptureError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(code=1) from error
    entries = load_har(har_path)["log"]["entries"]
    hosts = summarize(entries)
    addresses = summarize_addresses(entries)
    routing: RoutingResult | str | None = None
    if asn:
        try:
            data = load_routing(cache_dir or default_cache_dir(), offline=offline)
        except RoutingError as error:
            routing = str(error)
            typer.echo(f"ASN lookup skipped: {error}", err=True)
        else:
            routing = annotate(data, addresses)
    write_summary(build_summary(result, hosts, addresses, routing), summary_path)
    origins = routing.origins if isinstance(routing, RoutingResult) else None
    total_requests = sum(host.requests for host in hosts)
    total_failed = sum(host.failed_requests for host in hosts)
    total_bytes = sum(host.transfer_bytes for host in hosts)
    typer.echo(f"{result.url} -> {result.final_url}")
    typer.echo(
        f"chromium {result.browser_version}, {_count(len(hosts), 'host')}, "
        f"{_count(total_requests, 'request')}, {total_failed} failed, "
        f"{_count(total_bytes, 'byte')}"
    )
    typer.echo("")
    typer.echo(format_table(hosts, origins))
    typer.echo("")
    if isinstance(routing, RoutingResult) and routing.organizations:
        typer.echo(format_organizations(routing.organizations))
        typer.echo("")
    typer.echo(f"HAR:     {har_path}")
    typer.echo(f"Summary: {summary_path}")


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

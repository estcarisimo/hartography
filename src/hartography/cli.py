"""Command-line interface."""

import logging
from typing import Annotated

import typer

from hartography import __version__
from hartography.browser import BrowserUnavailableError, inspect_chromium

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


@app.callback()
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


@app.command()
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

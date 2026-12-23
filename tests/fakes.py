"""Stand-ins for Playwright objects, for capture tests that need no browser."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from playwright.sync_api import Error


class FakePage:
    """A page whose navigation and waiting succeed or raise as told."""

    def __init__(self, goto_error: str | None, wait_error: str | None) -> None:
        self.goto_error = goto_error
        self.wait_error = wait_error
        self.url = "about:blank"

    def on(self, event: str, handler: Any) -> None:
        """Accept an event handler and never call it."""

    def goto(self, url: str, **_: Any) -> None:
        """Load ``url`` or raise the configured error."""
        if self.goto_error is not None:
            raise Error(self.goto_error)
        self.url = url

    def wait_for_timeout(self, _: float) -> None:
        """Return at once or raise the configured error."""
        if self.wait_error is not None:
            raise Error(self.wait_error)


class FakeContext:
    """A recording context that writes ``har`` when closed, as Playwright does."""

    def __init__(
        self,
        *,
        goto_error: str | None = None,
        wait_error: str | None = None,
        close_error: str | None = None,
        har: str = '{"log": {"entries": []}}',
    ) -> None:
        self.goto_error = goto_error
        self.wait_error = wait_error
        self.close_error = close_error
        self.har = har
        self.har_path: Path | None = None
        self.closed = False

    def on(self, event: str, handler: Any) -> None:
        """Accept an event handler and never call it."""

    def new_page(self) -> FakePage:
        """Open a page."""
        return FakePage(self.goto_error, self.wait_error)

    def close(self) -> None:
        """Write the HAR, then raise the configured error if any."""
        self.closed = True
        if self.har_path is not None:
            self.har_path.write_text(self.har)
        if self.close_error is not None:
            raise Error(self.close_error)


class FakeBrowser:
    """A browser that hands out one prepared context."""

    version = "1.2.3.4"

    def __init__(
        self,
        context: FakeContext,
        *,
        context_error: str | None = None,
        close_error: str | None = None,
    ) -> None:
        self.context = context
        self.context_error = context_error
        self.close_error = close_error
        self.closed = False

    def new_context(self, *, record_har_path: Path, **_: Any) -> FakeContext:
        """Return the prepared context, recording to ``record_har_path``."""
        if self.context_error is not None:
            raise Error(self.context_error)
        self.context.har_path = Path(record_har_path)
        return self.context

    def close(self) -> None:
        """Close the browser, then raise the configured error if any."""
        self.closed = True
        if self.close_error is not None:
            raise Error(self.close_error)


@contextmanager
def fake_playwright() -> Iterator[object]:
    """Stand in for ``sync_playwright()``."""
    yield object()

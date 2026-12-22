"""Local HTTP and HTTPS sites for capture tests, so tests never reach the Internet."""

import datetime as dt
import functools
import socket
import ssl
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager, suppress
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, ClassVar

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

CA_NAME = "Hartography Test CA"
LEAF_NAME = "localhost"

INDEX = """<!doctype html>
<html><head><title>test</title><link rel="stylesheet" href="style.css"></head>
<body><p>hello</p><script src="app.js"></script></body></html>
"""


class QuietHandler(SimpleHTTPRequestHandler):
    """Static file handler that does not log to stderr."""

    def log_message(self, format: str, *args: object) -> None:
        """Drop the access log line."""


SESSION_COOKIE = "cookie-secret"
SESSION_TOKEN = "token-secret"
SESSION_PASSWORD = "password-secret"

SESSION_PAGE = f"""<!doctype html>
<html><head><title>session</title></head><body><script>
fetch("/login", {{
  method: "POST",
  headers: {{Authorization: "Bearer {SESSION_TOKEN}"}},
  body: new URLSearchParams({{password: "{SESSION_PASSWORD}"}}),
}});
</script></body></html>
"""


class SessionHandler(QuietHandler):
    """Site that sets a cookie and whose page logs in with it, a token and a password."""

    logins: ClassVar[list[str]] = []

    def do_GET(self) -> None:
        """Answer with the page that logs in."""
        self.answer(SESSION_PAGE.encode())

    def do_POST(self) -> None:
        """Keep the credentials that arrived."""
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        self.logins.append(f"{self.headers['Cookie']} {self.headers['Authorization']} {body}")
        self.answer(b"welcome")

    def answer(self, body: bytes) -> None:
        """Send ``body`` with a session cookie and a CDN header."""
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Set-Cookie", f"session={SESSION_COOKIE}; Path=/")
        self.send_header("CF-Ray", "0123456789abcdef-EZE")
        self.end_headers()
        self.wfile.write(body)


def write_site(root: Path) -> None:
    """Write a page with one stylesheet and one script."""
    (root / "index.html").write_text(INDEX, encoding="utf-8")
    (root / "style.css").write_text("p { color: teal; }\n" * 50, encoding="utf-8")
    (root / "app.js").write_text("document.title = 'loaded';\n", encoding="utf-8")


def write_certificates(directory: Path) -> tuple[Path, Path]:
    """Create a CA and a leaf certificate for localhost; return the chain and key paths."""
    now = dt.datetime.now(tz=dt.UTC)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, CA_NAME)])
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_subject)
        .issuer_name(ca_subject)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(ca_key, hashes.SHA256())
    )
    leaf_key = ec.generate_private_key(ec.SECP256R1())
    leaf_cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, LEAF_NAME)]))
        .issuer_name(ca_subject)
        .public_key(leaf_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=7))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(LEAF_NAME)]), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    chain = directory / "chain.pem"
    key = directory / "key.pem"
    chain.write_bytes(
        leaf_cert.public_bytes(serialization.Encoding.PEM)
        + ca_cert.public_bytes(serialization.Encoding.PEM)
    )
    key.write_bytes(
        leaf_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return chain, key


class TruncatingHandler(QuietHandler):
    """Announces more bytes than it sends."""

    def do_GET(self) -> None:
        """Send the start of a body and close the connection."""
        self.send_response(200)
        self.send_header("Content-Length", "1000")
        self.end_headers()
        self.wfile.write(b"cut short")


class EmptyErrorHandler(QuietHandler):
    """Answers every request with a 503 that has no body."""

    def do_GET(self) -> None:
        """Send the status and an empty body."""
        self.send_response(503)
        self.send_header("Content-Length", "0")
        self.end_headers()


@dataclass(frozen=True)
class Page:
    """The answer to one path: status, HTML body and where it redirects to, if it does."""

    status: int
    body: str = ""
    location: str | None = None
    headers: Mapping[str, str] = field(default_factory=dict)


class PagesHandler(QuietHandler):
    """Answers each path with its page, and any other path with a 404.

    ``{port}`` in a body, a location or a header becomes the server's port, so a page can link to
    the same server under another host name. Every requested path is appended to ``log``.
    """

    def __init__(self, *args: Any, pages: Mapping[str, Page], log: list[str]) -> None:
        self.pages = pages
        self.log = log
        super().__init__(*args)

    def do_GET(self) -> None:
        """Send the page of the requested path."""
        self.log.append(self.path)
        page = self.pages.get(self.path, Page(404, "not found"))
        port = str(self.connection.getsockname()[1])
        body = page.body.replace("{port}", port).encode()
        self.send_response(page.status)
        self.send_header("Content-Type", "text/css" if self.path.endswith(".css") else "text/html")
        if page.location is not None:
            self.send_header("Location", page.location.replace("{port}", port))
        for name, value in page.headers.items():
            self.send_header(name, value.replace("{port}", port))
        if page.status != HTTPStatus.NO_CONTENT:
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def serve_pages(
    pages: Mapping[str, Page], log: list[str] | None = None
) -> AbstractContextManager[str]:
    """Serve ``pages``, keyed by path, over HTTP on 127.0.0.1 and yield the base URL."""
    return _serve_http(functools.partial(PagesHandler, pages=pages, log=[] if log is None else log))


WALK_COOKIE = "walk-cookie-secret"
WALK_HOME = (
    '<a href="/a">a</a> <a href="b">b</a> <a href="/a#part">a again</a> <a href="#top">top</a> '
    '<a href="mailto:someone@example.test">mail</a> '
    '<a href="http://localhost:{port}/external">elsewhere</a> '
    '<a href="/private/report">private</a> <a href="/broken">broken</a> '
    '<a href="/empty-error">empty error</a> <a href="/file.zip" download>file</a> '
    '<a href="/c?token=walk-secret">c</a> <form action="/submitted"><input name="q"></form> '
    '<a href="/cdn-cgi/content?id=1">injected</a> <a href="/cdn-cgi/l/email-protection">mail</a>'
)
WALK_SITE = {
    "/": Page(200, WALK_HOME),
    "/robots.txt": Page(200, "User-agent: *\nDisallow: /private\n"),
    "/a": Page(
        200,
        headers={"Set-Cookie": f"walk={WALK_COOKIE}; Path=/"},
        body='<link rel="stylesheet" href="/style.css"><a href="/">home</a> '
        '<a href="/a/deep">deep</a>',
    ),
    "/b": Page(200, '<a href="/b/loop">loop</a>'),
    "/b/loop": Page(200, '<a href="/b">back</a> <a href="/">home</a>'),
    "/a/deep": Page(200, '<a href="/a/deeper">deeper</a> <a href="/a">up</a>'),
    "/a/deeper": Page(200, "too deep"),
    "/c?token=walk-secret": Page(200, "c"),
    "/empty-error": Page(500),
    "/style.css": Page(200, "p { color: teal; }"),
}
"""A site with internal, external, looping, broken and disallowed links, and a query string."""

URL_USER = "url-user"
URL_PASSWORD = "url-password-secret"
URL_SITE_HOST = f"{URL_USER}:{URL_PASSWORD}@127.0.0.1:{{port}}"
URL_SITE = {
    "/": Page(302, location=f"http://{URL_SITE_HOST}/landing?token=kept"),
    "/landing?token=kept": Page(
        200,
        "<title>loading</title><script>document.title = `at ${document.URL}`;</script>"
        f'<img src="http://{URL_SITE_HOST}/image?size=1"><a href="http://{URL_SITE_HOST}/next">'
        "next</a>",
        headers={
            "Content-Location": f"http://{URL_SITE_HOST}/landing",
            "Link": f"<http://{URL_SITE_HOST}/style.css>; rel=preload; as=style",
        },
    ),
    "/next": Page(302, location=f"//{URL_SITE_HOST}/end"),
    "/end": Page(200, "end"),
    "/image?size=1": Page(200),
    "/style.css": Page(200, "p { color: teal; }"),
}
"""A site whose redirects, links, images, headers and title have a user name and a password."""


def serve_directory(root: Path) -> AbstractContextManager[str]:
    """Serve the files in ``root`` over HTTP on 127.0.0.1 and yield the base URL."""
    return _serve_http(functools.partial(QuietHandler, directory=str(root)))


def serve_truncated() -> AbstractContextManager[str]:
    """Answer every request on 127.0.0.1 with a body shorter than announced."""
    return _serve_http(TruncatingHandler)


@contextmanager
def _serve_http(handler: Callable[..., SimpleHTTPRequestHandler]) -> Iterator[str]:
    """Run an HTTP server on 127.0.0.1 and yield its base URL."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def server_context(chain: Path, key: Path | None = None) -> ssl.SSLContext:
    """Return a server context for a certificate that accepts TLS 1.2 and later."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(chain, key)
    return context


@contextmanager
def serve(
    root: Path, *, tls: bool, handler_class: type[QuietHandler] = QuietHandler
) -> Iterator[str]:
    """Serve ``root`` on 127.0.0.1 and yield the site's base URL."""
    write_site(root)
    handler = functools.partial(handler_class, directory=str(root))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    scheme = "http"
    if tls:
        certificates = root.parent / f"{root.name}-certs"
        certificates.mkdir()
        chain, key = write_certificates(certificates)
        context = server_context(chain, key)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        scheme = "https"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"{scheme}://localhost:{server.server_address[1]}/"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@dataclass(frozen=True)
class Identity:
    """A certificate with its key, able to sign other certificates when it is a CA."""

    certificate: x509.Certificate
    key: ec.EllipticCurvePrivateKey

    def write(self, path: Path) -> Path:
        """Write the certificate and the key to one PEM file and return its path."""
        path.write_bytes(
            self.certificate.public_bytes(serialization.Encoding.PEM)
            + self.key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        return path


def issue(
    name: x509.Name,
    *,
    issuer: Identity | None,
    valid_from: dt.datetime,
    valid_to: dt.datetime,
    ca: bool = False,
    extensions: Sequence[x509.ExtensionType] = (),
) -> Identity:
    """Issue a certificate signed by ``issuer``, or by itself when there is none."""
    key = ec.generate_private_key(ec.SECP256R1())
    builder = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(issuer.certificate.subject if issuer else name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(valid_from)
        .not_valid_after(valid_to)
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
    )
    for extension in extensions:
        builder = builder.add_extension(extension, critical=False)
    return Identity(builder.sign(issuer.key if issuer else key, hashes.SHA256()), key)


@dataclass
class LocalServer:
    """A local TCP server: its port and the connections it accepted."""

    port: int
    names: list[str | None] = field(default_factory=list)
    connections: int = 0


@contextmanager
def serve_connections(
    handle: Callable[[socket.socket, LocalServer], None], *, host: str = "127.0.0.1"
) -> Iterator[LocalServer]:
    """Pass every connection to ``handle``, one at a time, and yield the server."""
    with socket.create_server((host, 0)) as listener:
        server = LocalServer(port=listener.getsockname()[1])
        stopping = threading.Event()

        def accept() -> None:
            while True:
                connection, _ = listener.accept()
                with connection:
                    if stopping.is_set():
                        return
                    server.connections += 1
                    with suppress(OSError):
                        handle(connection, server)

        thread = threading.Thread(target=accept, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            stopping.set()
            socket.create_connection((host, server.port), 5).close()
            thread.join(10)


@contextmanager
def serve_tls(
    identity_file: Path,
    *,
    minimum: ssl.TLSVersion = ssl.TLSVersion.TLSv1_2,
    maximum: ssl.TLSVersion = ssl.TLSVersion.TLSv1_3,
) -> Iterator[LocalServer]:
    """Complete TLS handshakes on 127.0.0.1 with the given certificate and versions."""
    context = server_context(identity_file)
    context.minimum_version = minimum
    context.maximum_version = maximum

    def handshake(connection: socket.socket, server: LocalServer) -> None:
        connection.settimeout(5)
        context.sni_callback = lambda _socket, name, _context: server.names.append(name)
        with context.wrap_socket(connection, server_side=True) as secure:
            secure.recv(1)

    with serve_connections(handshake) as server:
        yield server

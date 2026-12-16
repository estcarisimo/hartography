"""Local HTTP and HTTPS sites for capture tests, so tests never reach the Internet."""

import datetime as dt
import functools
import ssl
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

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


@contextmanager
def serve(root: Path, *, tls: bool) -> Iterator[str]:
    """Serve ``root`` on 127.0.0.1 and yield the site's base URL."""
    write_site(root)
    handler = functools.partial(QuietHandler, directory=str(root))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    scheme = "http"
    if tls:
        certificates = root.parent / f"{root.name}-certs"
        certificates.mkdir()
        chain, key = write_certificates(certificates)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(chain, key)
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

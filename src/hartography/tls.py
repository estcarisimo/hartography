"""Probe TLS servers with Hartography's own handshakes.

Everything here comes from connections that this module opens itself with :mod:`ssl`, after or
apart from the page load. It is not what Chromium saw: that is
:class:`hartography.har.TlsDetails`. The two can differ, since a server may pick another
certificate or protocol version for another client, and Chromium may use QUIC.

Certificates are validated against OpenSSL's default trust store, which is normally the
operating system's CA bundle and follows ``SSL_CERT_FILE`` and ``SSL_CERT_DIR``, or against a CA
file given by the caller. Chromium ships its own root store and also applies Certificate
Transparency, revocation and other policies, so a certificate may validate here and fail in
Chromium, or the reverse. Revocation is not checked here.
"""

import logging
import socket
import ssl
from collections import Counter
from collections.abc import Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import datetime
from enum import StrEnum
from ipaddress import ip_address
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from cryptography import x509
from cryptography.x509.oid import NameOID

from hartography.har import request_host, server_ip

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 5.0
TLS_FAILURE_PREFIXES = ("net::ERR_CERT_", "net::ERR_SSL_")
PROBE_SOURCE = "hartography-handshake"
VERSION_REFUSALS = frozenset({"TLSV1_ALERT_PROTOCOL_VERSION", "UNSUPPORTED_PROTOCOL"})


class TrustStoreError(RuntimeError):
    """Raised when there are no trusted CA certificates to validate against."""


class ProbeOutcome(StrEnum):
    """How a probe ended.

    ``COMPLETED`` means that a handshake finished and the certificate was read. It does not mean
    that the certificate is valid: see :class:`ProbeValidation`.
    """

    COMPLETED = "completed"
    NAME_RESOLUTION_FAILED = "name_resolution_failed"
    CONNECTION_REFUSED = "connection_refused"
    UNREACHABLE = "unreachable"
    TIMEOUT = "timeout"
    HANDSHAKE_FAILURE = "handshake_failure"
    MALFORMED_CERTIFICATE = "malformed_certificate"


class ValidationFailure(StrEnum):
    """Why OpenSSL rejected a certificate.

    ``SELF_SIGNED`` is a server certificate that signs itself. A chain that ends in a root
    outside the trust store is ``UNKNOWN_ISSUER``, whether or not the server sends that root.
    ``OTHER`` is any other OpenSSL error; its text is in :attr:`ProbeValidation.message`.
    """

    EXPIRED = "expired"
    NOT_YET_VALID = "not_yet_valid"
    SELF_SIGNED = "self_signed"
    UNKNOWN_ISSUER = "unknown_issuer"
    NAME_MISMATCH = "name_mismatch"
    OTHER = "other"


FAILURES_BY_VERIFY_CODE = {
    2: ValidationFailure.UNKNOWN_ISSUER,
    9: ValidationFailure.NOT_YET_VALID,
    10: ValidationFailure.EXPIRED,
    18: ValidationFailure.SELF_SIGNED,
    19: ValidationFailure.UNKNOWN_ISSUER,
    20: ValidationFailure.UNKNOWN_ISSUER,
    21: ValidationFailure.UNKNOWN_ISSUER,
    62: ValidationFailure.NAME_MISMATCH,
    64: ValidationFailure.NAME_MISMATCH,
}


@dataclass(frozen=True)
class ProbeTarget:
    """A server to probe.

    Attributes
    ----------
    host : str
        Host name for SNI and for the name check. An IP address is checked against the
        certificate's IP entries and sends no SNI.
    port : int
        TCP port.
    ip : str or None
        Address to connect to, such as the one Chromium used. ``None`` resolves ``host`` with
        the system resolver.

    Raises
    ------
    ValueError
        If ``host`` has an empty label or one longer than 63 bytes, which SNI cannot carry, or
        ``ip`` is not an IP address.
    """

    host: str
    port: int = 443
    ip: str | None = None

    def __post_init__(self) -> None:
        """Reject targets that cannot be probed."""
        if not _is_server_name(self.server_name):
            raise ValueError(f"not a host name: {self.host!r}")
        if self.ip is not None:
            ip_address(self.ip)

    @property
    def server_name(self) -> str:
        """Host name without the trailing dot, which SNI and certificates never carry."""
        return self.host.removesuffix(".")


@dataclass(frozen=True)
class ProbedCertificate:
    """Server certificate received by Hartography's own handshake, valid or not.

    Attributes
    ----------
    subject : str or None
        Common name of the subject, or ``None`` if it has none.
    issuer : str or None
        Common name of the issuing CA, or ``None`` if it has none.
    issuer_organization : str or None
        Organization of the issuing CA, or ``None`` if it has none.
    valid_from : datetime
        Start of the validity, in UTC.
    valid_to : datetime
        End of the validity, in UTC.
    days_until_expiry : int
        Whole days from the probe's reference time to ``valid_to``: see
        :func:`days_until_expiry`.
    san_count : int
        Number of subject alternative name entries of any type.
    """

    subject: str | None
    issuer: str | None
    issuer_organization: str | None
    valid_from: datetime
    valid_to: datetime
    days_until_expiry: int
    san_count: int


@dataclass(frozen=True)
class ProbeValidation:
    """OpenSSL's verdict on the chain and the host name, at the time of the handshake.

    Attributes
    ----------
    valid : bool
        Whether the chain leads to the trust store and the certificate covers the host.
    failure : ValidationFailure or None
        Why validation failed, or ``None`` when it did not. OpenSSL stops at the first problem,
        so a certificate with several shows only one.
    message : str or None
        OpenSSL's own text for the failure.
    """

    valid: bool
    failure: ValidationFailure | None
    message: str | None


@dataclass(frozen=True)
class TlsProbe:
    """What Hartography's own handshakes with one server found, independent of Chromium.

    Attributes
    ----------
    host : str
        Host name from the target.
    port : int
        TCP port.
    ip : str or None
        Address that was probed, or ``None`` if no connection was made to a host without a
        given address.
    outcome : ProbeOutcome
        How the probe ended.
    detail : str or None
        Error text when ``outcome`` is not ``COMPLETED``.
    protocol : str or None
        Version negotiated when offering both TLS 1.2 and TLS 1.3, such as ``"TLS 1.3"``.
    accepts_tls_1_2 : bool or None
        Whether the server accepts TLS 1.2. ``False`` only when it refused the version itself;
        ``None`` when the probe could not tell.
    accepts_tls_1_3 : bool or None
        Whether the server accepts TLS 1.3, with the same meaning.
    tls_1_2_detail : str or None
        Error text of the separate TLS 1.2 handshake, if one was made and failed.
    certificate : ProbedCertificate or None
        The server certificate, also when it failed validation.
    validation : ProbeValidation or None
        Verdict on the certificate, or ``None`` when no certificate was judged.
    """

    host: str
    port: int
    ip: str | None
    outcome: ProbeOutcome
    detail: str | None
    protocol: str | None
    accepts_tls_1_2: bool | None
    accepts_tls_1_3: bool | None
    tls_1_2_detail: str | None
    certificate: ProbedCertificate | None
    validation: ProbeValidation | None

    def to_record(self) -> dict[str, Any]:
        """Return the probe as a JSON-ready dict.

        Returns
        -------
        dict
            The fields of the probe, with dates as ISO 8601 strings, plus ``source``, which
            marks the record as Hartography's own handshake.
        """
        record = {"source": PROBE_SOURCE, **asdict(self)}
        if self.certificate is not None:
            record["certificate"]["valid_from"] = self.certificate.valid_from.isoformat()
            record["certificate"]["valid_to"] = self.certificate.valid_to.isoformat()
        return record


@dataclass(frozen=True)
class TrustStore:
    """The CAs that certificates are validated against.

    Attributes
    ----------
    description : str
        Where the CAs come from.
    context : ssl.SSLContext
        Client context that trusts them, offers TLS 1.2 and 1.3, and validates the chain and the
        host name.
    """

    description: str
    context: ssl.SSLContext


@dataclass(frozen=True)
class TlsReport:
    """Hartography's own handshakes with the servers of a capture.

    Attributes
    ----------
    trust_store : str
        Trust store that every :class:`ProbeValidation` refers to.
    timeout : float
        Seconds allowed for each connection attempt and each handshake.
    reference_time : datetime
        Time that the days until expiry count from.
    probes : dict of ProbeTarget to TlsProbe
        One probe per target, in the order given.
    """

    trust_store: str
    timeout: float
    reference_time: datetime
    probes: dict[ProbeTarget, TlsProbe]

    def outcomes(self) -> Counter[ProbeOutcome]:
        """Count how the probes ended.

        Returns
        -------
        Counter of ProbeOutcome
            One per target.
        """
        return Counter(probe.outcome for probe in self.probes.values())

    def for_host(self, host: str) -> list[TlsProbe]:
        """Return the probes of one host, one per port.

        Parameters
        ----------
        host : str
            Host name, as in the targets.

        Returns
        -------
        list of TlsProbe
            Empty if the host was not probed.
        """
        return [probe for target, probe in self.probes.items() if target.host == host]

    def to_record(self) -> dict[str, Any]:
        """Return how the probes were made as a JSON-ready dict.

        Returns
        -------
        dict
            ``source``, which marks the probes as Hartography's own handshakes, ``trust_store``,
            ``timeout`` in seconds, ``reference_time`` and how many probes had each outcome.
        """
        return {
            "source": PROBE_SOURCE,
            "trust_store": self.trust_store,
            "timeout": self.timeout,
            "reference_time": self.reference_time.isoformat(),
            "outcomes": {
                outcome.value: count for outcome, count in sorted(self.outcomes().items())
            },
        }


@dataclass(frozen=True)
class _Contexts:
    """Client contexts shared by every probe of one run.

    Attributes
    ----------
    validating : ssl.SSLContext
        Offers TLS 1.2 and 1.3 and validates the chain and the host name.
    inspecting : ssl.SSLContext
        Offers the same and accepts any certificate, to read the ones that fail validation.
    tls_1_2_only : ssl.SSLContext
        Offers only TLS 1.2 and accepts any certificate.
    """

    validating: ssl.SSLContext
    inspecting: ssl.SSLContext
    tls_1_2_only: ssl.SSLContext


@dataclass(frozen=True)
class _Handshake:
    """One completed handshake.

    Attributes
    ----------
    ip : str
        Address of the server.
    protocol : str
        Negotiated version, such as ``"TLS 1.3"``.
    certificate : bytes
        Server certificate in DER.
    """

    ip: str
    protocol: str
    certificate: bytes


class _HandshakeError(Exception):
    """A handshake that did not complete, for a reason other than certificate validation."""

    def __init__(
        self,
        outcome: ProbeOutcome,
        error: Exception,
        *,
        ip: str | None = None,
        version_refused: bool = False,
    ) -> None:
        """Keep the outcome and the error text.

        Parameters
        ----------
        outcome : ProbeOutcome
            Kind of failure.
        error : Exception
            The original error.
        ip : str or None
            Address of the server, if a connection was made.
        version_refused : bool
            Whether the server turned down every protocol version offered.
        """
        super().__init__(str(error))
        self.outcome = outcome
        self.ip = ip
        self.version_refused = version_refused


class _InvalidCertificateError(Exception):
    """A handshake that OpenSSL stopped because the certificate failed validation."""

    def __init__(self, ip: str | None, error: ssl.SSLCertVerificationError) -> None:
        """Keep the address and the verdict.

        Parameters
        ----------
        ip : str or None
            Address of the server.
        error : ssl.SSLCertVerificationError
            The original error.
        """
        super().__init__(str(error))
        self.ip = ip
        self.validation = ProbeValidation(
            valid=False,
            failure=FAILURES_BY_VERIFY_CODE.get(error.verify_code, ValidationFailure.OTHER),
            message=error.verify_message,
        )


def days_until_expiry(valid_to: datetime, at: datetime) -> int:
    """Return the whole days from ``at`` to ``valid_to``, rounded down.

    Parameters
    ----------
    valid_to : datetime
        End of a certificate's validity, timezone-aware.
    at : datetime
        Reference time, timezone-aware.

    Returns
    -------
    int
        Zero on the last day; negative as soon as the certificate has expired.

    Raises
    ------
    ValueError
        If either time is naive.
    """
    if valid_to.utcoffset() is None or at.utcoffset() is None:
        raise ValueError("times must be timezone-aware")
    return (valid_to - at).days


def probe_targets(entries: Iterable[Mapping[str, Any]]) -> list[ProbeTarget]:
    """Choose the servers to probe from a HAR: the HTTPS ones that Chromium reached.

    A server counts as reached if the HAR has its address, or if Chromium gave up on its
    certificate or its handshake, in which case the HAR has no address. Requests that failed
    otherwise, such as blocked, aborted or unresolved ones, choose nothing: Chromium never talked
    to those servers. A host name that SNI cannot carry, such as ``a..test``, is skipped with a
    warning, so that an odd URL in a page does not cost the capture.

    Parameters
    ----------
    entries : Iterable of Mapping
        The ``log.entries`` of a HAR document.

    Returns
    -------
    list of ProbeTarget
        One per host and port, with the first address Chromium used, or without an address if
        the HAR has none.
    """
    addresses: dict[tuple[str, int], str | None] = {}
    for entry in entries:
        host = request_host(entry)
        parts = urlsplit(entry.get("request", {}).get("url", ""))
        if host is None or parts.scheme != "https":
            continue
        address = server_ip(entry)
        failure = entry.get("response", {}).get("_failureText") or ""
        if address is None and not failure.startswith(TLS_FAILURE_PREFIXES):
            continue
        server = (host, parts.port or 443)
        addresses[server] = addresses.get(server) or address
    targets = []
    for (host, port), address in addresses.items():
        if _is_server_name(host.removesuffix(".")):
            targets.append(ProbeTarget(host, port, address))
        else:
            logger.warning("no TLS probe of %r: not a valid host name", host)
    return targets


def _is_server_name(name: str) -> bool:
    """Tell whether a name can be sent as SNI.

    Parameters
    ----------
    name : str
        Host name without the trailing dot, or an IP address.

    Returns
    -------
    bool
        ``False`` if a label is empty or longer than 63 bytes: Python's ``ssl`` raises an error
        for such names.
    """
    try:
        return bool(name.encode("idna")) and not name.startswith(".")
    except UnicodeError:
        return False


def probe_tls(
    targets: Iterable[ProbeTarget],
    *,
    trust_store: TrustStore,
    at: datetime,
    timeout: float = DEFAULT_TIMEOUT,
    concurrency: int = 8,
) -> TlsReport:
    """Probe servers with Hartography's own handshakes.

    Each distinct target takes one to three handshakes, one after the other and all to the same
    address. The first offers TLS 1.2 and 1.3 and validates the certificate. If validation
    fails, a second one accepts any certificate in order to read it. If TLS 1.3 was negotiated,
    a last one offers only TLS 1.2. No application data is sent.

    Parameters
    ----------
    targets : Iterable of ProbeTarget
        Servers to probe. Repeated targets are probed once.
    trust_store : TrustStore
        CAs to validate against, from :func:`load_trust_store`.
    at : datetime
        Reference time for the days until expiry, timezone-aware. Validation itself uses the
        system clock.
    timeout : float
        Seconds allowed for each TCP connection attempt and, separately, for each handshake.
        The system resolver, used for targets without an address, has its own timeout.
    concurrency : int
        How many targets to probe at the same time.

    Returns
    -------
    TlsReport
        One probe per distinct target, in the order given.

    Raises
    ------
    ValueError
        If ``at`` is naive, or ``timeout`` or ``concurrency`` is not positive.
    """
    if at.utcoffset() is None:
        raise ValueError("at must be timezone-aware")
    if timeout <= 0:
        raise ValueError("timeout must be positive")
    if concurrency <= 0:
        raise ValueError("concurrency must be positive")
    distinct = list(dict.fromkeys(targets))
    contexts = _Contexts(
        validating=trust_store.context,
        inspecting=_unverified_context(ssl.TLSVersion.MAXIMUM_SUPPORTED),
        tls_1_2_only=_unverified_context(ssl.TLSVersion.TLSv1_2),
    )
    with ThreadPoolExecutor(max_workers=concurrency) as executor:
        probes = executor.map(lambda target: _probe(target, contexts, at, timeout), distinct)
        return TlsReport(
            trust_store=trust_store.description,
            timeout=timeout,
            reference_time=at,
            probes=dict(zip(distinct, probes, strict=True)),
        )


def load_trust_store(ca_file: Path | None = None) -> TrustStore:
    """Load the CAs to validate certificates against.

    Parameters
    ----------
    ca_file : pathlib.Path or None, default None
        PEM file with the only CAs to trust, or ``None`` for OpenSSL's default trust store.

    Returns
    -------
    TrustStore
        The trust store.

    Raises
    ------
    TrustStoreError
        If no CA certificates can be loaded.
    """
    validating = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    validating.minimum_version = ssl.TLSVersion.TLSv1_2
    if ca_file is None:
        return TrustStore(_load_default_trust_store(validating), validating)
    try:
        validating.load_verify_locations(cafile=ca_file)
    except OSError as error:
        raise TrustStoreError(f"cannot load CA certificates from {ca_file}: {error}") from error
    return TrustStore(str(ca_file), validating)


def _load_default_trust_store(context: ssl.SSLContext) -> str:
    """Load OpenSSL's default trust store into a context.

    Without this check, a system with no CA bundle would report every certificate as signed by
    an unknown issuer.

    Parameters
    ----------
    context : ssl.SSLContext
        Context to load the CAs into.

    Returns
    -------
    str
        Where the CAs come from.

    Raises
    ------
    TrustStoreError
        If the default trust store is empty.
    """
    context.load_default_certs()
    paths = ssl.get_default_verify_paths()
    directory = Path(paths.capath) if paths.capath else None
    has_directory = directory is not None and any(directory.iterdir())
    if context.cert_store_stats()["x509_ca"] == 0 and not has_directory:
        raise TrustStoreError(
            "OpenSSL's default trust store has no CA certificates; install the system's "
            "ca-certificates package or set SSL_CERT_FILE to a PEM bundle"
        )
    locations = [path for path in (paths.cafile, paths.capath) if path]
    return f"OpenSSL default ({', '.join(locations) or 'operating system store'})"


def _unverified_context(maximum: ssl.TLSVersion) -> ssl.SSLContext:
    """Create a context that accepts any certificate, only to look at it.

    Parameters
    ----------
    maximum : ssl.TLSVersion
        Highest version to offer; the lowest is TLS 1.2.

    Returns
    -------
    ssl.SSLContext
        The context.
    """
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.maximum_version = maximum
    return context


def _probe(target: ProbeTarget, contexts: _Contexts, at: datetime, timeout: float) -> TlsProbe:
    """Probe one server.

    Parameters
    ----------
    target : ProbeTarget
        The server.
    contexts : _Contexts
        Contexts for the run.
    at : datetime
        Reference time for the days until expiry.
    timeout : float
        Seconds allowed for each connection attempt and each handshake.

    Returns
    -------
    TlsProbe
        The result, also when the server could not be reached.
    """
    ip = target.ip
    handshake: _Handshake | None = None
    certificate: ProbedCertificate | None = None
    validation: ProbeValidation | None = None
    outcome = ProbeOutcome.COMPLETED
    detail: str | None = None
    accepts_tls_1_2: bool | None = None
    accepts_tls_1_3: bool | None = None
    tls_1_2_detail: str | None = None
    try:
        try:
            handshake = _handshake(target, ip, contexts.validating, timeout)
            validation = ProbeValidation(valid=True, failure=None, message=None)
        except _InvalidCertificateError as error:
            ip, validation = error.ip, error.validation
            handshake = _handshake(target, ip, contexts.inspecting, timeout)
    except _HandshakeError as error:
        outcome, detail, ip = error.outcome, str(error), error.ip or ip
        if error.version_refused:
            accepts_tls_1_2 = accepts_tls_1_3 = False
    if handshake is not None:
        ip = handshake.ip
        accepts_tls_1_3 = handshake.protocol == "TLS 1.3"
        if accepts_tls_1_3:
            accepts_tls_1_2, tls_1_2_detail = _probe_tls_1_2(target, ip, contexts, timeout)
        else:
            accepts_tls_1_2 = True
        try:
            certificate = _read_certificate(handshake.certificate, at)
        except ValueError as error:
            outcome, detail = ProbeOutcome.MALFORMED_CERTIFICATE, str(error)
    logger.debug("own handshake with %s:%d: %s", target.host, target.port, outcome)
    return TlsProbe(
        host=target.host,
        port=target.port,
        ip=ip,
        outcome=outcome,
        detail=detail,
        protocol=handshake.protocol if handshake is not None else None,
        accepts_tls_1_2=accepts_tls_1_2,
        accepts_tls_1_3=accepts_tls_1_3,
        tls_1_2_detail=tls_1_2_detail,
        certificate=certificate,
        validation=validation,
    )


def _probe_tls_1_2(
    target: ProbeTarget, ip: str, contexts: _Contexts, timeout: float
) -> tuple[bool | None, str | None]:
    """Ask a server that negotiated TLS 1.3 whether it also accepts TLS 1.2.

    Parameters
    ----------
    target : ProbeTarget
        The server.
    ip : str
        Address that the previous handshake used.
    contexts : _Contexts
        Contexts for the run.
    timeout : float
        Seconds allowed for the connection and for the handshake.

    Returns
    -------
    tuple of (bool or None, str or None)
        The answer, ``None`` when the failure says nothing about the version, and the error
        text.
    """
    try:
        _handshake(target, ip, contexts.tls_1_2_only, timeout)
    except _HandshakeError as error:
        return (False if error.version_refused else None), str(error)
    return True, None


def _handshake(
    target: ProbeTarget, ip: str | None, context: ssl.SSLContext, timeout: float
) -> _Handshake:
    """Connect, complete one handshake and close.

    Parameters
    ----------
    target : ProbeTarget
        The server.
    ip : str or None
        Address to connect to, or ``None`` to resolve the host.
    context : ssl.SSLContext
        Versions to offer and how to treat the certificate.
    timeout : float
        Seconds allowed for each connection attempt and for the handshake.

    Returns
    -------
    _Handshake
        What was negotiated.

    Raises
    ------
    _InvalidCertificateError
        If the context validates certificates and this one fails.
    _HandshakeError
        If the handshake does not complete for any other reason.
    """
    address = ip
    with _connect(target, ip, timeout) as connection:
        try:
            address = ip or str(connection.getpeername()[0])
            with context.wrap_socket(connection, server_hostname=target.server_name) as secure:
                protocol = secure.version()
                certificate = secure.getpeercert(binary_form=True)
        except ssl.SSLCertVerificationError as error:
            raise _InvalidCertificateError(address, error) from error
        except TimeoutError as error:
            raise _HandshakeError(ProbeOutcome.TIMEOUT, error, ip=address) from error
        except OSError as error:
            raise _HandshakeError(
                ProbeOutcome.HANDSHAKE_FAILURE,
                error,
                ip=address,
                version_refused=getattr(error, "reason", None) in VERSION_REFUSALS,
            ) from error
    if protocol is None or certificate is None:
        raise RuntimeError(f"OpenSSL gave no version or certificate for {target.host}")
    return _Handshake(
        ip=address, protocol=protocol.replace("TLSv", "TLS "), certificate=certificate
    )


def _connect(target: ProbeTarget, ip: str | None, timeout: float) -> socket.socket:
    """Open a TCP connection to a server.

    Parameters
    ----------
    target : ProbeTarget
        The server.
    ip : str or None
        Address to connect to, or ``None`` to resolve the host and try its addresses in order.
    timeout : float
        Seconds allowed for each attempt; also set on the socket.

    Returns
    -------
    socket.socket
        The connected socket.

    Raises
    ------
    _HandshakeError
        If no connection can be made.
    """
    try:
        return socket.create_connection((ip or target.server_name, target.port), timeout)
    except socket.gaierror as error:
        raise _HandshakeError(ProbeOutcome.NAME_RESOLUTION_FAILED, error) from error
    except ConnectionRefusedError as error:
        raise _HandshakeError(ProbeOutcome.CONNECTION_REFUSED, error) from error
    except TimeoutError as error:
        raise _HandshakeError(ProbeOutcome.TIMEOUT, error) from error
    except OSError as error:
        raise _HandshakeError(ProbeOutcome.UNREACHABLE, error) from error


def _read_certificate(der: bytes, at: datetime) -> ProbedCertificate:
    """Read the reported fields of a certificate.

    Parameters
    ----------
    der : bytes
        The certificate in DER.
    at : datetime
        Reference time for the days until expiry.

    Returns
    -------
    ProbedCertificate
        The fields.

    Raises
    ------
    ValueError
        If the certificate cannot be parsed.
    """
    certificate = x509.load_der_x509_certificate(der)
    try:
        names = certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName)
        san_count = len(list(names.value))
    except x509.ExtensionNotFound:
        san_count = 0
    return ProbedCertificate(
        subject=_name_attribute(certificate.subject, NameOID.COMMON_NAME),
        issuer=_name_attribute(certificate.issuer, NameOID.COMMON_NAME),
        issuer_organization=_name_attribute(certificate.issuer, NameOID.ORGANIZATION_NAME),
        valid_from=certificate.not_valid_before_utc,
        valid_to=certificate.not_valid_after_utc,
        days_until_expiry=days_until_expiry(certificate.not_valid_after_utc, at),
        san_count=san_count,
    )


def _name_attribute(name: x509.Name, oid: x509.ObjectIdentifier) -> str | None:
    """Return the first value of an attribute in a distinguished name.

    Parameters
    ----------
    name : cryptography.x509.Name
        Subject or issuer of a certificate.
    oid : cryptography.x509.ObjectIdentifier
        The attribute to read.

    Returns
    -------
    str or None
        The value, or ``None`` if the name does not have the attribute.
    """
    for attribute in name.get_attributes_for_oid(oid):
        value = attribute.value
        return value if isinstance(value, str) else value.decode("latin-1")
    return None

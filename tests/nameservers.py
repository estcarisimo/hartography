"""Local DNS servers for lookup tests, so tests never reach the Internet."""

import socketserver
import struct
import threading
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field

import dns.flags
import dns.message
import dns.name
import dns.rcode
import dns.rdatatype
import dns.rrset

from hartography.dns import Resolver


@dataclass(frozen=True)
class Query:
    """One query a server received."""

    name: str
    record_type: str
    transport: str
    received_at: float


@dataclass
class Nameserver:
    """What a local recursive resolver answers, and the queries it got.

    ``records`` maps ``"<name> <type>"`` to a TTL and the record values. CNAMEs are followed
    within the same records. A name with no records and no descendants gets NXDOMAIN.
    ``rcodes`` maps names to a response code to send, ``silent`` names get no reply,
    ``malformed`` names get bytes that are not DNS, and ``truncated`` names get a truncated
    reply over UDP and the full one over TCP.
    """

    records: Mapping[str, tuple[int, list[str]]] = field(default_factory=dict)
    rcodes: Mapping[str, dns.rcode.Rcode] = field(default_factory=dict)
    silent: frozenset[str] = frozenset()
    malformed: frozenset[str] = frozenset()
    truncated: frozenset[str] = frozenset()
    queries: list[Query] = field(default_factory=list)
    port: int = 0

    def resolver(self, name: str) -> Resolver:
        """Return the resolver entry that points to this server."""
        return Resolver(name, "127.0.0.1", self.port)

    def asked(self) -> list[tuple[str, str]]:
        """Return the name and type of every query received, sorted."""
        return sorted((query.name, query.record_type) for query in self.queries)

    def reply(self, wire: bytes, transport: str) -> bytes | None:
        """Record a query and return the reply, or ``None`` to stay silent."""
        request = dns.message.from_wire(wire)
        question = request.question[0]
        name = question.name.to_text(omit_final_dot=True)
        record_type = dns.rdatatype.to_text(question.rdtype)
        self.queries.append(Query(name, record_type, transport, time.monotonic()))
        if name in self.silent:
            return None
        if name in self.malformed:
            return wire[:2] + b"\xff"
        response = dns.message.make_response(request)
        if name in self.rcodes:
            response.set_rcode(self.rcodes[name])
        elif name in self.truncated and transport == "udp":
            response.flags |= dns.flags.TC
        else:
            self._answer(response, name, record_type)
        return response.to_wire()

    def _answer(self, response: dns.message.Message, name: str, record_type: str) -> None:
        """Add the records for a name, following CNAMEs."""
        seen: set[str] = set()
        while f"{name} CNAME" in self.records and name not in seen:
            seen.add(name)
            self._add(response, name, "CNAME")
            name = self.records[f"{name} CNAME"][1][0].removesuffix(".")
        if f"{name} {record_type}" in self.records:
            self._add(response, name, record_type)
        elif not self._exists(name):
            response.set_rcode(dns.rcode.NXDOMAIN)

    def _add(self, response: dns.message.Message, name: str, record_type: str) -> None:
        """Append one record set to the answer section."""
        ttl, values = self.records[f"{name} {record_type}"]
        response.answer.append(
            dns.rrset.from_text_list(dns.name.from_text(name), ttl, "IN", record_type, values)
        )

    def _exists(self, name: str) -> bool:
        """Tell whether a name or any of its descendants has records."""
        owners = [key.split()[0] for key in self.records]
        return any(owner == name or owner.endswith(f".{name}") for owner in owners)


@contextmanager
def serve_dns(nameserver: Nameserver) -> Iterator[Nameserver]:
    """Serve ``nameserver`` over UDP and TCP on one port of 127.0.0.1."""

    class UdpHandler(socketserver.BaseRequestHandler):
        def handle(self) -> None:
            wire, server_socket = self.request
            reply = nameserver.reply(wire, "udp")
            if reply is not None:
                server_socket.sendto(reply, self.client_address)

    class TcpHandler(socketserver.StreamRequestHandler):
        def handle(self) -> None:
            (length,) = struct.unpack("!H", self.rfile.read(2))
            reply = nameserver.reply(self.rfile.read(length), "tcp")
            if reply is not None:
                self.wfile.write(struct.pack("!H", len(reply)) + reply)

    with (
        socketserver.ThreadingTCPServer(("127.0.0.1", 0), TcpHandler) as tcp,
        socketserver.ThreadingUDPServer(("127.0.0.1", tcp.server_address[1]), UdpHandler) as udp,
    ):
        nameserver.port = tcp.server_address[1]
        threads = [
            threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
            for server in (tcp, udp)
        ]
        for thread in threads:
            thread.start()
        try:
            yield nameserver
        finally:
            tcp.shutdown()
            udp.shutdown()
            for thread in threads:
                thread.join()

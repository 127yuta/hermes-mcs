"""Serve the pinned workspace on the Mac's Tailscale addresses over TLS."""
from __future__ import annotations

from contextlib import ExitStack
import base64
from datetime import datetime, timezone
import http.client
import json
from pathlib import Path
import socket
import socketserver
import ssl
import tempfile
import threading
import time
import weakref

import tailnet_client as client
from mcs_config import TAILNET_HTTPS_PORT as PORT

# XNU netinet/in.h and netinet6/in6.h. CPython does not always export these options.
BOUND_IF = {
    socket.AF_INET: (socket.IPPROTO_IP, getattr(socket, "IP_BOUND_IF", 25)),
    socket.AF_INET6: (socket.IPPROTO_IPV6, getattr(socket, "IPV6_BOUND_IF", 125)),
}
# macOS exposes SO_ACCEPTCONN but returns ENOPROTOOPT for it. In the public XNU tcp.h
# tcp_connection_info begins with the single-byte tcpi_state; tcp_fsm.h defines TCPS_LISTEN.
TCP_CONNECTION_INFO = getattr(socket, "TCP_CONNECTION_INFO", 0x106)
TCPS_LISTEN = 1
DAY = 86400


def client_context():
    """TLS client settings for the pinned tailnet workspace; obsolete protocol versions stay disabled."""
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context


def dedicated(cli, *, unanswered=False):
    """A browser's cookies are scoped to a host, not to a port. Require a dedicated name.

    ``unanswered`` (False unless given) when ``tailscale serve status`` gave no readable answer."""
    status = client.response(client.run(cli, "serve", "status", "--json", timeout=5))
    return unanswered if status is None else status == {}


# A check of the local Tailscale service that gets no answer refuses that connection but does not close
# the listeners until the service stayed unanswered this many checks in a row, over at least this long:
# launchd restarts the agent no sooner than its 30-second ThrottleInterval, so a shorter outage costs less
# by waiting it out than by a restart. A real change of device or Serve configuration still stops at once.
UNANSWERED_CHECKS = 3
UNANSWERED_SPAN_S = 30
# Stop reasons, as fixed codes for the exit record.
STOP_DEVICE_CHANGED = "tailnet_device_changed"
STOP_SERVE_CONFIGURED = "tailnet_serve_configured"
STOP_UNANSWERED = "tailnet_unanswered"
_UNANSWERED = object()


# A first Let's Encrypt issuance can take this long before the socket listens.
CERT_TIMEOUT_S = 90
MAX_CONNECTIONS = 64
_CERT_NOT_AFTER: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


def _der_tlv(data, offset):
    if offset + 2 > len(data):
        raise ValueError("der_truncated")
    tag = data[offset]
    length = data[offset + 1]
    pos = offset + 2
    if length & 0x80:
        count = length & 0x7F
        if not 1 <= count <= 4 or pos + count > len(data):
            raise ValueError("der_length")
        length = int.from_bytes(data[pos:pos + count], "big")
        pos += count
    end = pos + length
    if end > len(data):
        raise ValueError("der_truncated")
    return tag, data[pos:end], end


def _pem_not_after(pem_text):
    """Extract the leaf certificate's X.509 notAfter timestamp (UTC epoch), or None."""
    begin, end_marker = "-----BEGIN CERTIFICATE-----", "-----END CERTIFICATE-----"
    if not isinstance(pem_text, str) or begin not in pem_text:
        return None
    body = pem_text.split(begin, 1)[1]
    if end_marker not in body:
        return None
    try:
        der = base64.b64decode(body.split(end_marker, 1)[0], validate=False)
        tag, cert, _ = _der_tlv(der, 0)
        if tag != 0x30:
            return None
        tag, tbs, _ = _der_tlv(cert, 0)
        if tag != 0x30:
            return None
        pos = 0
        tag, _, next_pos = _der_tlv(tbs, pos)
        if tag == 0xA0:  # optional [0] version
            pos = next_pos
        for _ in range(3):  # serialNumber, signature, issuer
            _, _, pos = _der_tlv(tbs, pos)
        tag, validity, _ = _der_tlv(tbs, pos)
        if tag != 0x30:
            return None
        _, _, next_pos = _der_tlv(validity, 0)  # notBefore
        tag, raw_time, _ = _der_tlv(validity, next_pos)  # notAfter
        text = raw_time.decode("ascii")
        if tag == 0x17 and len(text) == 13 and text.endswith("Z"):
            year = int(text[:2])
            year += 1900 if year >= 50 else 2000
            dt = datetime(year, int(text[2:4]), int(text[4:6]),
                          int(text[6:8]), int(text[8:10]), int(text[10:12]), tzinfo=timezone.utc)
            return dt.timestamp()
        if tag == 0x18 and len(text) == 15 and text.endswith("Z"):
            dt = datetime(int(text[:4]), int(text[4:6]), int(text[6:8]),
                          int(text[8:10]), int(text[10:12]), int(text[12:14]), tzinfo=timezone.utc)
            return dt.timestamp()
    except (ValueError, IndexError, TypeError, UnicodeError):
        return None
    return None


def _context_not_after(context):
    try:
        return _CERT_NOT_AFTER.get(context)
    except TypeError:
        return None


def certificate(cli, host):
    """The sandboxed app can return both PEM blocks on its private pipe. Never put keys in argv or logs."""
    result = client.run(cli, "cert", "--min-validity=168h", "--cert-file=-", "--key-file=-", host, timeout=CERT_TIMEOUT_S)
    if result is None or result.returncode:
        raise ValueError("certificate_unavailable")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    with tempfile.TemporaryDirectory(prefix="mcs-tls-") as folder:
        path = Path(folder) / "chain.pem"
        path.touch(mode=0o600, exist_ok=False)
        path.write_bytes(result.stdout.encode("ascii"))
        context.load_cert_chain(path)
    not_after = _pem_not_after(result.stdout)
    if not_after is not None:
        _CERT_NOT_AFTER[context] = not_after

    def require_name(_connection, name, _context):
        if name != host:
            return ssl.ALERT_DESCRIPTION_UNRECOGNIZED_NAME
        return None

    context.set_servername_callback(require_name)
    return context


def resolved_addresses(local):
    """Only return addresses selected by MagicDNS for this exact active device."""
    try:
        names = {answer[4][0] for answer in socket.getaddrinfo(local.host, PORT, type=socket.SOCK_STREAM)}
    except OSError:
        return ()
    return tuple(sorted(names)) if names.issubset(local.ips) else ()


def answers(local):
    """Verify the browser path before opening a link on the host itself. No proxy, redirects or credentials."""
    try:
        addresses = resolved_addresses(local)
        trust = client_context()
        for ip in addresses:
            with socket.create_connection((ip, PORT), timeout=5) as raw:
                with trust.wrap_socket(raw, server_hostname=local.host) as stream:
                    # Use this verified socket only. Never fall back to DNS if the peer closes it.
                    conn = http.client.HTTPConnection(local.host, PORT, timeout=5)
                    conn.auto_open = False
                    conn.sock = stream
                    try:
                        conn.request("GET", "/api/session", headers={"Host": f"{local.host}:{PORT}"})
                        answer = conn.getresponse()
                        if (answer.status != 200 or answer.getheader("Location")
                                or json.loads(answer.read(512)) != {"authenticated": False, "resident": True}):
                            return False
                    finally:
                        conn.close()
        return bool(addresses)
    except (OSError, ValueError, http.client.HTTPException):
        return False


def _wall_time():
    fn = getattr(time, "time", None)
    return fn() if callable(fn) else None


class Gateway:
    """One identity and certificate for both families. The peer is looked up on every connection."""

    def __init__(self, cli, workspace, local, handler, *, stop_event=None):
        # Pin the server. The request gate separately checks device approvals and staff sessions.
        if (not local or not workspace.https_identity
                or workspace.https_identity != local.identity or workspace.tailnet_host != local.host
                or workspace.viewer_login != local.login or dedicated(cli) is not True):
            raise ValueError("unavailable_personal_https")
        self.cli, self.workspace, self.local, self.handler = cli, workspace, local, handler
        self.context = certificate(cli, local.host)
        self.lock = threading.Lock()
        self.recheck_at = 0
        self.answered = True
        self.unanswered, self.unanswered_since = 0, None
        self.stop_reason = None
        self.stopped = stop_event if stop_event is not None else threading.Event()
        self.capacity = threading.BoundedSemaphore(MAX_CONNECTIONS)
        self.listeners = ()
        self.cert_state = "ok"
        self.cert_not_after = _context_not_after(self.context)
        self.cert_last_renew_at = _wall_time()
        self.cert_last_error = None
        self.cert_consecutive_failures = 0

    def tls_status(self):
        """Non-PHI certificate state for local_chat_status.json."""
        with self.lock:
            return {
                "state": self.cert_state,
                "not_after": self.cert_not_after,
                "last_renew_at": self.cert_last_renew_at,
                "last_error": self.cert_last_error,
                "consecutive_failures": self.cert_consecutive_failures,
            }

    def current(self):
        """Whether this connection may be served. Only a confirmed change stops the listeners.

        A check that could not complete (a time limit or temporary Tailscale error) refuses only this
        connection. The next connection checks again. It never counts as a pass. An answer that this Mac
        is no longer the pinned device (signed out, key expired, tagged, certificate domain or address lost)
        is a confirmed change."""
        # A single page loads many assets together. Share only the local interface check for this burst.
        with self.lock:
            if self.stopped.is_set():
                return False
            if time.monotonic() >= self.recheck_at:
                try:
                    updated = client.device(self.cli, self.local.host, unanswered=_UNANSWERED)
                except OSError:
                    updated = _UNANSWERED
                if updated is not _UNANSWERED and updated != self.local:
                    return self._stop(STOP_DEVICE_CHANGED)
                try:
                    serve = _UNANSWERED if updated is _UNANSWERED else dedicated(self.cli, unanswered=_UNANSWERED)
                except OSError:
                    serve = _UNANSWERED
                if serve is False:
                    return self._stop(STOP_SERVE_CONFIGURED)
                now = time.monotonic()
                self.recheck_at = now + 2
                if serve is _UNANSWERED:
                    # Never serve on the last answer: refuse until the service answers again.
                    self.answered = False
                    self.unanswered += 1
                    self.unanswered_since = self.unanswered_since or now
                    if (self.unanswered >= UNANSWERED_CHECKS
                            and now - self.unanswered_since >= UNANSWERED_SPAN_S):
                        return self._stop(STOP_UNANSWERED)
                else:
                    self.local, self.answered = updated, True
                    self.unanswered, self.unanswered_since = 0, None
            return self.answered

    def _stop(self, reason):
        self.stop_reason = reason
        self.stopped.set()
        return False

    def probe(self, raw, peer):
        """Use the real certificate on the private setup socket. Never impersonate a TCP peer."""
        if not self.current() or not self.listeners or len(self.listeners) != len(self.local.ips):
            return
        for server, ip in zip(self.listeners, self.local.ips):
            if not server.listening(ip):
                return
        raw.settimeout(5)
        with self.context.wrap_socket(raw, server_side=True) as stream:
            self.handler(stream, peer, self.workspace)

    def handle(self, raw):
        raw.settimeout(8)
        peer = raw.getpeername()
        client.address(peer[0])
        if not self.current():
            return
        with self.context.wrap_socket(raw, server_side=True) as stream:
            member = client.verified_peer(self.cli, self.local, peer)
            if member and not self.stopped.is_set():
                self.handler(stream, peer, self.workspace, verified_peer=member)

    def _record_cert_renewal(self, *, context=None, error=None):
        with self.lock:
            if context is not None:
                self.context = context
                self.cert_state = "ok"
                self.cert_not_after = _context_not_after(context)
                self.cert_last_renew_at = _wall_time()
                self.cert_last_error = None
                self.cert_consecutive_failures = 0
            else:
                self.cert_state = "renewal_failed"
                self.cert_last_error = error
                self.cert_consecutive_failures += 1
        writer = getattr(self.workspace, "write_status", None)
        if callable(writer):
            writer(force=True)

    def maintain(self):
        # A changed network or account closes the listeners. launchd re-resolves the pinned identity.
        refresh = time.monotonic() + DAY
        while not self.stopped.wait(300):
            # An unanswered check only refuses connections; only a stop (stopped is set) ends the loop.
            self.current()
            if self.stopped.is_set():
                return
            if time.monotonic() >= refresh:
                try:
                    updated = certificate(self.cli, self.local.host)
                except (OSError, ValueError) as exc:
                    # Keep serving the already loaded certificate during a transient renewal failure.
                    code = "certificate_unavailable" if isinstance(exc, ValueError) and str(exc) == "certificate_unavailable" else "certificate_load_failed"
                    self._record_cert_renewal(error=code)
                    refresh = time.monotonic() + 3600
                else:
                    self._record_cert_renewal(context=updated)
                    refresh = time.monotonic() + DAY


class Listener(socketserver.ThreadingTCPServer):
    """No wildcard, loopback or LAN bind. Slow handshakes cannot block acceptance or start unlimited workers."""
    daemon_threads = True
    request_queue_size = MAX_CONNECTIONS
    allow_reuse_address = True

    def __init__(self, gateway, ip):
        self.gateway = gateway
        addr = client.address(ip)
        if str(addr) not in gateway.local.ips or not gateway.local.interface:
            raise ValueError("invalid_tunnel")
        self.address_family = socket.AF_INET6 if addr.version == 6 else socket.AF_INET
        super().__init__((str(addr), PORT), None)

    def server_bind(self):
        if self.address_family == socket.AF_INET6:
            self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        level, option = BOUND_IF[self.address_family]
        self.socket.setsockopt(level, option, self.gateway.local.interface)
        super().server_bind()
        if self.socket.getsockopt(level, option) != self.gateway.local.interface:
            raise ValueError("tunnel_unavailable")

    def listening(self, ip):
        """Check the bound descriptor itself, including the interface inherited by accepted sockets."""
        try:
            state = self.socket.getsockopt(socket.IPPROTO_TCP, TCP_CONNECTION_INFO, 256)
            return (state[:1] == bytes([TCPS_LISTEN]) and self.socket.getsockname()[:2] == (ip, PORT)
                    and self.socket.getsockopt(*BOUND_IF[self.address_family]) == self.gateway.local.interface)
        except OSError:
            return False

    def process_request(self, request, client_address):
        # Several devices can finish loading the page together. Bound the accept wait tightly
        # before creating a worker. Keep the shared IPv4/IPv6 limit and bound shutdown delay.
        if not self.gateway.capacity.acquire(timeout=0.1):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.gateway.capacity.release()
            raise

    def finish_request(self, request, client_address):
        try:
            self.gateway.handle(request)
        finally:
            self.gateway.capacity.release()

    def handle_error(self, request, client_address):
        # TLS errors and untrusted request details do not belong in launchd logs.
        pass


def serve(workspace, cli, handler, *, stop_event=None):
    """Serve until the gateway stops; returns its stop reason (a fixed code)."""
    local = client.device(cli, workspace.tailnet_host)
    gateway = Gateway(cli, workspace, local, handler, stop_event=stop_event)
    workspace.https_gateway = gateway
    writer = getattr(workspace, "write_status", None)
    if callable(writer):
        writer(force=True)
    with ExitStack() as stack:
        listeners = [stack.enter_context(Listener(gateway, ip)) for ip in local.ips]
        gateway.listeners = tuple(listeners)
        workspace.https_probe = gateway.probe
        for server in [*listeners, workspace]:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            stack.callback(server.shutdown)
        stack.callback(gateway.stopped.set)
        gateway.maintain()
    return gateway.stop_reason

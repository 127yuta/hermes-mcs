"""Serve the pinned workspace on the Mac's Tailscale addresses over TLS."""
from __future__ import annotations

from contextlib import ExitStack
import http.client
import json
from pathlib import Path
import socket
import socketserver
import ssl
import tempfile
import threading
import time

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


def dedicated(cli):
    """A browser's cookies are scoped to a host, not to a port. Require a dedicated name.

    None means the check itself failed (time limit, temporary error): neither confirmed nor changed."""
    config = client.response(client.run(cli, "serve", "status", "--json", timeout=5))
    return None if config is None else config == {}


def certificate(cli, host):
    """The sandboxed app can return both PEM blocks on its private pipe. Never put keys in argv or logs."""
    result = client.run(cli, "cert", "--min-validity=168h", "--cert-file=-", "--key-file=-", host, timeout=90)
    if result is None or result.returncode:
        raise ValueError("certificate_unavailable")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    with tempfile.TemporaryDirectory(prefix="mcs-tls-") as folder:
        path = Path(folder) / "chain.pem"
        path.touch(mode=0o600, exist_ok=False)
        path.write_bytes(result.stdout.encode("ascii"))
        context.load_cert_chain(path)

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
        trust = ssl.create_default_context()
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


class Gateway:
    """One identity and certificate for both families. The peer is looked up on every connection."""

    def __init__(self, cli, workspace, local, handler):
        # Pin the server. The request gate separately checks device approvals and staff sessions.
        if (not local or not workspace.https_identity
                or workspace.https_identity != local.identity or workspace.tailnet_host != local.host
                or workspace.viewer_login != local.login or dedicated(cli) is not True):
            raise ValueError("unavailable_personal_https")
        self.cli, self.workspace, self.local, self.handler = cli, workspace, local, handler
        self.context = certificate(cli, local.host)
        self.lock = threading.Lock()
        self.recheck_at = 0
        self.stopped = threading.Event()
        self.capacity = threading.BoundedSemaphore(16)
        self.listeners = ()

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
                    updated = client.current_device(self.cli, self.local.host)
                except client.Unconfirmed:
                    return False
                serving = dedicated(self.cli) if updated == self.local else None
                if updated != self.local or serving is False:
                    # Another node, account, address or interface, or another app on this name.
                    self.stopped.set()
                    return False
                if serving is not True:
                    return False
                self.local = updated
                self.recheck_at = time.monotonic() + 2
        return True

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

    def maintain(self):
        # A changed network or account closes the listeners. launchd re-resolves the pinned identity.
        refresh = time.monotonic() + DAY
        while not self.stopped.wait(300):
            # An unconfirmed check keeps the listeners. The next connection or round checks again.
            if not self.current() and self.stopped.is_set():
                return
            if time.monotonic() >= refresh:
                try:
                    self.context = certificate(self.cli, self.local.host)
                except (OSError, ValueError):
                    # Keep serving the already loaded certificate during a transient renewal failure.
                    refresh = time.monotonic() + 3600
                else:
                    refresh = time.monotonic() + DAY


class Listener(socketserver.ThreadingTCPServer):
    """No wildcard, loopback or LAN bind. Slow handshakes cannot block acceptance or start unlimited workers."""
    daemon_threads = True
    request_queue_size = 16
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
        # Several devices can finish loading the page together. Wait on this listener
        # before creating a worker. Keep the shared IPv4/IPv6 limit and bound shutdown delay.
        if not self.gateway.capacity.acquire(timeout=1.0):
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


def serve(workspace, cli, handler):
    local = client.device(cli, workspace.tailnet_host)
    gateway = Gateway(cli, workspace, local, handler)
    with ExitStack() as stack:
        listeners = [stack.enter_context(Listener(gateway, ip)) for ip in local.ips]
        gateway.listeners = tuple(listeners)
        workspace.https_probe = gateway.probe
        for server in [*listeners, workspace]:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            stack.callback(server.shutdown)
        stack.callback(gateway.stopped.set)
        gateway.maintain()

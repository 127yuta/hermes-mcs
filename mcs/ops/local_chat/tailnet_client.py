"""Identify this Mac and the kernel-reported TCP peer through its local Tailscale service."""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import ipaddress
import json
import os
import re
import socket
import subprocess
import sys

from mcs_config import TAILNET_HOST

NETWORKS = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))


def run(cli, *argv, timeout=30):
    """Do not inherit credentials or proxy settings, invoke a shell or echo the response."""
    try:
        # Without this flag the macOS GUI can open instead of the CLI when started by launchd.
        env = {key: os.environ[key] for key in ("HOME", "PATH", "TMPDIR", "USER", "LOGNAME", "LANG", "LC_ALL")
               if key in os.environ}
        env["TAILSCALE_BE_CLI"] = "1"
        return subprocess.run([cli, *argv], capture_output=True, text=True, timeout=timeout, env=env,
                              stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired, UnicodeError):
        return None


def response(done):
    if done is None or done.returncode:
        return None
    try:
        data = json.loads(done.stdout)
    except (ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def owner_login(status, host):
    """The signed-in, untagged owner of this exact Mac. Missing identity is never a wildcard."""
    try:
        node = status["Self"]
        if (status["BackendState"] != "Running" or node.get("Tags") or node.get("Expired")
                or not node["UserID"] or node["DNSName"].rstrip(".").lower() != host
                or not TAILNET_HOST.fullmatch(host)):
            return None
        login = status["User"][str(node["UserID"])]["LoginName"]
        return (login.strip().lower() or None) if isinstance(login, str) else None
    except (KeyError, AttributeError, TypeError, ValueError):
        return None


def address(value):
    """Only single Tailscale node addresses. No zones, IPv4-mapped IPv6 or subnet routes."""
    if not isinstance(value, str) or "%" in value:
        raise ValueError("invalid_address")
    ip = ipaddress.ip_address(value)
    if not any(ip in network for network in NETWORKS):
        raise ValueError("not_tailnet")
    return ip


class Unconfirmed(Exception):
    """The local state could not be read (a time limit or a temporary error): neither the same nor a change."""


Unanswered = Unconfirmed

# Backend states of a Tailscale that is still starting: they say nothing yet about this Mac's identity.
STARTING_STATES = frozenset({"NoState", "Starting"})


def tunnel(ips):
    """Require all advertised addresses to belong uniquely to the same active macOS tunnel.

    Raises Unconfirmed when the interfaces could not be listed or the tunnel is transiently
    absent, not yet UP, or vanishes before its index can be resolved."""
    if sys.platform != "darwin":
        return None
    result = run("/sbin/ifconfig", "-a", timeout=3)
    if result is None or result.returncode:
        raise Unconfirmed("interfaces_unavailable")
    blocks = re.split(r"(?m)^(?=[^\s])", result.stdout)
    names = set()
    for ip in ips:
        matches = [b for b in blocks if re.search(rf"(?m)^\s+inet6? {re.escape(ip)}\s", b)]
        if not matches:
            raise Unconfirmed("tunnel_not_ready")
        if len(matches) != 1:
            return None
        header = matches[0]
        if not re.match(r"utun[0-9]+:", header):
            return None
        if not re.match(r"utun[0-9]+: flags=[0-9a-fA-F]+<UP,", header):
            raise Unconfirmed("tunnel_down")
        names.add(header.split(":", 1)[0])
    if len(names) == 1:
        try:
            return socket.if_nametoindex(names.pop())
        except OSError:
            raise Unconfirmed("interface_index_unavailable") from None
    return None


@dataclass(frozen=True, repr=False)
class Node:
    """An untagged node in this specific tailnet, from the local network map."""
    name: str
    login: str
    user_id: int
    node_id: str
    public_key: str
    ips: tuple[str, ...]


@dataclass(frozen=True, repr=False)
class Peer:
    """A verified node, independent of a staff identity. Never sourced from HTTP."""
    key: str
    owner: str
    label: str
    login: str
    personal_owner: bool


@dataclass(frozen=True, repr=False)
class Device:
    host: str
    login: str
    user_id: int
    node_id: str
    ips: tuple[str, ...]
    interface: int
    peers: frozenset[Node] = field(default_factory=frozenset, compare=False)

    @property
    def identity(self):
        """Pin the approved node and account across restarts without saving the login in config."""
        data = json.dumps([self.host, self.login, self.user_id, self.node_id], separators=(",", ":"))
        return hashlib.sha256(data.encode()).hexdigest()

    @property
    def self_node(self):
        return Node(self.host, self.login, self.user_id, self.node_id, "", self.ips)

    def identify(self, node):
        # A new IP or rotated node key must not force re-enrollment. Changing
        # the node owner must neither inherit an approval nor evade a block.
        key = hashlib.sha256(json.dumps([self.identity, node.node_id]).encode()).hexdigest()
        owner = hashlib.sha256(json.dumps([node.user_id, node.login]).encode()).hexdigest()
        return Peer(key, owner, node.name.partition(".")[0], node.login,
                    node.user_id == self.user_id and node.login == self.login)

    def named_peer(self, name):
        """A local administrator selects an exact MagicDNS name, never an IP or a substring."""
        name = name.strip().lower().rstrip(".")
        matches = [node for node in (self.self_node, *self.peers) if name in (node.name, node.name.partition(".")[0])]
        if len(matches) != 1:
            raise ValueError("unknown_device")
        return self.identify(matches[0])


def _members(status, suffix):
    """Candidates only. Non-owner nodes also need an explicit, current local approval."""
    peers = set()
    for row in (status.get("Peer") or {}).values():
        try:
            if (row.get("Tags") or row.get("ShareeNode") or row.get("Sharer") or row.get("Expired")
                    or row.get("IsWireGuardOnly") or row.get("UnsignedPeerAPIOnly")
                    or row.get("MachineAuthorized") is False):
                continue
            uid, stable, key = row["UserID"], row["ID"], row["PublicKey"]
            profile = status["User"][str(uid)]
            name = row["DNSName"].rstrip(".").lower()
            login = profile["LoginName"].strip().lower()
            if (type(uid) is not int or uid <= 0 or profile["ID"] != uid or not login
                    or not isinstance(key, str) or not key or not isinstance(stable, str) or not stable
                    or not TAILNET_HOST.fullmatch(name) or name.partition(".")[2] != suffix):
                continue
            ips = tuple(str(address(ip)) for ip in row["TailscaleIPs"])
            if ips:
                peers.add(Node(name, login, uid, stable, key, ips))
        except (KeyError, AttributeError, TypeError, ValueError):
            continue
    return frozenset(peers)


def device(cli, host, *, unanswered=None):
    """Resolve the approved MagicDNS name and exclusively owned interface. Never guess an address.

    None when this Mac is not that device; ``unanswered`` (None unless given) when tailscale or ifconfig
    did not answer, which proves neither."""
    try:
        return current_device(cli, host)
    except Unconfirmed:
        return unanswered


def current_device(cli, host):
    """The approved device, or None once Tailscale answered with anything else (signed out, expired, tagged,
    another account, lost certificate domain or addresses). Raises Unconfirmed when there was no usable
    answer: a time limit, a failed command, unreadable output, a backend still starting or unreadable interfaces."""
    if not cli:
        return None
    status = response(run(cli, "status", "--json", timeout=5))
    # A malformed state (missing, or not a string) proves nothing either way: unconfirmed,
    # never a confirmed change — and never a TypeError escaping into the caller's maintenance.
    backend = status.get("BackendState") if status is not None else None
    if not isinstance(backend, str) or backend in STARTING_STATES:
        raise Unconfirmed("status_unavailable")
    login = owner_login(status, host)
    if not login:
        return None
    try:
        node = status["Self"]
        uid, stable = node["UserID"], node["ID"]
        if (type(uid) is not int or uid <= 0 or not isinstance(stable, str) or not stable
                or status["User"][str(uid)]["ID"] != uid or node.get("ShareeNode")
                or not isinstance(status["CertDomains"], list) or host not in status["CertDomains"]
                or status["MagicDNSSuffix"].rstrip(".").lower() != host.partition(".")[2]):
            return None
        ips = tuple(sorted(str(address(ip)) for ip in node["TailscaleIPs"]))
        if not ips or len(set(ips)) != len(ips) or set(ips) != set(status["TailscaleIPs"]):
            return None
        index = tunnel(ips)
        if index:
            return Device(host, login, uid, stable, ips, index, _members(status, host.partition(".")[2]))
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        pass
    return None


def verified_peer(cli, local, peer):
    """Match the kernel TCP peer to both WhoIs and the live network map, including its node key."""
    try:
        ip, port = address(peer[0]), peer[1]
        if type(port) is not int or not 0 < port < 65536:
            return None
        endpoint = f"[{ip}]:{port}" if ip.version == 6 else f"{ip}:{port}"
        data = response(run(cli, "whois", "--json", "--proto=tcp", endpoint, timeout=4))
        node, profile = data["Node"], data["UserProfile"]
        matches = [n for n in (local.self_node, *local.peers) if str(ip) in n.ips]
        if len(matches) != 1:
            return None
        member = matches[0]
        if (node.get("Expired") or node.get("Tags") or node.get("Sharer") or node.get("ShareeNode")
                or node.get("IsWireGuardOnly") or node.get("UnsignedPeerAPIOnly")
                or node["StableID"] != member.node_id or node["User"] != member.user_id
                or profile["ID"] != member.user_id or profile["LoginName"].strip().lower() != member.login
                or node["Name"].rstrip(".").lower() != member.name
                or not isinstance(node["Addresses"], list) or f"{ip}/{ip.max_prefixlen}" not in node["Addresses"]):
            return None
        if str(ip) in local.ips:
            return local.identify(member) if node.get("MachineAuthorized") is True else None
        if (member.node_id == local.node_id or node["Key"] != member.public_key
                or ("MachineAuthorized" in node and node["MachineAuthorized"] is not True)):
            return None
        return local.identify(member)
    except (KeyError, IndexError, AttributeError, TypeError, ValueError):
        return None


def peer_login(cli, local, peer):
    """The setup probe is strictly owner-only, even when a shared PC is authorized."""
    member = verified_peer(cli, local, peer)
    return member.login if member and member.personal_owner else None

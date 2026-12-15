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


def tunnel(ips):
    """Require all advertised addresses to belong uniquely to the same active macOS tunnel."""
    if sys.platform != "darwin":
        return None
    result = run("/sbin/ifconfig", "-a", timeout=3)
    if result is None or result.returncode:
        return None
    blocks = re.split(r"(?m)^(?=[^\s])", result.stdout)
    names = set()
    for ip in ips:
        matches = [b for b in blocks if re.search(rf"(?m)^\s+inet6? {re.escape(ip)}\s", b)]
        if len(matches) != 1 or not re.match(r"utun[0-9]+: flags=[0-9a-fA-F]+<UP,", matches[0]):
            return None
        names.add(matches[0].split(":", 1)[0])
    if len(names) == 1:
        return socket.if_nametoindex(names.pop())
    return None


@dataclass(frozen=True, repr=False)
class Device:
    host: str
    login: str
    user_id: int
    node_id: str
    ips: tuple[str, ...]
    interface: int
    peers: frozenset[tuple[str, str, str]] = field(default_factory=frozenset, compare=False)

    @property
    def identity(self):
        """Pin the approved node and account across restarts without saving the login in config."""
        data = json.dumps([self.host, self.login, self.user_id, self.node_id], separators=(",", ":"))
        return hashlib.sha256(data.encode()).hexdigest()


def _owned_peers(status, uid):
    """Only same-account untagged nodes in the current network map; never a shared node or a subnet route."""
    peers = set()
    for row in (status.get("Peer") or {}).values():
        if (row.get("UserID") != uid or row.get("Tags") or row.get("ShareeNode") or row.get("Expired")
                or not row.get("PublicKey") or not row.get("ID")):
            continue
        for ip in row.get("TailscaleIPs") or ():
            peers.add((ip, row["ID"], row["PublicKey"]))
    return frozenset(peers)


def device(cli, host):
    """Resolve the approved MagicDNS name and exclusively owned interface. Never guess an address."""
    status = response(run(cli, "status", "--json", timeout=5)) if cli else None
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
            return Device(host, login, uid, stable, ips, index, _owned_peers(status, uid))
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        pass
    return None


def peer_login(cli, local, peer):
    """Look up the TCP source given by getpeername(), never a request header or a forwarded address."""
    try:
        ip, port = address(peer[0]), peer[1]
        if type(port) is not int or not 0 < port < 65536:
            return None
        endpoint = f"[{ip}]:{port}" if ip.version == 6 else f"{ip}:{port}"
        data = response(run(cli, "whois", "--json", "--proto=tcp", endpoint, timeout=4))
        node, profile = data["Node"], data["UserProfile"]
        if (node.get("Expired") or node.get("Tags") or node.get("Sharer")
                or node.get("IsWireGuardOnly") or node.get("UnsignedPeerAPIOnly") or not node["StableID"]
                or node["User"] != local.user_id or profile["ID"] != local.user_id
                or profile["LoginName"].strip().lower() != local.login
                or node["Name"].rstrip(".").lower().partition(".")[2] != local.host.partition(".")[2]
                or not isinstance(node["Addresses"], list) or f"{ip}/{ip.max_prefixlen}" not in node["Addresses"]):
            return None
        if str(ip) in local.ips:
            return local.login if node["StableID"] == local.node_id and node.get("MachineAuthorized") is True else None
        # Tailscale reports MachineAuthorized for the local node. For a remote node require independent,
        # exact agreement between WhoIs and status on its address, stable ID and current node key.
        if (node["StableID"] == local.node_id or ("MachineAuthorized" in node and node["MachineAuthorized"] is not True)
                or (str(ip), node["StableID"], node["Key"]) not in local.peers):
            return None
        return local.login
    except (KeyError, IndexError, AttributeError, TypeError, ValueError):
        return None

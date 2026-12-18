"""Verify the resident screen's WebAuthn profile: discoverable ES256 keys, UV, no attestation."""
from __future__ import annotations

import base64
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import os
import re
import subprocess

from mcs_util import strict_json

# SubjectPublicKeyInfo for id-ecPublicKey / prime256v1 followed by an uncompressed point.
_P256 = bytes.fromhex("3059301306072a8648ce3d020106082a8648ce3d030107034200")
_OPENSSL = "/usr/bin/openssl"


def _require(value):
    if not value:
        raise ValueError("passkey_invalid")


def encode(value):
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _decode(text, limit):
    _require(isinstance(text, str) and 0 < len(text) <= 2 * limit and re.fullmatch(r"[A-Za-z0-9_-]+", text))
    raw = base64.b64decode(text + "=" * (-len(text) % 4), altchars=b"-_", validate=True)
    _require(len(raw) <= limit and encode(raw) == text)
    return raw


class _Reader:
    """Definite-length CBOR subset for a none attestation, EC2 key and optional extension map."""
    def __init__(self, raw):
        self.raw = raw
        self.offset = 0

    def take(self, size):
        end = self.offset + size
        _require(end <= len(self.raw))
        chunk, self.offset = self.raw[self.offset:end], end
        return chunk

    def item(self, depth=0):
        _require(depth <= 4)
        major, n = divmod(self.take(1)[0], 32)
        if major == 7:
            _require(n in (20, 21, 22))
            return None if n == 22 else n == 21
        if n >= 24:
            _require(n <= 26)
            size = 1 << (n - 24)
            n = int.from_bytes(self.take(size), "big")
            _require(n >= {1: 24, 2: 256, 4: 65536}[size])
        if major in (0, 1):
            return n if major == 0 else -1 - n
        if major in (2, 3):
            chunk = self.take(n)
            return chunk if major == 2 else chunk.decode("utf-8")
        if major == 4:
            _require(n <= 16)
            return [self.item(depth + 1) for _ in range(n)]
        _require(major == 5 and n <= 16)
        result = {}
        for _ in range(n):
            key = self.item(depth + 1)
            _require(type(key) in (int, str) and key not in result)
            result[key] = self.item(depth + 1)
        return result

    def finish(self):
        _require(self.offset == len(self.raw))


def _openssl(args, data, *, fds=()):
    """Only the system crypto implementation handles point parsing and ECDSA verification."""
    try:
        result = subprocess.run([_OPENSSL, *args], input=data, pass_fds=fds, timeout=5,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                env={"LC_ALL": "C", "OPENSSL_CONF": os.devnull})
    except (OSError, subprocess.TimeoutExpired):
        raise RuntimeError("passkey_verifier_unavailable") from None
    _require(result.returncode == 0)


@contextmanager
def _pipe(value):
    # The fixed-size public key and DER signature fit in a single pipe write.
    read, write = os.pipe()
    try:
        with os.fdopen(write, "wb") as stream:
            stream.write(value)
        yield read
    finally:
        os.close(read)


def _verify(point, signature, message):
    _require(len(point) == 65 and point[0] == 4 and 8 <= len(signature) <= 72)
    _require(signature[0] == 0x30 and signature[1] == len(signature) - 2)
    public = b"-----BEGIN PUBLIC KEY-----\n" + base64.encodebytes(_P256 + point) + b"-----END PUBLIC KEY-----\n"
    with _pipe(public) as key, _pipe(signature) as sig:
        _openssl(["dgst", "-sha256", "-verify", f"/dev/fd/{key}", "-signature", f"/dev/fd/{sig}"],
                 message, fds=(key, sig))


def credential_hash(credential):
    _require(isinstance(credential, dict) and credential.get("type") == "public-key")
    return hashlib.sha256(_decode(credential.get("id"), 1023)).hexdigest()


def _client(credential, kind, challenge, origin):
    data = _decode(credential.get("clientDataJSON"), 4096)
    client = strict_json(data.decode("utf-8"))
    _require(isinstance(client, dict) and client.get("type") == "webauthn." + kind
             and client.get("challenge") == challenge and client.get("origin") == origin
             and client.get("crossOrigin", False) is False and "topOrigin" not in client)
    return hashlib.sha256(data).digest()


def _authenticator(raw, rp, creating):
    reader = _Reader(raw)
    _require(reader.take(32) == hashlib.sha256(rp.encode("ascii")).digest())
    flags = reader.take(1)[0]
    # User presence AND user verification. A backed-up credential must be backup-eligible.
    _require(flags & 0x05 == 0x05 and bool(flags & 0x40) == creating and flags & 0x18 != 0x10)
    count = int.from_bytes(reader.take(4), "big")
    return reader, flags, count


def _end(reader, flags):
    if flags & 0x80:
        _require(isinstance(reader.item(), dict))
    reader.finish()


@dataclass(frozen=True, repr=False)
class Credential:
    digest: str
    point: bytes
    count: int
    backup_eligible: bool
    credential_id: str


def register(credential, challenge, origin, rp):
    """Parse only the format requested by the RP. The staff invitation authorizes enrollment."""
    digest = credential_hash(credential)
    _client(credential, "create", challenge, origin)
    obj = _Reader(_decode(credential.get("attestationObject"), 8192))
    att = obj.item()
    obj.finish()
    _require(isinstance(att, dict) and set(att) == {"fmt", "attStmt", "authData"}
             and att["fmt"] == "none" and att["attStmt"] == {} and isinstance(att["authData"], bytes))
    reader, flags, count = _authenticator(att["authData"], rp, True)
    reader.take(16)  # AAGUID is never an identity or authorization input.
    length = int.from_bytes(reader.take(2), "big")
    _require(1 <= length <= 1023 and hashlib.sha256(reader.take(length)).hexdigest() == digest)
    key = reader.item()
    _end(reader, flags)
    _require(isinstance(key, dict) and set(key) == {1, 3, -1, -2, -3}
             and all(type(key[k]) is int for k in (1, 3, -1))
             and (key[1], key[3], key[-1]) == (2, -7, 1)
             and all(isinstance(key[k], bytes) and len(key[k]) == 32 for k in (-2, -3)))
    point = b"\x04" + key[-2] + key[-3]
    _openssl(["ec", "-pubin", "-inform", "DER", "-noout"], _P256 + point)
    return Credential(digest, point, count, bool(flags & 8), credential["id"])


def authenticate(credential, challenge, origin, rp, stored):
    """Verify a discoverable assertion against its stored key and random user handle."""
    _require(credential_hash(credential) == stored["credential_hash"] and stored["rp_id"] == rp)
    _require(credential.get("userHandle") == stored["user_handle"])
    client_hash = _client(credential, "get", challenge, origin)
    raw = _decode(credential.get("authenticatorData"), 4096)
    reader, flags, count = _authenticator(raw, rp, False)
    _end(reader, flags)
    _require(bool(flags & 8) == bool(stored["backup_eligible"]))
    _require(count > stored["sign_count"] or count == stored["sign_count"] == 0)
    _verify(stored["public_key"], _decode(credential.get("signature"), 72), raw + client_hash)
    return count

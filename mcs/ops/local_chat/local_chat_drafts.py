"""Process-only recovery for unsent editor input. This route never submits a clinical operation."""
from collections import Counter, OrderedDict
from dataclasses import dataclass
from pathlib import Path
import secrets
import sqlite3
import threading
import time

import homecare_records
import homecare_sessions
import homecare_settings
import local_chat_homecare as hc
from mcs_util import payload_hash, positive, strict_json, valid_hash

ROUTE = "api/hc/editor-draft"
TTL = 2 * 60 * 60
MAX_VALUE = 48 * 1024
STAFF_BYTES = 2 * 1024 * 1024
TOTAL_BYTES = 32 * 1024 * 1024
STAFF_KEYS = 128
TOTAL_KEYS = 4096


class _Conflict(Exception):
    pass


class _Full(Exception):
    pass


@dataclass(frozen=True, repr=False)
class _Draft:
    version: str
    previous: str | None
    value: bytes | None
    expires: float


class Store:
    """One revision per editor. Even an empty read issues a fence against late saves after a drop."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._entries = OrderedDict()
        self._sizes = Counter()
        self._total = 0
        self._timer = None

    def _remove(self, key):
        size = len(self._entries.pop(key).value or b"")
        self._total -= size
        self._sizes[key[0]] -= size
        if not self._sizes[key[0]]:
            del self._sizes[key[0]]

    def _purge(self, now):
        # Expiry order is insertion order. Reads and retries never extend a draft's lifetime.
        while self._entries:
            key = next(iter(self._entries))
            if self._entries[key].expires > now:
                break
            self._remove(key)

    def _arm(self, now):
        if self._timer is None and self._entries:
            delay = next(iter(self._entries.values())).expires - now
            timer = threading.Timer(max(0, delay), self._expire)
            timer.daemon = True
            timer.start()
            self._timer = timer

    def _expire(self):
        with self._lock:
            self._timer = None
            now = self._clock()
            self._purge(now)
            self._arm(now)

    def _room(self, actor):
        # Only empty revisions can be reclaimed. A missing revision never authorizes a write.
        own = sum(key[0] == actor for key in self._entries) >= STAFF_KEYS
        if own or len(self._entries) >= TOTAL_KEYS:
            for key, item in self._entries.items():
                if item.value is None and (not own or key[0] == actor):
                    self._remove(key)
                    return
            raise _Full

    def apply(self, actor, scope, key, op, version, value, *, audience=False, directory=None):
        owner = actor, scope, key, audience
        ident = (*owner, directory)
        with self._lock:
            now = self._clock()
            self._purge(now)
            item = self._entries.get(ident)
            # Retiring a communication never returns text. A changed roster alone must not
            # prevent the final write from checking actual recipients. On a miss, match
            # the exact live revision within the same authority and editor under this lock.
            if audience and op == "drop" and version and (not item or item.version != version):
                for candidate, draft in self._entries.items():
                    if draft.version == version and candidate[:-1] == owner:
                        ident, item = candidate, draft
                        break
            if op == "read":
                if version and (not item or version != item.version):
                    raise _Conflict
                if not item:
                    self._room(actor)
                    item = _Draft(secrets.token_hex(32), None, None, now + TTL)
                    self._entries[ident] = item
            elif not item or not version:
                raise _Conflict
            elif item.version != version:
                # A lost response can be retried only for the last accepted operation and exact payload.
                # Communication editors use a successful drop as permission to post.
                # A second tab must never receive that permission, even for identical content.
                if audience or item.previous != version or item.value != value:
                    raise _Conflict
            else:
                delta = len(value or b"") - len(item.value or b"")
                if self._total + delta > TOTAL_BYTES or self._sizes[actor] + delta > STAFF_BYTES:
                    raise _Full
                item = _Draft(secrets.token_hex(32), version, value, now + TTL)
                self._entries[ident] = item
                self._entries.move_to_end(ident)
                self._total += delta
                self._sizes[actor] += delta
            self._arm(now)
            return {"version": item.version, "value": item.value.decode() if item.value is not None else None}


STORE = Store()


def _identity(handler, db, actor, write_level, audience):
    """Recheck authorization after reading the body, without opening any writable connection."""
    server = handler.server
    staff = db.execute("SELECT version,admin FROM staff WHERE staff_id=? AND active=1", (actor,)).fetchone()
    if not staff:
        raise PermissionError
    if server.tailnet_host:
        header = handler._cookie_header()
        cookie = hc.session_cookie(header)
        if not handler.user or handler.user["staff_id"] != actor or not cookie:
            raise PermissionError
        if handler.device_policy and handler.device_policy.shared and not hc._shared_unlocked(header, cookie):
            raise PermissionError
        user = homecare_sessions.resolve(db, cookie, handler.login, peer=handler.verified_peer)
        if not user or user["staff_id"] != actor or user["admin"] != handler.user["admin"]:
            raise PermissionError
        level = "clinical_confirm"
        session = hc.screen_id(cookie)
    else:
        # A selected operator on a local launch is not a signed-in session.
        level = homecare_settings.value(db, server.homecare_registry, "core.security.normal_mode_write_level")
        if level not in ("nonclinical_write", "clinical_draft"):
            raise PermissionError
        version = db.execute("SELECT version FROM homecare_settings "
                             "WHERE key='core.security.normal_mode_write_level'").fetchone()
        session = ("local", level, version[0] if version else 0)
    # An editor opened under a different policy cannot start a fresh draft here.
    if write_level != level:
        raise PermissionError
    # Hash the authority, not the entire medical ledger. Unrelated note edits do not revoke other editors.
    assignments = [tuple(row) for row in db.execute(
        "SELECT assignment_id,patient_id,role FROM care_team WHERE staff_id=? AND ended_at IS NULL "
        "ORDER BY patient_id,role,assignment_id", (actor,))]
    # Staff decisions are append-only, including unlink and relink. Import holds are separate
    # audit events. The opaque editor key cannot tell us which room changed, so fail closed.
    links = db.execute("SELECT max(link_id) FROM patient_mcs_links").fetchone()[0]
    review = db.execute("SELECT max(event_id) FROM audit_events INDEXED BY audit_events_kind_entity "
                        "WHERE kind='import.mcs_channel.review'").fetchone()[0]
    allowed = None if server.allowed is None else sorted(server.allowed)
    # Only messages and tasks resolve names against the active directory. Keep the snapshot
    # server-side so a stale browser cannot restore a draft to a namesake after a staff change.
    directory = [tuple(row) for row in db.execute(
        "SELECT staff_id,name FROM staff WHERE active=1 ORDER BY staff_id")] if audience else None
    # The resident CSRF secret may survive a relaunch. ChatServer.token never does.
    authority = payload_hash([server.token, session, actor, tuple(staff), homecare_records.qualifications(db, actor),
                              assignments, links, review, allowed])
    return authority, payload_hash(directory) if audience else None


def _scope(handler, actor, write_level, audience):
    server = handler.server
    if server.homecare is None or server.read_only:
        raise PermissionError
    path = Path(server.homecare)
    before = path.stat()
    with hc.directory_snapshot(path) as db:
        authority, directory = _identity(handler, db, actor, write_level, audience)
    after = path.stat()
    if (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino):
        raise _Conflict
    return payload_hash([before.st_dev, before.st_ino, authority]), directory


def handle(handler, body):
    """Called after route authentication and CSRF, before actor substitution. No body reaches the access log."""
    if not isinstance(body, dict):
        return handler._error(400, "bad_request")
    op, actor, key, version = (body.get(field) for field in ("op", "actor", "key", "version"))
    write_level = body.get("write_level")
    audience = "audience" in body
    if audience and body["audience"] is not True:
        return handler._error(400, "bad_request")
    fields = {"op", "actor", "key", "version", "write_level"}
    if audience:
        fields.add("audience")
    if op == "save":
        fields.add("value")
    if (op not in ("read", "save", "drop") or body.keys() != fields or not positive(actor)
            or write_level not in ("nonclinical_write", "clinical_draft", "clinical_confirm")
            or not valid_hash(key) or version != "" and not valid_hash(version)):
        return handler._error(400, "bad_request")
    value = None
    if op == "save":
        try:
            if not isinstance(body["value"], str):
                raise ValueError
            value = body["value"].encode()
            if len(value) > MAX_VALUE:
                return handler._error(413, "draft_too_large")
            strict_json(body["value"])
        except (ValueError, RecursionError):
            return handler._error(400, "bad_request")
    try:
        scope, directory = _scope(handler, actor, write_level, audience)
        result = STORE.apply(actor, scope, key, op, version, value, audience=audience, directory=directory)
        if op == "read" and result["value"] is not None:
            if (scope, directory) != _scope(handler, actor, write_level, audience):
                raise _Conflict
    except _Conflict:
        return handler._error(409, "version_conflict")
    except _Full:
        return handler._error(429, "draft_capacity")
    except (PermissionError, ValueError):
        return handler._error(403, "auth_required")
    except (OSError, RuntimeError, sqlite3.Error):
        return handler._error(503, "storage_unavailable")
    return handler._json(200, result, compress=False)

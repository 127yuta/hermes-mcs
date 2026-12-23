"""管理者が明示した地図の取得・中止・復元と、端末内での世代の切替を管理する。"""
from contextlib import closing, suppress
import fcntl
import hashlib
import os
from pathlib import Path
import secrets
import sqlite3
import stat
import sys
import threading
import time
import zlib

import homecare_map_builder as builder
import homecare_map_files as files
import homecare_map_source as source
from homecare_map_source import MapError
import homecare_records as records
import homecare_store as store
from safe_io import fsync_dir, open_lock_file

_DEFAULT_RADIUS = 25
_RUNNING = "status IN ('running','cancelling')"
_PUBLIC = ("update_id", "started", "finished", "status", "radius", "edition", "bytes", "lines", "arcs", "problem")
_TIMEOUT = 60 * 60


def _summary(row):
    return {key: row[key] for key in _PUBLIC} if row else None


def _revision(db, center):
    last = db.execute("SELECT update_id,status FROM visit_map_updates ORDER BY update_id DESC LIMIT 1").fetchone()
    return hashlib.sha256(repr((center, tuple(last) if last else None)).encode()).hexdigest()


def _permission(db, actor, allowed):
    if allowed is not None:
        raise ValueError("project_not_allowed")
    records.require_actor(db, actor, admin=True)


def _finish(db, key, actor, status, *, problem=None, edition=None, file_id=None, digest=None,
            size=None, lines=None, arcs=None):
    if db.execute("UPDATE visit_map_updates SET status=?,finished=?,problem=?,edition=?,file_id=?,digest=?,"
                  f"bytes=?,lines=?,arcs=? WHERE update_id=? AND {_RUNNING}",
                  (status, time.time(), problem, edition, file_id, digest, size, lines, arcs, key)).rowcount != 1:
        raise store.Conflict("version_conflict")
    store.audit(db, actor, "map.result", key, None, {"status": status, "problem": problem, "edition": edition})


class MapDownloads:
    """One writer per private ledger, including when two local workspaces are running."""

    def __init__(self, ledger, registry):
        self.ledger = Path(ledger).resolve()
        self.files = files.Files(self.ledger, registry)
        self.registry = registry
        self.progress = None
        self.thread = None
        self.stopping = threading.Event()

    def _lock(self, *, create):
        path = self.files.directory(create=create) / "download.lock"
        fd = open_lock_file(path) if create else os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise MapError("storage")
            fcntl.flock(fd, (fcntl.LOCK_EX if create else fcntl.LOCK_SH) | fcntl.LOCK_NB)
            return fd
        except BaseException:
            os.close(fd)
            raise

    def _abandoned(self, key):
        try:
            os.close(self._lock(create=False))
        except BlockingIOError:
            return False
        except (MapError, OSError):
            pass
        # The worker commits its result before releasing the lease. The caller's snapshot can
        # predate that commit, so only a fresh read distinguishes a finished job from a lost one.
        with closing(store.connect_readonly(self.ledger)) as db:
            return db.execute(f"SELECT 1 FROM visit_map_updates WHERE update_id=? AND {_RUNNING}",
                              (key,)).fetchone() is not None

    def status(self, db, actor, allowed, *, before=None):
        _permission(db, actor, allowed)
        center = files.office(db, self.registry)
        current = files.published(db)
        prior = files.previous(db, current)
        active = _summary(current)
        if current:
            version = self.files.version(current)
            active["available"] = version is not None
            active["outdated"] = version not in (None, builder.VERSION)
            active["moved"] = current["office_hash"] != files.fingerprint(center)
        if prior and (prior["office_hash"] != files.fingerprint(center) or not self.files.available(prior)):
            prior = None
        rows = db.execute("SELECT * FROM visit_map_updates WHERE (? IS NULL OR update_id<?) "
                          "ORDER BY update_id DESC LIMIT 11", (before, before)).fetchall()
        history = [_summary(row) for row in rows[:10]]
        job = _summary(db.execute(f"SELECT * FROM visit_map_updates WHERE {_RUNNING}").fetchone())
        if job and self._abandoned(job["update_id"]):
            for row in history:
                if row["update_id"] == job["update_id"]:
                    row.update(status="failed", problem="interrupted")
            job = None
        progress = self.progress
        if job and progress and progress["update_id"] == job["update_id"]:
            job["progress"] = progress
        return {"revision": _revision(db, center), "center": center, "default_radius": _DEFAULT_RADIUS,
                "current": active, "previous": _summary(prior), "job": job, "history": history, "more": len(rows) > 10}

    def change(self, db, body, op, ctx):
        actor = body.get("actor")
        context = ctx.actor_context or {}
        if context.get("resident") and context.get("staff_id") != actor:
            raise ValueError("actor_required")
        _permission(db, actor, ctx.allowed)
        if op == "map.cancel":
            key = body.get("update_id")
            if type(key) is not int or set(body) != {"actor", "update_id"}:
                raise ValueError("bad_request")
            with store.transaction(db):
                _permission(db, actor, ctx.allowed)
                if not db.execute("UPDATE visit_map_updates SET status='cancelling' "
                                  "WHERE status='running' AND update_id=?", (key,)).rowcount:
                    raise store.Conflict("version_conflict")
                store.audit(db, actor, op, key, None, {"status": "cancelling"})
            return {"ok": True, "update_id": key}
        restore = op == "map.restore"
        field = "update_id" if restore else "radius"
        if body.get("confirmed") is not True or set(body) != {"actor", "revision", "confirmed", field}:
            raise ValueError("bad_request")
        radius = body.get("radius", _DEFAULT_RADIUS)
        if (type(radius) not in (int, float) or not 0 < radius <= sys.float_info.max
                or restore and type(body[field]) is not int):
            raise ValueError("bad_request")
        radius = float(radius)
        try:
            fd = self._lock(create=True)
        except BlockingIOError as error:
            raise store.Conflict("version_conflict") from error
        except (MapError, OSError) as error:
            raise ValueError("route_unavailable") from error
        try:
            with store.transaction(db):
                _permission(db, actor, ctx.allowed)
                center = files.office(db, self.registry)
                if not center:
                    raise ValueError("route_unavailable")
                if body["revision"] != _revision(db, center) or self.stopping.is_set():
                    raise store.Conflict("version_conflict")
                # An exclusive lease proves no other process can finish these interrupted attempts.
                for old in db.execute(f"SELECT update_id,requested_by FROM visit_map_updates WHERE {_RUNNING}"):
                    _finish(db, *old, "failed", problem="interrupted")
                if restore:
                    prior = files.previous(db, files.published(db))
                    if (not prior or prior["update_id"] != body[field]
                            or prior["office_hash"] != files.fingerprint(center) or not self.files.available(prior)):
                        raise store.Conflict("version_conflict")
                    radius = prior["radius"]
                key = db.execute("INSERT INTO visit_map_updates(requested_by,started,radius,office_hash,status) "
                                 "VALUES(?,?,?,?,'running')",
                                 (actor, time.time(), radius, files.fingerprint(center))).lastrowid
                store.audit(db, actor, op, key, None, {"radius": radius})
                if restore:
                    _finish(db, key, actor, "restored", edition=prior["edition"], file_id=prior["file_id"],
                            digest=prior["digest"], size=prior["bytes"], lines=prior["lines"], arcs=prior["arcs"])
            if not restore:
                self.thread = threading.Thread(target=self._run, args=(fd, key, actor, center, radius),
                                               name="visit-map-download", daemon=True)
                try:
                    self.thread.start()
                except RuntimeError:
                    with store.transaction(db):
                        _finish(db, key, actor, "failed", problem="interrupted")
                else:
                    fd = None  # the worker holds the lease until publication or failure
            return {"ok": True, "update_id": key}
        finally:
            if fd is not None:
                os.close(fd)

    def close(self):
        self.stopping.set()
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=1)

    def _run(self, fd, key, actor, center, radius):
        try:
            with closing(store.connect(self.ledger, self.registry.modules)) as db:
                try:
                    self._acquire(db, key, actor, center, radius)
                except Exception as exc:
                    if isinstance(exc, MapError):
                        reason = exc.args[0]
                    elif isinstance(exc, (OSError, sqlite3.Error)):
                        reason = "storage"
                    elif isinstance(exc, (ValueError, TypeError, OverflowError, LookupError, StopIteration, zlib.error)):
                        reason = "format"
                    else:
                        reason = "interrupted"
                    with store.transaction(db):
                        _finish(db, key, actor, "cancelled" if reason == "cancelled" else "failed", problem=reason)
                self._clean(db)
        except (OSError, sqlite3.Error, RuntimeError, ValueError, MapError):
            # Losing the ledger or the process leaves a visible interrupted attempt.
            # Never change the published pointer or report a successful update here.
            pass
        finally:
            self.progress = None
            os.close(fd)

    def _check(self, db, key, actor, center):
        if self.stopping.is_set():
            raise MapError("interrupted")
        row = db.execute("SELECT status FROM visit_map_updates WHERE update_id=?", (key,)).fetchone()
        if not row or row["status"] != "running":
            raise MapError("cancelled")
        try:
            records.require_actor(db, actor, admin=True)
        except ValueError as error:
            raise MapError("permission") from error
        if files.office(db, self.registry) != center:
            raise MapError("moved")

    def _acquire(self, db, key, actor, center, radius):
        deadline = time.monotonic() + _TIMEOUT
        checked = 0
        region_number = total = 0

        def report(stage, *, done=0, size=0):
            nonlocal checked
            now = time.monotonic()
            if now >= deadline:
                raise MapError("timeout")
            if now - checked >= .4:
                self._check(db, key, actor, center)
                source.check_space(self.files.folder)
                checked = now
            self.progress = {"update_id": key, "stage": stage, "done": done, "size": size,
                             "region": region_number, "regions": total}

        self._clean(db)
        self._check(db, key, actor, center)
        regions, edition = source.editions(center, radius, report)
        current = files.published(db)
        if (current and current["office_hash"] == files.fingerprint(center) and current["radius"] == radius
                and current["edition"] == edition and self.files.version(current) == builder.VERSION):
            with store.transaction(db):
                self._check(db, key, actor, center)
                _finish(db, key, actor, "current", edition=edition)
            return
        total = len(regions)

        def load():
            nonlocal region_number
            for region_number, region in enumerate(regions, 1):
                self._check(db, key, actor, center)
                with source.download(region, edition, self.files.directory(), report) as stream:
                    yield stream

        token = secrets.token_hex(16)
        path = self.files.path(token)
        lines, arcs = builder.build(path, center, radius, load, report)
        digest = files.file_digest(path, report)
        path.chmod(0o400)
        with path.open("rb") as stream:
            os.fsync(stream.fileno())
            size = os.fstat(stream.fileno()).st_size
        fsync_dir(path.parent)
        with store.transaction(db):
            self._check(db, key, actor, center)
            _finish(db, key, actor, "ready", edition=edition, file_id=token, digest=digest,
                    size=size, lines=lines, arcs=arcs)

    def _clean(self, db):
        """Only remove our disposable generations, under the exclusive writer lease."""
        current = files.published(db)
        keep = {row["file_id"] for row in (current, files.previous(db, current)) if row}
        for path in self.files.directory().glob("map-*.sqlite"):
            token = path.stem.removeprefix("map-")
            if token in keep:
                continue
            with suppress(MapError, OSError):
                if path == self.files.path(token):
                    path.unlink()

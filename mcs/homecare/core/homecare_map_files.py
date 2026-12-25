"""地域地図の公開世代を検証し、訪問先を確認する間は一つの世代を使う。"""
from contextlib import closing, contextmanager
import hashlib
import os
import re
import sqlite3
import stat
from types import SimpleNamespace

import homecare_map_builder as builder
import homecare_map_graph as graph
from homecare_map_source import MapError
import homecare_roads as roads
import homecare_settings as settings
import homecare_store as store
from safe_io import make_private_dirs

_PUBLISHED = "SELECT * FROM visit_map_updates WHERE status IN ('ready','restored')"


def published(db):
    return db.execute(_PUBLISHED + " ORDER BY update_id DESC LIMIT 1").fetchone()


def previous(db, current):
    if current:
        return db.execute(_PUBLISHED + " AND file_id!=? ORDER BY update_id DESC LIMIT 1",
                          (current["file_id"],)).fetchone()
    return None


def office(db, registry):
    pair = settings.office_coordinates(db, registry)
    try:
        return roads.point(pair[::-1]) if pair else None
    except ValueError:
        return None


def fingerprint(center):
    return hashlib.sha256(repr(center).encode()).hexdigest()


def _private(info, check):
    return check(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077


def _require_map(info):
    if (not _private(info, stat.S_ISREG) or info.st_nlink != 1
            or not 0 < info.st_size <= builder.MAX_BYTES):
        raise MapError("invalid")


def _connect(path):
    return sqlite3.connect(path.absolute().as_uri() + "?mode=ro&immutable=1", uri=True)


def file_digest(path, report=None):
    digest = hashlib.sha256()
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        _require_map(os.fstat(stream.fileno()))
        while data := stream.read(1024 * 1024):
            if report:
                report("verifying")
            digest.update(data)
    return digest.hexdigest()


class Files:
    """Only the ledger can select a fixed filename under its own private map directory."""

    def __init__(self, ledger, registry):
        self.folder = ledger.with_name(ledger.name + ".visit-maps")
        self.registry = registry
        self._verified = {}  # file signature: conversion version

    def directory(self, *, create=False):
        if create:
            make_private_dirs(self.folder)
        if not _private(self.folder.lstat(), stat.S_ISDIR):
            raise MapError("storage")
        return self.folder

    def path(self, token):
        if not isinstance(token, str) or not re.fullmatch("[0-9a-f]{32}", token):
            raise MapError("invalid")
        return self.directory() / ("map-" + token + ".sqlite")

    def verify(self, row):
        """The path of an intact file and the version of the conversion that wrote it."""
        path = self.path(row["file_id"])
        info = path.lstat()
        _require_map(info)
        if info.st_size != row["bytes"]:
            raise MapError("invalid")
        signature = row["digest"], info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns
        verified = self._verified
        if signature not in verified:
            if file_digest(path) != row["digest"]:
                raise MapError("invalid")
            with closing(_connect(path)) as connection:
                version = connection.execute("PRAGMA user_version").fetchone()[0]
            verified = self._verified = {signature: version, **dict(list(verified.items())[:1])}
        return path, verified[signature]

    def version(self, row):
        """The conversion version, or None when the file cannot be used."""
        try:
            return self.verify(row)[1]
        except (OSError, MapError, sqlite3.Error):
            return None

    def available(self, row):
        return self.version(row) is not None

    def selected(self, db):
        row = published(db)
        if row and row["office_hash"] == fingerprint(office(db, self.registry)):
            return row
        return None

    def _open(self, row):
        connection = _connect(self.verify(row)[0])
        try:
            connection.execute("PRAGMA query_only=ON")
            connection.execute("PRAGMA trusted_schema=OFF")
            connection.execute("PRAGMA cache_size=-16000")
            return connection
        except BaseException:
            connection.close()
            raise

    @contextmanager
    def routing(self, db, configured):
        """Keep an explicit local road profile in priority and preserve the legacy opt-out."""
        row = self.selected(db)
        if not row:
            yield configured, None
            return
        try:
            connection = self._open(row)
        except (MapError, OSError, sqlite3.Error):
            yield configured, {"unavailable": True}
            return
        with closing(connection):
            region = graph.Graph(connection, row)
            use = getattr(configured, "state", "manual") in ("manual", "addresses") and bool(row["arcs"])
            display = {"generation": row["update_id"], "radius": row["radius"],
                       "center": office(db, self.registry), "edition": row["edition"],
                       "attribution": graph.ATTRIBUTION, "routing": use}
            if use:
                def recheck():
                    current = self.selected(db)
                    if not current or row["update_id"] != current["update_id"]:
                        raise store.Conflict("version_conflict")

                local = SimpleNamespace(region=region, local=True, state="ready", recheck=recheck,
                                        office=getattr(configured, "office", None))
                # Without a profile the planner defaults to this staff member's shift start.
                if hasattr(configured, "depart"):
                    local.depart = configured.depart
                configured = local
            try:
                yield configured, display
            finally:
                region.edges.cache_clear()

    def drawing(self, db, generation, bounds):
        row = self.selected(db)
        if type(generation) is not int or not row or row["update_id"] != generation:
            raise store.Conflict("version_conflict")
        try:
            with closing(self._open(row)) as connection:
                return graph.background(connection, bounds, office(db, self.registry), row["radius"])
        except (MapError, OSError, sqlite3.Error) as error:
            raise ValueError("route_unavailable") from error

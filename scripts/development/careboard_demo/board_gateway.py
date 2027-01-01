"""Answer the care board's requests in one process, without a listener, a thread or an installed ledger."""
from base64 import b64encode
from contextlib import closing
from email.message import Message
import hmac
from io import BytesIO
import json
from pathlib import Path
import re
from socketserver import BaseServer, TCPServer
import sqlite3
import time

import _mcs_path  # noqa: F401
import homecare_map_files
import homecare_route
import homecare_store
import mcs_local_chat as board
import mcs_util
import scenarios

_ROUTE = re.compile(r"api/[a-z0-9][a-z0-9._/-]*")
_TARGET = re.compile(r"[!-~]+")
_VALUE = re.compile(r"[ -~]*")
_HEADERS = {"GET": ("if-none-match", "x-mcs-csrf", "x-mcs-search"), "POST": ("content-type", "x-mcs-csrf")}


class _NoListener(TCPServer):
    """ChatServer ends in this constructor, which would otherwise open a socket."""

    def __init__(self, address, handler):
        BaseServer.__init__(self, address, handler)
        self.server_port = 1  # Internal loopback authority for ChatHandler._route.

    def server_close(self):
        pass


class _Board(board.ChatServer, _NoListener):
    """The ordinary local workspace."""


class _Request(board.ChatHandler):
    """Only the transport is replaced. ChatHandler validates and dispatches the request."""

    def __init__(self, server, method, target, headers, content):
        self.server = server
        self.command = method
        self.path = f"/{server.token}/{target}"
        self.rfile = BytesIO(content)
        self.headers = Message()
        self.headers["Host"] = f"127.0.0.1:{server.server_port}"
        self.headers["Origin"] = "http://" + self.headers["Host"]
        self.headers["Sec-Fetch-Site"] = "same-origin"
        self.headers["Content-Length"] = str(len(content))
        for name, value in headers.items():
            self.headers[name] = value
        if method == "GET":
            self.do_GET()
        else:
            self.do_POST()

    def _session(self):
        return {**super()._session(), "editor_drafts": False, "stamps": False, "local_ai": False, "summary": False}

    def _send(self, status, data=b"", mime="text/plain; charset=utf-8", headers=()):
        binary = not (mime.startswith("application/json") or "charset=utf-8" in mime.lower())
        self.response = {"status": status, "headers": {**dict(headers), "Content-Type": mime},
                         "binary": binary, "body": b64encode(data).decode() if binary else data.decode()}


def _utf8_size(value):
    if value is None:
        return None
    return len(value) if isinstance(value, bytes) else len(str(value).encode("utf-8"))


def _provide_octet_length():
    # The pinned browser runtime has SQLite 3.39. The board's queries use this scalar from 3.43.
    if sqlite3.sqlite_version_info >= (3, 43):
        return
    connect = sqlite3.connect

    def compatible(*args, **kwargs):
        db = connect(*args, **kwargs)
        db.create_function("octet_length", 1, _utf8_size, deterministic=True)
        return db

    sqlite3.connect = compatible


def _json(status, value):
    return {"status": status, "headers": {"Content-Type": "application/json"}, "binary": False,
            "body": json.dumps(value)}


def _refused(status, code):
    # Never repeat anything from the request.
    return _json(status, {"error": code})


class Gateway:
    """One disposable office, reached only through the reviewed table of operations."""

    def __init__(self, root: Path, snapshot: Path, operations: dict, modules=None, contributions=None):
        root = root.resolve()
        # Without MCS_ROOT the application means the installed ledger of this computer.
        if Path(mcs_util.HOME).resolve() != root:
            raise RuntimeError("unexpected_application_root")
        _provide_octet_length()
        self._limits = operations["limits"]
        self._allowed = frozenset(operations["allow"])
        self._large = frozenset(operations["large_body"])
        self.modules = tuple(scenarios.default_modules() if modules is None else modules)
        self.homecare, self.actor, self.example = scenarios.populate(root, snapshot, modules=self.modules,
                                                                     contributions=contributions)
        self._server = _Board(snapshot, None, homecare=self.homecare, modules=list(self.modules),
                              route_settings=homecare_route.RouteSettings(root / "route-settings.json"))
        # The visitor can move the office before the roads arrive.
        self._conversation = self._qr_practice = None
        with closing(self._ledger()) as db:
            self._office = homecare_map_files.office(db, self._server.homecare_registry)
            db.execute("PRAGMA query_only=ON")
            contributions = scenarios.CONTRIBUTIONS if contributions is None else contributions
            for name in self.modules:
                contribution = contributions.get(name)
                prepare = getattr(contribution, "exercises", None) if contribution is not None else None
                if prepare is None:
                    continue
                for key, (exercise, reason, sample) in prepare(db, self._server.homecare_registry,
                                                               self.actor, self.example).items():
                    if exercise is None:
                        self.example[f"{key}_unavailable"] = reason
                    else:
                        self.example[key] = sample
                        setattr(self, "_" + key, exercise)

    def _ledger(self):
        return homecare_store.connect(self.homecare, self._server.homecare_registry.modules, migrate=False)

    def close(self):
        self._server.server_close()

    def _refusal(self, method, target, headers, body, *, allowed):
        """The same checks and replies as request_gate.js, in the same order."""
        limits = self._limits
        if not all(isinstance(value, str) for value in (method, target, body)) or not isinstance(headers, dict):
            return _refused(400, "bad_request")
        # urlsplit drops tabs and newlines, so they must not get past the table.
        if not _TARGET.fullmatch(target) or "#" in target or "\\" in target:
            return _refused(400, "bad_request")
        if len(target) > limits["target"]:
            return _refused(414, "bad_request")
        route, _, query = target.partition("?")
        if not _ROUTE.fullmatch(route):
            return _refused(400, "bad_request")
        operation = f"{method} {route}"
        if operation not in allowed:
            return _refused(403, "demo_unavailable")
        if query.count("&") >= limits["query_fields"]:
            return _refused(400, "bad_request")
        for name, value in headers.items():
            limit = limits["search_header" if name == "x-mcs-search" else "header"]
            if (name not in _HEADERS[method] or not isinstance(value, str) or len(value) > limit
                    or not _VALUE.fullmatch(value)):
                return _refused(400, "bad_request")
        if body if method == "GET" else headers.get("content-type") != "application/json":
            return _refused(400, "bad_request")
        content = body.encode("utf-8", "surrogatepass")
        if len(content) > limits["large_body" if operation in self._large else "body"]:
            return _refused(413, "bad_request")
        if content.decode("utf-8", "replace") != body:  # a lone surrogate
            return _refused(400, "bad_request")
        return None

    def request(self, method, target, headers, body):
        refused = self._refusal(method, target, headers, body, allowed=self._allowed)
        if refused:
            return refused
        try:
            return _Request(self._server, method, target, headers, body.encode()).response
        except Exception:
            return _refused(500, "demo_request_failed")

    def conversation(self, headers, body):
        """A worker-only exercise. It cannot dispatch a request to the application."""
        refused = self._refusal("POST", "api/demo/conversation", headers, body, allowed={"POST api/demo/conversation"})
        if refused:
            return refused
        if (not self._conversation or not self._server.csrf
                or not hmac.compare_digest(headers.get("x-mcs-csrf", ""), self._server.csrf)):
            return _refused(403, "demo_unavailable")
        try:
            with closing(homecare_store.connect_readonly(self.homecare)) as db:
                return _json(*self._conversation.respond(db, body))
        except (ValueError, RecursionError):
            return _refused(400, "bad_request")
        except Exception:
            return _refused(500, "demo_request_failed")

    def qr_practice(self, headers, body):
        """A worker-only synthetic QR review and demo document draft handoff exercise."""
        refused = self._refusal("POST", "api/demo/qr-practice", headers, body, allowed={"POST api/demo/qr-practice"})
        if refused:
            return refused
        if (not self._qr_practice or not self._server.csrf
                or not hmac.compare_digest(headers.get("x-mcs-csrf", ""), self._server.csrf)):
            return _refused(403, "demo_unavailable")
        try:
            with closing(homecare_store.connect_readonly(self.homecare)) as db:
                return _json(*self._qr_practice.respond(db, body))
        except (ValueError, RecursionError):
            return _refused(400, "bad_request")
        except Exception:
            return _refused(500, "demo_request_failed")

    def install_map(self, region: dict, path: Path):
        """Adopt the build's verified roads. They belong to the office this tab started with."""
        if tuple(region["center"]) != self._office:
            raise ValueError("unexpected_office")
        site = self._server.map_downloads.files
        site.directory(create=True)
        key = region["digest"][:32]
        stored = site.path(key)
        path.rename(stored)
        stored.chmod(0o400)
        site.verify({**region, "file_id": key})
        now = time.time()
        with closing(self._ledger()) as db:
            db.execute("INSERT INTO visit_map_updates(requested_by,started,finished,radius,office_hash,status,"
                       "edition,file_id,digest,bytes,lines,arcs) VALUES(?,?,?,?,?,'ready',?,?,?,?,?,?)",
                       (self.actor, now, now, region["radius"], homecare_map_files.fingerprint(self._office),
                        region["edition"], key, region["digest"], region["bytes"], region["lines"], region["arcs"]))

"""Run the released care board's request handlers in a disposable WebAssembly worker."""
from base64 import b64encode
from email.message import Message
from io import BytesIO
import json
import os
from pathlib import Path
import sqlite3
import sys
import time

if sys.platform != "emscripten":
    raise RuntimeError("This entry point only runs inside the static demo worker.")

ROOT = Path("/demo")
ROOT.mkdir(mode=0o700)
os.environ["MCS_ROOT"] = str(ROOT)
sys.path.insert(0, "/app/mcs")


def _utf8_size(value):
    if value is None:
        return None
    return len(value) if isinstance(value, bytes) else len(str(value).encode("utf-8"))


# The pinned browser runtime has SQLite 3.39. Provide the UTF-8 scalar introduced
# in 3.43 on its private connections, including the byte bounds in patient_read_scope.
if sqlite3.sqlite_version_info < (3, 43):
    _open = sqlite3.connect

    def _connect(*args, **kwargs):
        db = _open(*args, **kwargs)
        db.create_function("octet_length", 1, _utf8_size, deterministic=True)
        return db

    sqlite3.connect = _connect

# The platform guard, in-memory root and SQLite compatibility must precede board imports.
import _mcs_path  # noqa: E402, F401
import homecare_map_files  # noqa: E402
import homecare_route  # noqa: E402
import homecare_store  # noqa: E402
import mcs_local_chat as board  # noqa: E402
import scenarios  # noqa: E402


class BrowserBoard(board.ChatServer):
    """Use the ordinary local workspace with no listener or service threads."""

    def server_bind(self):
        self.server_port = 1  # Internal loopback authority for ChatHandler._route.

    def server_activate(self):
        pass


class BrowserRequest(board.ChatHandler):
    """The Web Worker replaces only transport. ChatHandler validates and dispatches the request."""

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
        # Keep the query in the private request header all the way to ChatHandler.
        for name in ("content-type", "if-none-match", "x-mcs-csrf", "x-mcs-search"):
            if name in headers:
                self.headers[name] = headers[name]
        route = target.partition("?")[0]
        if (not route.startswith("api/") or route.startswith((
                "api/ops/", "api/mcs-attachment", "api/hc/file.", "api/hc/stamp", "api/hc/enroll",
                "api/hc/passkey", "api/hc/map.download"))):
            self._error(403, "demo_unavailable")
        elif method == "GET":
            self.do_GET()
        elif method == "POST" and route.startswith("api/hc/"):
            self.do_POST()
        else:
            self._error(405, "bad_request")

    def _session(self):
        return {**super()._session(), "stamps": False, "local_ai": False, "summary": False}

    def _send(self, status, data=b"", mime="text/plain; charset=utf-8", headers=()):
        binary = not (mime.startswith("application/json") or "charset=utf-8" in mime.lower())
        self.response = {"status": status, "headers": {**dict(headers), "Content-Type": mime},
                         "binary": binary, "body": b64encode(data).decode() if binary else data.decode()}


def request(method, target, headers, body):
    reply = BrowserRequest(server, method, target, json.loads(headers), body.encode("utf-8"))
    return json.dumps(reply.response, ensure_ascii=False)


def install_map():
    """Adopt only the build's verified road database in this tab's disposable ledger."""
    site = server.map_downloads.files
    manifest = json.loads(Path("/app/map.json").read_text())
    key = manifest["digest"][:32]
    site.directory(create=True)
    path = site.path(key)
    Path("/demo/map.sqlite").rename(path)
    path.chmod(0o400)
    site.verify({**manifest, "file_id": key})
    registry = server.homecare_registry
    db = homecare_store.connect(homecare, registry.modules, migrate=False)
    try:
        center = homecare_map_files.office(db, registry)
        if tuple(manifest["center"]) != center:
            raise ValueError("unexpected office")
        now = time.time()
        db.execute("INSERT INTO visit_map_updates(requested_by,started,finished,radius,office_hash,status,"
                   "edition,file_id,digest,bytes,lines,arcs) VALUES(?,?,?,?,?,'ready',?,?,?,?,?,?)",
                   (actor, now, now, manifest["radius"], homecare_map_files.fingerprint(center), manifest["edition"],
                    key, manifest["digest"], manifest["bytes"], manifest["lines"], manifest["arcs"]))
    finally:
        db.close()


snapshot = Path("/app/fictional.db")
homecare, actor, example = scenarios.populate(ROOT, snapshot)
routes = homecare_route.RouteSettings(ROOT / "route-settings.json", server=True)
server = BrowserBoard(snapshot, None, homecare=homecare, modules=["pharmacy"], route_settings=routes)

"""患者ファイルの上げる・返す経路とMCS添付原本の閲覧経路: 常駐モードの認証済み職員だけ。通常起動では画像の縮小表示だけを返す。

投稿の一覧に出す画像の縮小表示（api/mcs-attachment-preview）は通常起動でも返す。常駐モードでは一覧の読取りごとに
1件記録し、その読取りが返した画像に限って短時間だけ許可する。"""
from contextlib import closing
import hashlib
import os
import re
import secrets
import sqlite3
import stat
import threading
import time
from urllib.parse import parse_qs

import homecare_api
import homecare_auth
import homecare_files
import homecare_store
import local_chat_homecare
from mcs_util import ATTACH_DIR, strict_json

# Upload bodies may carry a photo; the JSON ceiling of every other write stays as it is.
MAX_UPLOAD = homecare_files.MAX_SIZE
MAX_FILE_HEADER = 2048
MAX_MCS_ATTACHMENT = 64 * 1024 * 1024
# An inline preview is the stored image scaled by the browser, so only images small enough to scale are offered.
MAX_PREVIEW_BYTES = 8 * 1024 * 1024
PREVIEW_NAME = re.compile(r"\.(?:jpe?g|png|gif|webp)\Z", re.IGNORECASE)
PREVIEW_ROUTES = frozenset({"timeline", "thread", "search", "chats", "attachments"})
PREVIEW_GRANT_SECONDS = 30 * 60
PREVIEW_GRANTS = 512
# Permission levels enforced on non-JSON patient-file routes (#457).
UPLOAD_LEVEL = "nonclinical_write"
FILE_LEVEL = "read_only"


def _actor_context(handler):
    """Derive the launch/session context from the server alone; the request body never supplies it (#457)."""
    server = handler.server
    resident = bool(server.tailnet_host and handler.user is not None)
    staff_id = handler.user["staff_id"] if resident else None
    return {"staff_id": staff_id, "resident": resident, "auth_method": "session" if resident else "none"}


def upload_file(db, registry, values, content, *, actor, actor_context=None, allowed=None):
    """Enforce the launch write level and patient scope before registering one patient file (#457)."""
    level = homecare_api.launch_level(db, registry, actor_context)
    with homecare_auth.bounded(level):
        homecare_auth.require_level(UPLOAD_LEVEL)
        return homecare_files.add(db, values, content, actor=actor, allowed=allowed)


def serve_file(db, registry, file_id, *, actor, actor_context=None, allowed=None, required_level=FILE_LEVEL):
    """Enforce the launch level and patient scope before reading a patient file; hide out-of-scope ids (#457)."""
    level = homecare_api.launch_level(db, registry, actor_context)
    with homecare_auth.bounded(level):
        homecare_auth.require_level(required_level)
        try:
            return homecare_files.serve(db, file_id, actor=actor, allowed=allowed)
        except ValueError as exc:
            if str(exc) == "project_not_allowed":
                raise ValueError("not_found") from None
            raise


def _legacy_values(query):
    """Older open screens put the fields in the query. New pages never do."""
    params = parse_qs(query, keep_blank_values=True, max_num_fields=5)
    values = {}
    for key in ("patient", "kind", "title", "taken_on"):
        found = params.get(key, [""])
        if len(found) != 1:
            raise ValueError("bad_request")
        values[{"patient": "patient_id"}.get(key, key)] = found[0]
    try:
        values["patient_id"] = int(values["patient_id"] or "0")
    except ValueError:
        values["patient_id"] = 0
    return values


def _file_body(stream, length, query):
    """Read one bounded UTF-8 JSON line and the unmodified file, never beyond Content-Length."""
    if query:
        values = _legacy_values(query)
    else:
        line = stream.readline(min(length, MAX_FILE_HEADER))
        if not line.endswith(b"\n"):
            raise ValueError("bad_request")
        values = strict_json(line.decode("utf-8"))
        if (not isinstance(values, dict) or set(values) != {"patient_id", "kind", "title", "taken_on"}
                or type(values["patient_id"]) is not int
                or not all(isinstance(values[key], str) for key in ("kind", "title", "taken_on"))):
            raise ValueError("bad_request")
        length -= len(line)
    if length > MAX_UPLOAD:
        raise ValueError("file_too_large")
    if length < 1:
        raise ValueError("bad_request")
    content = stream.read(length)
    if len(content) != length:
        raise ValueError("bad_request")
    return values, content


def upload(handler, query):
    """Register one file. Require the resident session and CSRF header before reading its body."""
    server = handler.server
    if not server.tailnet_host:
        handler._send(404)
        return
    # application/octet-stream is not a CORS-safelisted type either, so the header check of the JSON
    # writes holds here the same way: a cross-site page cannot send either without a preflight.
    if handler.user is None or not handler._csrf_ok("application/octet-stream"):
        handler._send(403)
        return
    length = local_chat_homecare.body_length(handler, MAX_UPLOAD + (0 if query else MAX_FILE_HEADER))
    if length is None:
        return
    if length == 0:
        handler._error(400, "bad_request")
        return
    try:
        values, content = _file_body(handler.rfile, length, query)
    except (ValueError, RecursionError) as exc:
        if str(exc) == "file_too_large":
            handler._send(413)
        else:
            handler._error(400, "bad_request")
        return
    db = None
    try:
        db = homecare_store.connect(server.homecare, server.homecare_registry.modules)
        try:
            written = upload_file(
                db, server.homecare_registry, values, content,
                actor=handler.user["staff_id"], actor_context=_actor_context(handler),
                allowed=server.allowed,
            )
        except homecare_store.Conflict as exc:
            handler._json(409, homecare_api.error_body(exc))
            return
        except ValueError as exc:
            handler._json(400, homecare_api.error_body(exc))
            return
    except (OSError, sqlite3.Error):
        handler._error(503, "storage_unavailable")
        return
    finally:
        if db is not None:
            db.close()
    handler._json(200, {"ok": True, "record": written})


def file(handler, query):
    """Serve one registered patient file with resident session, permission level and scope checks (#457)."""
    server = handler.server
    if not server.tailnet_host:
        handler._send(404)
        return
    if handler.user is None:
        handler._send(403)
        return
    try:
        params = parse_qs(query, keep_blank_values=True, max_num_fields=3)
        file_id = _positive_query_id(params, "id", required=True)
    except ValueError:
        handler._error(400, "bad_request")
        return
    db = None
    try:
        db = homecare_store.connect(server.homecare, server.homecare_registry.modules)
        try:
            row, content = serve_file(
                db, server.homecare_registry, file_id,
                actor=handler.user["staff_id"], actor_context=_actor_context(handler),
                allowed=server.allowed,
            )
        except ValueError as exc:
            handler._json(400, homecare_api.error_body(exc))
            return
    except (OSError, sqlite3.Error):
        handler._error(503, "storage_unavailable")
        return
    finally:
        if db is not None:
            db.close()
    handler._send(200, content, homecare_files.MIMES[row["format"]],
                  (("Content-Disposition", f"inline; filename=\"file.{row['format']}\""),))


def _positive_query_id(params, key, *, required=False):
    """Parse one plain positive 64-bit integer from a parsed query dict."""
    values = params.get(key)
    if not values:
        if required:
            raise ValueError("bad_request")
        return None
    if len(values) != 1 or not (values[0].isascii() and values[0].isdigit()) or len(values[0]) > 19:
        raise ValueError("bad_request")
    parsed = int(values[0])
    if not 0 < parsed < 2**63:
        raise ValueError("bad_request")
    return parsed


def _attachment_mime(data):
    """Identify safe inline-viewable attachment types from magic bytes only."""
    if data.startswith(b"%PDF-"):
        return "application/pdf"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


class _AttachmentBody:
    """A verified attachment streamed from its own descriptor; never one resident copy in memory."""

    def __init__(self, fd, length):
        self._fd = fd
        self.length = length
        self._remaining = length

    def read(self, size=262144):
        if self._fd is None or self._remaining <= 0:
            return b""
        chunk = os.read(self._fd, min(size, self._remaining))
        self._remaining -= len(chunk)
        return chunk

    def close(self):
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None


def _open_mcs_file(attachment_id, local_path, expected_bytes, expected_sha256, limit=MAX_MCS_ATTACHMENT):
    """Open one downloaded MCS attachment without following symlinks, verify size and sha256, then rewind it."""
    if type(attachment_id) is not int or attachment_id <= 0:
        raise ValueError("attachment_unavailable")
    if not isinstance(local_path, str) or not local_path or "\x00" in local_path:
        raise FileNotFoundError("attachment_missing")
    expected_path = os.path.normpath(os.path.join(ATTACH_DIR, str(attachment_id)))
    if os.path.normpath(local_path) != expected_path:
        raise ValueError("attachment_unavailable")
    if type(expected_bytes) is not int or expected_bytes < 1:
        raise ValueError("attachment_mismatch")
    if not isinstance(expected_sha256, str) or len(expected_sha256) != 64:
        raise ValueError("attachment_mismatch")
    try:
        bytes.fromhex(expected_sha256)
    except ValueError:
        raise ValueError("attachment_mismatch") from None
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    root_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    root_fd = os.open(ATTACH_DIR, root_flags)
    try:
        fd = os.open(str(attachment_id), flags, dir_fd=root_fd)
    finally:
        os.close(root_fd)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("attachment_unavailable")
        if info.st_size < 1:
            raise ValueError("attachment_unavailable")
        if info.st_size > limit:
            raise ValueError("file_too_large")
        if info.st_size != expected_bytes:
            raise ValueError("attachment_mismatch")
        digest = hashlib.sha256()
        remaining = info.st_size
        while remaining:
            chunk = os.read(fd, min(65536, remaining))
            if not chunk:
                raise ValueError("attachment_mismatch")
            digest.update(chunk)
            remaining -= len(chunk)
        if digest.hexdigest() != expected_sha256.lower():
            raise ValueError("attachment_mismatch")
        os.lseek(fd, 0, os.SEEK_SET)
        head = os.read(fd, 16)
        os.lseek(fd, 0, os.SEEK_SET)
    except BaseException:
        os.close(fd)
        raise
    return _AttachmentBody(fd, info.st_size), head


def _attachment_context(params):
    if set(params) <= {"id", "project"}:
        return None
    if set(params) != {"id", "project", "message", "patient", "scope", "projects", "chat"}:
        raise ValueError("bad_request")
    if any(len(values) != 1 for values in params.values()):
        raise ValueError("bad_request")
    scope, chat = params["scope"][0], params["chat"][0]
    if chat not in ("0", "1"):
        raise ValueError("bad_request")
    if scope not in ("all", "mine", "home"):
        match = re.fullmatch(r"(?:person|unit|facility):([1-9][0-9]{0,18})", scope)
        if not match or int(match[1]) >= 2**63:
            raise ValueError("bad_request")
    ids = {key: _positive_query_id(params, key, required=True) for key in ("project", "patient", "message")}
    members = params["projects"][0].split(",", 2)
    if len(members) > 2:
        raise ValueError("bad_request")
    projects = tuple(_positive_query_id({"project": [value]}, "project", required=True) for value in members)
    if len(set(projects)) != len(projects) or ids["project"] not in projects:
        raise ValueError("bad_request")
    return {**ids, "scope": scope}, projects, chat == "1"


def _require_attachment_context(handler, view, row, context):
    server = handler.server
    params, projects, chat = context
    if (server.homecare is None or row["message_id"] != params["message"]
            or row["project_id"] != params["project"]):
        raise ValueError("not_found")
    params = {**params, "actor": handler.user["staff_id"]}
    reader = local_chat_homecare.sheet_reader(server.snapshot, server.allowed, pinned=view)
    registry = getattr(server, "homecare_registry", None)
    with closing(homecare_store.connect_readonly(server.homecare)) as db:
        level = (homecare_api.launch_level(db, registry, _actor_context(handler))
                 if registry is not None else homecare_auth.LEVELS[-1])
        with homecare_auth.bounded(level):
            homecare_auth.require_level(FILE_LEVEL)
            homecare_api.require_sheet_attachment(db, params, allowed=server.allowed, sheet_reader=reader,
                                                  projects=projects, chat=chat)


def _attachment_row(handler, attachment_id, requested_project, context=None):
    """The stored row of an attachment that may be served now, or None once the refusal was answered."""
    server = handler.server
    try:
        with handler._view() as view:
            row = view.db.execute(
                "SELECT a.attachment_id, a.message_id, a.local_path, a.bytes, a.sha256, a.state, "
                "m.project_id, m.body_state, p.fetch_state, p.fetch_reason "
                "FROM attachments a JOIN messages m ON m.message_id = a.message_id "
                "JOIN patients p ON p.project_id = m.project_id "
                "WHERE a.attachment_id = ?",
                (attachment_id,),
            ).fetchone()
            if row is not None and context and (server.allowed is None or row["project_id"] in server.allowed):
                _require_attachment_context(handler, view, row, context)
    except ValueError:
        handler._error(404, "not_found")
        return None
    except (OSError, sqlite3.Error):
        handler._error(503, "snapshot_unavailable")
        return None
    if row is None:
        handler._error(404, "not_found")
        return None
    project_id = row["project_id"]
    if requested_project is not None and project_id != requested_project:
        handler._error(404, "not_found")
        return None
    if server.allowed is not None and project_id not in server.allowed:
        # Only a resident server keeps an access log.
        if server.tailnet_host:
            handler._audit("view", "mcs_attachment", project_id=project_id,
                           patients=[project_id], outcome="project_not_allowed")
        handler._error(404, "not_found")
        return None
    # Only a currently downloaded original is served. A row pruned when its retention
    # expired can keep local_path because the file deletion failed; serving it anyway
    # would outlive the retention the prune already recorded.
    if (row["body_state"] == "deleted" or row["state"] != "downloaded"
            or row["fetch_state"] == "forbidden"
            or row["fetch_reason"] in ("forbidden", "permission_denied", "access_revoked")):
        handler._error(404, "not_found")
        return None
    return row


def _attachment_file(handler, row, limit=MAX_MCS_ATTACHMENT):
    """(verified body, its first bytes) of a servable row, or None once the refusal was answered."""
    try:
        return _open_mcs_file(row["attachment_id"], row["local_path"], row["bytes"], row["sha256"], limit)
    except FileNotFoundError:
        handler._error(404, "not_found")
    except ValueError as exc:
        if str(exc) == "file_too_large":
            handler._error(413, "file_too_large")
        else:
            handler._error(404, "attachment_unavailable")
    except OSError:
        handler._error(404, "attachment_unavailable")
    return None


def mcs_attachment(handler, query):
    """Serve one downloaded MCS attachment (PDF or image) to a resident authenticated staff member.

    Enforces patient scope, rejects symlinks, verifies size and recorded sha256, records the access
    log before responding, and never discloses local_path or signed URLs.
    """
    server = handler.server
    if not server.tailnet_host:
        handler._send(404)
        return
    if handler.user is None:
        handler._send(403)
        return
    try:
        params = parse_qs(query, keep_blank_values=True, max_num_fields=7)
        context = _attachment_context(params)
        attachment_id = _positive_query_id(params, "id", required=True)
        requested_project = _positive_query_id(params, "project", required=False)
    except ValueError:
        handler._error(400, "bad_request")
        return
    row = _attachment_row(handler, attachment_id, requested_project, context)
    if row is None:
        return
    opened = _attachment_file(handler, row)
    if opened is None:
        return
    data, head = opened
    project_id = row["project_id"]
    try:
        mime = _attachment_mime(head)
        if mime is None:
            handler._error(415, "unsupported_media_type")
            return
        if not handler._audit("view", "mcs_attachment", project_id=project_id,
                              patients=[project_id], outcome="ok"):
            handler._error(503, "access_log_unavailable")
            return
        headers = [("Cache-Control", "no-store"), ("Content-Disposition", "inline")]
        if mime == "application/pdf":
            headers.append(("Content-Security-Policy", "default-src 'none'; sandbox"))
        handler._send(200, data, mime, tuple(headers))
    finally:
        data.close()


class PreviewGrants:
    """Which images one recorded list read may show inline, and to whom: each grant names the staff member and
    the attachments that read returned, and ends on its own after ``PREVIEW_GRANT_SECONDS``."""

    def __init__(self, clock=time.monotonic):
        self._lock, self._grants, self._clock = threading.Lock(), {}, clock

    def issue(self, actor, attachment_ids):
        token, now = secrets.token_urlsafe(24), self._clock()
        with self._lock:
            self._grants = {key: grant for key, grant in self._grants.items() if grant[2] > now}
            while len(self._grants) >= PREVIEW_GRANTS:
                del self._grants[next(iter(self._grants))]
            self._grants[token] = (actor, frozenset(attachment_ids), now + PREVIEW_GRANT_SECONDS)
        return token

    def allows(self, token, actor, attachment_id):
        with self._lock:
            grant = self._grants.get(token)
        return bool(grant and grant[0] == actor and attachment_id in grant[1] and grant[2] > self._clock())


def _preview_actor(handler):
    return handler.user["staff_id"], getattr(handler, "login", None)


def _page_files(route, query, result):
    """(attachment row, its room) for every attachment a page of posts, or one post's attachment list, carries."""
    if route == "attachments":
        try:
            project = _positive_query_id(parse_qs(query, max_num_fields=10), "project", required=True)
        except ValueError:
            return
        for file in result.get("items") or ():
            yield file, project
        return
    for key in ("items", "replies"):
        for post in result.get(key) or ():
            for file in post.get("attachment_files") or ():
                yield file, post.get("project_id")


def offer_previews(handler, route, query, result):
    """Mark the stored images of an answered page that its screen may show inline, scaled down.

    A normal launch offers them to its own loopback page. A resident server records the page once as
    ``mcs_attachment_list`` and grants exactly these images to this staff member for a short time; a page
    that cannot be recorded offers none. Opening an original stays with ``api/mcs-attachment``."""
    server = handler.server
    resident = bool(server.tailnet_host)
    if resident and (handler.user is None or getattr(server, "read_only", False)):
        return
    files = [(file, project) for file, project in _page_files(route, query, result)
             if file.get("state") == "downloaded" and type(file.get("bytes")) is int
             and 0 < file["bytes"] <= MAX_PREVIEW_BYTES and PREVIEW_NAME.search(file.get("name") or "")
             and type(file.get("attachment_id")) is int and type(project) is int]
    if not files:
        return
    grant = ""
    if resident:
        grants = getattr(server, "preview_grants", None)
        projects = sorted({project for _file, project in files})
        if grants is None or not handler._audit("view", "mcs_attachment_list", patients=projects, outcome="ok",
                                                project_id=projects[0] if len(projects) == 1 else None):
            return
        grant = "&grant=" + grants.issue(_preview_actor(handler), [file["attachment_id"] for file, _project in files])
    for file, project in files:
        file["preview"] = f"api/mcs-attachment-preview?id={file['attachment_id']}&project={project}{grant}"


def mcs_attachment_preview(handler, query):
    """Serve one stored image for its inline preview: the image itself, which the page scales down.

    A normal launch answers its own loopback page. A resident server answers only the staff member and the
    images of a list read it recorded (:func:`offer_previews`), so each image is not recorded again. Scope,
    state, size and sha256 are verified as for the original; anything but an image is refused."""
    server = handler.server
    try:
        params = parse_qs(query, keep_blank_values=True, max_num_fields=3)
        if not set(params) <= {"id", "project", "grant"}:
            raise ValueError("bad_request")
        attachment_id = _positive_query_id(params, "id", required=True)
        requested_project = _positive_query_id(params, "project", required=True)
    except ValueError:
        handler._error(400, "bad_request")
        return
    if server.tailnet_host:
        if handler.user is None:
            handler._send(403)
            return
        grants, token = getattr(server, "preview_grants", None), params.get("grant", [""])
        if (getattr(server, "read_only", False) or grants is None or len(token) != 1
                or not grants.allows(token[0], _preview_actor(handler), attachment_id)):
            handler._error(404, "not_found")
            return
    row = _attachment_row(handler, attachment_id, requested_project)
    if row is None:
        return
    opened = _attachment_file(handler, row, MAX_PREVIEW_BYTES)
    if opened is None:
        return
    data, head = opened
    try:
        mime = _attachment_mime(head)
        if mime is None or not mime.startswith("image/"):
            handler._error(415, "unsupported_media_type")
            return
        handler._send(200, data, mime, (("Cache-Control", "no-store"), ("Content-Disposition", "inline")))
    finally:
        data.close()

"""患者ファイルの上げる・返す経路とMCS添付原本の閲覧経路: 常駐モードの認証済み職員だけ。通常起動では経路そのものがない。"""
import hashlib
import os
from pathlib import Path
import sqlite3
import stat
from urllib.parse import parse_qs

import homecare_api
import homecare_files
import homecare_store
from mcs_util import strict_json

# Upload bodies may carry a photo; the JSON ceiling of every other write stays as it is.
MAX_UPLOAD = homecare_files.MAX_SIZE
MAX_FILE_HEADER = 2048
MAX_MCS_ATTACHMENT = 64 * 1024 * 1024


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
    length = handler.headers.get("Content-Length", "")
    if not length.isascii() or not length.isdigit() or len(length) > 10:
        handler._send(411)
        return
    if int(length) == 0:
        handler._error(400, "bad_request")
        return
    if int(length) > MAX_UPLOAD + (0 if query else MAX_FILE_HEADER):
        handler._send(413)
        return
    try:
        values, content = _file_body(handler.rfile, int(length), query)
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
            written = homecare_files.add(db, values, content, actor=handler.user["staff_id"])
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


def _read_mcs_file(local_path, expected_bytes, expected_sha256):
    """Read one downloaded MCS attachment without following symlinks, enforcing size and sha256."""
    if not isinstance(local_path, str) or not local_path or "\x00" in local_path:
        raise FileNotFoundError("attachment_missing")
    path = Path(local_path)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("attachment_unavailable")
    st = os.lstat(local_path)
    if stat.S_ISLNK(st.st_mode):
        raise ValueError("symlink_rejected")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(local_path, flags)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("attachment_unavailable")
        if info.st_size < 1:
            raise ValueError("attachment_unavailable")
        if info.st_size > MAX_MCS_ATTACHMENT:
            raise ValueError("file_too_large")
        if type(expected_bytes) is int and info.st_size != expected_bytes:
            raise ValueError("attachment_mismatch")
        chunks = []
        total = 0
        limit = info.st_size + 1
        while total < limit:
            chunk = os.read(fd, min(65536, limit - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        data = b"".join(chunks)
    finally:
        os.close(fd)
    if len(data) != info.st_size or len(data) > MAX_MCS_ATTACHMENT:
        raise ValueError("attachment_mismatch")
    if isinstance(expected_sha256, str) and expected_sha256:
        if hashlib.sha256(data).hexdigest() != expected_sha256.lower():
            raise ValueError("attachment_mismatch")
    return data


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
        params = parse_qs(query, keep_blank_values=True, max_num_fields=5)
        if set(params) - {"id", "project"}:
            raise ValueError("bad_request")
        attachment_id = _positive_query_id(params, "id", required=True)
        requested_project = _positive_query_id(params, "project", required=False)
    except ValueError:
        handler._error(400, "bad_request")
        return
    try:
        with handler._view() as view:
            row = view.db.execute(
                "SELECT a.attachment_id, a.message_id, a.local_path, a.bytes, a.sha256, a.state, "
                "m.project_id, m.body_state "
                "FROM attachments a JOIN messages m ON m.message_id = a.message_id "
                "WHERE a.attachment_id = ?",
                (attachment_id,),
            ).fetchone()
    except (OSError, sqlite3.Error):
        handler._error(503, "snapshot_unavailable")
        return
    # Only a currently downloaded original is served. A row pruned when its retention
    # expired can keep local_path because the file deletion failed; serving it anyway
    # would outlive the retention the prune already recorded.
    if row is None or row["body_state"] == "deleted" or row["state"] != "downloaded":
        handler._error(404, "not_found")
        return
    project_id = row["project_id"]
    if requested_project is not None and project_id != requested_project:
        handler._error(404, "not_found")
        return
    if server.allowed is not None and project_id not in server.allowed:
        handler._audit("view", "mcs_attachment", project_id=project_id,
                       patients=[project_id], outcome="project_not_allowed")
        handler._error(403, "project_not_allowed")
        return
    try:
        data = _read_mcs_file(row["local_path"], row["bytes"], row["sha256"])
    except FileNotFoundError:
        handler._error(404, "not_found")
        return
    except ValueError as exc:
        code = str(exc)
        if code == "file_too_large":
            handler._error(413, "file_too_large")
        else:
            handler._error(404, "attachment_unavailable")
        return
    except OSError:
        handler._error(404, "attachment_unavailable")
        return
    mime = _attachment_mime(data)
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

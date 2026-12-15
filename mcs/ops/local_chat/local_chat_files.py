"""患者ファイルの上げる・返す経路: 常駐モードの認証済み職員だけ。通常起動では経路そのものがない。"""
import hmac
import sqlite3
from urllib.parse import parse_qs

import homecare_api
import homecare_files
import homecare_store
from mcs_util import strict_json

# Upload bodies may carry a photo; the JSON ceiling of every other write stays as it is.
MAX_UPLOAD = homecare_files.MAX_SIZE
MAX_FILE_HEADER = 2048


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
    csrf_ok = handler.headers.get("Content-Type") == "application/octet-stream" and hmac.compare_digest(
        handler.headers.get("X-MCS-CSRF", "").encode(), server.csrf.encode())
    if handler.user is None or not csrf_ok:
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
    db = homecare_store.connect(server.homecare, server.homecare_registry.modules)
    try:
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
        db.close()
    handler._json(200, {"ok": True, "record": written})

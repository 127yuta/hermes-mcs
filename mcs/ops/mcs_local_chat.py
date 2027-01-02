#!/usr/bin/env python3
"""まちそいで指定した患者の投稿を閲覧し、台帳を指定した場合は訪問記録を読み書きする。"""
import base64
from contextlib import contextmanager, suppress
import gzip
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import sqlite3
import stat
import struct
from socketserver import TCPServer
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import _mcs_path  # noqa: F401
from cli_args import JapaneseArgumentParser
from mcs_config import TAILNET_HOST, board_writable, remote_access, remote_authority
from mcs_util import ProviderSettingsUnreadable, strict_json
from mcs_view import View
import cloud_profile_contract  # noqa: F401  held from the start: an update on disk must not reach a running service
import access_log
import safe_io
import local_chat_access
import local_chat_search
import local_chat_homecare as hc
import local_chat_assets
import local_chat_passkeys as passkeys
from local_chat_assets import ASSETS, etag_matches
import local_chat_notifications
import local_chat_drafts
import local_chat_files
import local_chat_module_http as module_http
import local_chat_requests
import local_chat_closing
import local_chat_developer
import local_chat_install_settings
import local_chat_rounds
import local_chat_stamp_operators as stamp_operators
import local_chat_stamps
import local_chat_news
import local_chat_system
import local_chat_llm
import local_chat_llm_keys
import local_chat_audio_ops
import local_chat_audio_runs
import local_chat_audio_switch
import local_chat_model_runs
import local_chat_models
import local_chat_view
import local_chat_vocabulary
import periodic_summary_view
import homecare_api
import homecare_catalog
import homecare_map_downloads
import homecare_inference_runs
import homecare_transcription
import homecare_route
import homecare_store

MAX_BODY = 64 * 1024
# Sixty drug lines with Japanese names, instructions and comments can exceed the usual JSON limit.
MAX_PRESCRIPTION_BODY = hc.LARGE_JSON_LIMIT
# Only the root-owned Serve proxy may supply this header. Direct TLS always refuses it.
IDENTITY = "Tailscale-User-Login"
SERVE_PROBE_PATH = "mcs-setup-probe"
RESIDENT_SOCKET_NAME = "local-chat.sock"
UNREGISTERED = "職員認証が必要です。固定URLからまちそいを開き、登録コードを入力してください。".encode()
DEVICE_REFUSED = "この端末からは開けません。事業所のTailscaleに接続し、管理者に端末の承認を確認してください。".encode()
# Credential exchange and session status only. Passkeys require a separately verified direct TLS peer.
UNAUTHENTICATED_ROUTES = frozenset({"enroll", "api/hc/enroll", "api/session"})
# One access-log line per login and reason in this window: every tailnet identity can cause refusals, and an
# unbounded log would fill the disk that every staff read must append to before it is answered.
DENIED_RECORD_WINDOW_S = 60
DENIED_RECORD_KEYS = 256
ENROLL_PAGE = (ASSETS / "enroll.html").read_bytes()
# The signed-in page and clinical assets remain private. This changes only a static mode
# marker outside the inline script/style, so the exact same CSP hashes cover every login screen.
DEVICE_PAGES = {mode: ENROLL_PAGE.replace(b'<html lang="ja">', f'<html lang="ja" data-device="{mode}">'.encode(), 1)
                for mode in ("new", "personal", "shared")}


def _enrollment_hash(tag):
    """Permit only the exact inline script and style of the pre-login page."""
    content = ENROLL_PAGE.split(f"<{tag}>".encode(), 1)[1].split(f"</{tag}>".encode(), 1)[0]
    return " 'sha256-" + base64.b64encode(hashlib.sha256(content).digest()).decode() + "'"


ENROLL_SCRIPT_HASH = _enrollment_hash("script")
ENROLL_STYLE_HASH = _enrollment_hash("style")


# The views of one patient's room; local_chat_view serves the last six through read().
# Only these fixed, non-clinical MCS read refusals reach the browser; every other one is bad_request.
MCS_ERRORS = frozenset({"cursor_scope_or_generation_changed", "project_not_allowed", "bad_search_filter",
                        "search_cursor_invalid", "search_query_empty", "bad_scope", "actor_required", "item_not_found"})
REQUEST_OPS = {"api/ops/model.switch": local_chat_models.change,
               "api/ops/model.runs": local_chat_model_runs.change,
               "api/ops/audio.runs": local_chat_audio_runs.change,
               "api/ops/audio.switch": local_chat_audio_switch.change,
               "api/ops/request.preview": local_chat_requests.preview,
               "api/ops/request.confirm": local_chat_requests.confirm,
               "api/ops/round.preview": local_chat_rounds.preview,
               "api/ops/round.confirm": local_chat_rounds.confirm,
               "api/ops/closing.preview": local_chat_closing.preview,
               "api/ops/closing.confirm": local_chat_closing.confirm,
               "api/ops/external.preview": local_chat_requests.external_preview,
               "api/ops/external.confirm": local_chat_requests.confirm,
               "api/ops/notification-retire.preview": local_chat_notifications.preview,
               "api/ops/notification-retire.confirm": local_chat_notifications.confirm,
               "api/ops/context-recheck.preview": local_chat_requests.context_recheck_preview,
               "api/ops/context-recheck.confirm": local_chat_requests.context_recheck_confirm,
               "api/ops/notify-level.preview": local_chat_requests.notify_level_preview,
               "api/ops/notify-level.confirm": local_chat_requests.confirm,
               "api/ops/notify-level-batch.preview": local_chat_requests.notify_level_batch_preview,
               "api/ops/notify-level-batch.confirm": local_chat_requests.confirm}
_NO_BODY = object()
# How long one patient-list read may run. The list reads only counts built ahead (under a second on a warm
# generation), so a read still running after this is stuck behind a cold disk or a broken room; answering
# read_timeout frees the socket instead of letting reloads pile more reads behind it.
LIST_DEADLINE_S = 30
ROOM_ROUTES = frozenset({"counts", "registered", "sources", "brief", "panel", "context",
                         "timeline", "search", "thread", "senders", "attachments", "evidence"})


# The read-only workspace exposes the snapshot, plus the two staff session operations.
# New features must opt in explicitly. Never infer write permission from a staff role.
SNAPSHOT_ROUTES = ROOM_ROUTES | {"patients", "item", "summaries", "followups", "board",
                                 "sections", "drugs", "drug-search", "search-all", "digest", "generation",
                                 "chats"}


def reader_route(route, *, write, modules=None):
    """The resident viewer keeps all ledger, command, file and operator endpoints closed."""
    if write:
        return route in {"api/hc/enroll", "api/hc/session.signout"}
    return local_chat_assets.serves(route, modules=modules) or route in {"api/session", "enroll"} or (
        route.startswith("api/") and route[4:] in SNAPSHOT_ROUTES)


def resident_socket_path(root):
    """The private Unix socket Tailscale proxies to in resident mode."""
    return Path(root) / "data" / RESIDENT_SOCKET_NAME


def _peer_uid(connection):
    """The effective uid of a Unix-domain peer on macOS, or None when unproven."""
    try:
        raw = connection.getsockopt(0, socket.LOCAL_PEERCRED, struct.calcsize("@II"))
        version, uid = struct.unpack("@II", raw)
    except (OSError, struct.error, TypeError, AttributeError):
        # AttributeError: a platform without LOCAL_PEERCRED is unproven, hence refused.
        return None
    # macOS xucred starts with cr_version==0, then cr_uid.  Any other layout is unproven.
    return uid if version == 0 else None


def _prepare_unix_socket(path):
    """Make ``path`` available for a private listener without replacing foreign files."""
    path = Path(path)
    parent = path.parent
    try:
        parent_stat = parent.stat()
    except OSError:
        raise ValueError("resident_socket_parent_unavailable") from None
    if (not stat.S_ISDIR(parent_stat.st_mode) or parent_stat.st_uid != os.getuid()
            or parent_stat.st_mode & 0o022):
        raise ValueError("resident_socket_parent_unsafe")
    try:
        before = path.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISSOCK(before.st_mode) or before.st_uid != os.getuid() or before.st_nlink != 1:
        raise ValueError("resident_socket_path_in_use")
    path.unlink()


CSRF_KEY_BYTES = 32


def _read_private_key(path):
    """The key bytes of a regular, private file of this user, else None. Never echo them."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_nlink != 1 or info.st_size != CSRF_KEY_BYTES):
            return None
        data = os.read(fd, CSRF_KEY_BYTES + 1)
        return data if len(data) == CSRF_KEY_BYTES else None
    except OSError:
        return None
    finally:
        os.close(fd)


def _drop_leftover_link(path):
    """Remove the temporary name a crash between link and unlink left on the key file, and nothing else.

    Only this module's own pattern in the same folder, a regular file of this user that is the very same
    inode as the key, and only when that is the key's single extra link. Never follows a link."""
    try:
        key = os.lstat(path)
    except OSError:
        return
    if not stat.S_ISREG(key.st_mode) or key.st_uid != os.getuid() or key.st_nlink != 2:
        return
    prefix, suffix = path.name + ".", ".tmp"
    try:
        names = os.listdir(path.parent)
    except OSError:
        return
    for name in names:
        token = name[len(prefix):-len(suffix)]
        if (not name.startswith(prefix) or not name.endswith(suffix) or len(token) != 16
                or token.strip("0123456789abcdef")):
            continue
        leftover = path.parent / name
        try:
            info = os.lstat(leftover)
            if (stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                    and (info.st_dev, info.st_ino) == (key.st_dev, key.st_ino)):
                os.unlink(leftover)
        except OSError:
            continue


def _load_resident_csrf_key(socket_path, scope):
    """Return ``(csrf_key, fell_back)`` for the resident workspace.

    ``fell_back`` is True when the shared key file could not be read or created and an ephemeral
    per-launch key had to be used instead."""
    path = Path(socket_path).with_name(Path(socket_path).name + ".csrf")
    secret = _read_private_key(path)
    if secret is None:
        _drop_leftover_link(path)
        secret = _read_private_key(path)
    if secret is None:
        tmp = path.with_name(f"{path.name}.{secrets.token_hex(8)}.tmp")
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            try:
                os.fchmod(fd, 0o600)
                # A short write must never reach the fixed name: readers reject a truncated
                # key forever and the publisher never replaces an existing one.
                if os.write(fd, secrets.token_bytes(CSRF_KEY_BYTES)) != CSRF_KEY_BYTES:
                    raise OSError("incomplete_csrf_key_write")
                os.fsync(fd)
            finally:
                os.close(fd)
            # A hard link publishes the complete file and never replaces an existing one.
            os.link(tmp, path)
        except OSError:
            pass
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        _drop_leftover_link(path)
        secret = _read_private_key(path)
    if secret is None:
        return secrets.token_urlsafe(32), True
    return hmac.digest(secret, ("hermes-mcs/local-chat/csrf/v1\0" + scope).encode(), "sha256").hex(), False


def resident_csrf_key(socket_path, scope):
    """The CSRF key of the resident workspace, the same for every launch.

    A restart (an update, a crash or a reboot) used to refuse the first save of every open page.
    The browser only ever sees an HMAC of this key bound to its HttpOnly session cookie and role.
    An open page compares the session's build to notice an update. The file sits next to the private
    socket, in the directory _prepare_unix_socket already checked. Without a usable file each launch
    has its own key. A leftover temporary link (a crash, or another launch between its link and unlink)
    is removed first, so the shared key is used again instead of a key per launch."""
    return _load_resident_csrf_key(socket_path, scope)[0]


# One workspace reopen per session and minute. The tab itself holds no state: the enrollment
# page is forbidden browser storage, and the SameSite=Strict cookie loop this breaks would
# otherwise spin as fast as the redirect round-trips. Server memory only; a restart simply
# allows one reopen, which the next bounce throttles again.
RESUME_GAP_SECONDS = 60.0
SCOPED_VIEWS = frozenset({"patients", "followups", "summaries", "board", "facility-board", "people", "search-all", "digest",
                          "chats"})
_GEN_CACHE_LOCK = threading.Lock()
_GEN_CACHE: dict[tuple, dict] = {}


def _generation_meta(snapshot):
    sig = None
    try:
        resolved = Path(snapshot).resolve()
        st = resolved.stat()
        sig = (str(resolved), st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size)
    except OSError:
        sig = None
    if sig is not None:
        with _GEN_CACHE_LOCK:
            cached = _GEN_CACHE.get(sig)
            if cached is not None:
                return dict(cached)
    view = View(snapshot)
    try:
        meta = dict(view.meta)
    finally:
        view.close()
    if sig is not None:
        with _GEN_CACHE_LOCK:
            if len(_GEN_CACHE) >= 32:
                _GEN_CACHE.clear()
            _GEN_CACHE[sig] = dict(meta)
    return meta


def _generation_tag(result):
    """The probe's validator: the generation, and the status line when the answer carries one, so a
    collection failure that publishes no new generation still reaches a screen left open."""
    pipeline = result.get("pipeline")
    if pipeline is None:
        return result["generation_id"]
    digest = hashlib.sha256(json.dumps(pipeline, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return result["generation_id"] + "." + digest[:16]


_NO_LAUNCH_SCOPE = object()


class _Flight:
    """One running read and its outcome, shared by the identical reads that arrive while it runs."""

    def __init__(self):
        self.done, self.result, self.error = threading.Event(), None, None


_FLIGHTS_LOCK = threading.Lock()
_FLIGHTS: dict[tuple, _Flight] = {}


def single_flight(key, compute, deadline):
    """Run ``compute`` once for every identical read arriving while it runs; each waits until its own
    ``deadline`` (monotonic) at most. The outcome is shared only while running: a finished or failed read
    is never reused, so the next identical read computes again."""
    with _FLIGHTS_LOCK:
        flight = _FLIGHTS.get(key)
        leader = flight is None
        if leader:
            flight = _FLIGHTS[key] = _Flight()
    if leader:
        try:
            flight.result = compute()
        except BaseException as error:
            flight.error = error
            raise
        finally:
            with _FLIGHTS_LOCK:
                _FLIGHTS.pop(key, None)
            flight.done.set()
        return flight.result
    if not flight.done.wait(max(0.0, deadline - time.monotonic())):
        raise local_chat_view.ReadDeadline()
    if flight.error is not None:
        raise flight.error
    return flight.result


# Parameters only these views know. Any other view refuses them, even empty. ``item`` and ``kinds`` are refused
# later, because a bad_scope answer comes before theirs.
_ONLY_FOR = {
    "replies_cursor": ("chats",), "partial_id": ("patients", "people"), "messages": ("evidence",),
    "badge": ("followups",), "side": ("context",), "days": ("digest",), "limit": ("search-all",),
    "facility": ("facility-board",), "focus": ("patients",), "section": ("panel",), "since": ("brief", "panel"),
    "state_item": ("panel",),
    "id": ("item",), "registered_at": ("registered",), "view": ("people",)}
# Which of the shared parameters (project, message, q, cursor) a view takes. The room views absent here are
# checked by local_chat_view.read. Any other absent view is unknown.
_TAKES = {
    "patients": ("project", "message", "q", "cursor"),
    "sections": ("q",), "drugs": ("q",), "drug-search": ("q",), "search-all": ("q",),
    "generation": (), "digest": (), "item": (),
    "summaries": ("cursor",), "followups": ("cursor",), "board": ("cursor",), "facility-board": ("cursor",),
    "people": ("q", "cursor"), "chats": ("project", "cursor"),
    "counts": ("project",), "registered": ("project",), "brief": ("project",),
    "sources": ("project", "q", "cursor"), "panel": ("project", "message")}


def _refuse_untaken(route, **given):
    takes = _TAKES.get(route)
    if takes is not None and any(value is not None and name not in takes for name, value in given.items()):
        raise ValueError("bad_arguments")


def _whole(raw, low, high):
    """A plain ASCII decimal parameter inside ``low`` to ``high``."""
    if not raw.isascii() or not raw.isdigit() or not low <= int(raw) <= high:
        raise ValueError("bad_arguments")
    return int(raw)


def _row_id(raw):
    """A parameter naming one stored row. Its length is bounded before it becomes a number."""
    if len(raw) > 19:
        raise ValueError("bad_arguments")
    return _whole(raw, 1, 2**63 - 1)


def response(snapshot, allowed, route, query, *, homecare_path=None, patient_ids=None, launch_scope=_NO_LAUNCH_SCOPE,
             homecare_registry=None):
    params = parse_qs(query, keep_blank_values=True, max_num_fields=10)
    if any(name in params and route not in routes for name, routes in _ONLY_FOR.items()):
        raise ValueError("bad_arguments")
    directory_view = hc.one_param(params, "view")
    if directory_view is not None and (directory_view != "chat_links" or params.keys() - {"scope", "actor"}):
        raise ValueError("bad_arguments")
    cursor = hc.one_param(params, "cursor") or None
    registered_at = hc.one_param(params, "registered_at")
    if registered_at is not None:
        parts = registered_at.split(".")
        if len(parts) != 2 or any(len(part) > 9 for part in parts):
            raise ValueError("bad_arguments")
        registered_at = tuple(_whole(part, 0, 999_999_999) for part in parts)
    # Only the chats feed continues its replies separately; an empty value is never "the first page".
    replies_cursor = hc.one_param(params, "replies_cursor")
    if replies_cursor is not None and (not replies_cursor or cursor):
        raise ValueError("bad_arguments")
    text = hc.one_param(params, "q", "")
    if len(text) > local_chat_view.QUERY_LIMIT:
        raise ValueError("bad_query")
    partial_id = hc.one_param(params, "partial_id")
    if partial_id is not None and (partial_id != "1" or not text.strip()):
        raise ValueError("bad_arguments")
    project = hc.one_param(params, "project")
    message = hc.one_param(params, "message")
    messages = hc.one_param(params, "messages")
    if messages is not None and (message is not None or text or cursor):
        raise ValueError("bad_arguments")
    item = hc.one_param(params, "item")
    section = hc.one_param(params, "section")
    state_item = hc.one_param(params, "state_item")
    page = int(hc.one_param(params, "page", "0"))
    role = hc.one_param(params, "role", "")
    since = hc.one_param(params, "since")
    default_sort = "name" if route == "people" else "activity"
    sort = hc.one_param(params, "sort", default_sort)
    kinds = hc.one_param(params, "kinds")
    badge = hc.one_param(params, "badge")
    if badge is not None and (badge not in ("counts", "page") or cursor or badge == "counts" and kinds is not None):
        raise ValueError("bad_arguments")
    filter_value = hc.one_param(params, "filter", "")
    station = hc.one_param(params, "station", "")
    item_id = hc.one_param(params, "id")
    scope = hc.one_param(params, "scope", "all")
    actor = hc.one_param(params, "actor", "")
    side = hc.one_param(params, "side")
    if side is not None and side != "1":
        raise ValueError("bad_arguments")
    days_raw = hc.one_param(params, "days")
    days = 1 if days_raw is None else _whole(days_raw, 1, 7)
    limit_raw = hc.one_param(params, "limit")
    search_limit = 50 if limit_raw is None else _whole(limit_raw, 1, local_chat_view.SEARCH_ALL_LIMIT)
    facility = hc.one_param(params, "facility")
    facility = None if facility is None else _row_id(facility)
    focus = hc.one_param(params, "focus")
    if focus is not None:
        if project is not None or message is not None or text or cursor or filter_value or station:
            raise ValueError("bad_arguments")
        focus = _row_id(focus)
    if (params or route != "panel" and (page or role)
            or since is not None and not (since.isascii() and since.isdigit())):
        raise ValueError("bad_arguments")
    if scope != "all" and route not in SCOPED_VIEWS or actor and scope == "all":
        raise ValueError("bad_arguments")
    if scope != "all" and route in ("board", "facility-board", "people") and patient_ids is None:
        raise ValueError("bad_scope")
    if badge and scope != "all" and (launch_scope is _NO_LAUNCH_SCOPE or patient_ids is None or allowed is None):
        raise ValueError("bad_scope")
    since = None if since is None else int(since)
    filters = [part for part in filter_value.split(",") if part]
    if item is not None and route != "item":
        raise ValueError("bad_arguments")
    if route not in ("patients", "people") and (sort != default_sort or filter_value or station) \
            or kinds is not None and route != "followups":
        raise ValueError("bad_arguments")
    if route not in ROOM_ROUTES:
        _refuse_untaken(route, project=project, message=message, q=text or None, cursor=cursor)
    if route in ("sections", "drugs"):
        return local_chat_view.sections() if route == "sections" else local_chat_view.drugs(text)
    # The status band covers this launch, even when a display filter
    # narrows the current list. The periodic probe must see the same scope.
    pipeline_scope = allowed if launch_scope is _NO_LAUNCH_SCOPE else launch_scope
    if route == "generation":
        meta = _generation_meta(snapshot)
        # Times, counts and state labels only: the probe stays free of patient data.
        pipeline = local_chat_view.probe_pipeline_status(
            meta["generation_id"], lambda: View(snapshot), snapshot, allowed=pipeline_scope)
        return meta if pipeline is None else {**meta, "pipeline": pipeline}
    if route == "chats":
        if project is not None and not (project.isascii() and project.isdigit()):
            raise ValueError("bad_arguments")
        # A number from here on: the channel holds below compare it with the scope's room IDs.
        project = None if project is None else int(project)
    elif route in ROOM_ROUTES:
        # Plain ASCII digits only, so the room that is read is always the room read_subject records.
        if not (project and project.isascii() and project.isdigit()):
            raise ValueError("bad_arguments")
        project = int(project)
        local_chat_view.require_project(project, allowed)
        message = message or None               # a room view reads an empty message as none given
    elif route not in _TAKES:
        raise ValueError("unknown_view")
    view = View(snapshot)
    try:
        if route in ROOM_ROUTES or route == "chats":
            view.separate_projects = hc.channel_exclusions(homecare_path, view=view, allowed=allowed, project=project)
        if route in ROOM_ROUTES:
            # After the room check: a room outside the scope is refused, and recorded, as such.
            _refuse_untaken(route, project=project, message=message, q=text or None, cursor=cursor)
        if messages is not None:
            return local_chat_view.review_posts(view, allowed, project, messages)
        if route == "patients":
            # Reloads of the same list (same generation, arguments and resolved scope) share one read.
            deadline = time.monotonic() + LIST_DEADLINE_S
            key = ("patients", str(snapshot), view.meta["generation_id"], query,
                   None if allowed is None else frozenset(allowed),
                   None if pipeline_scope is None else frozenset(pipeline_scope),
                   None if homecare_path is None else str(homecare_path))

            def read_patients():
                with hc.directory_snapshot(homecare_path) as db:
                    return local_chat_view.patients(view, allowed, query=text, cursor=cursor, sort=sort,
                                                    filters=filters, station=station, focus=focus, homecare_db=db,
                                                    partial_id=partial_id == "1", deadline=deadline,
                                                    pipeline_scope=pipeline_scope)

            return single_flight(key, read_patients, deadline)
        if route in ("people", "board", "facility-board"):
            with hc.directory_snapshot(homecare_path) as db:
                # "allowed" also carries the current display filter. Only the
                # launch restriction limits access to the ledger itself.
                inside = None
                if (db is not None and route != "board" and directory_view is None
                        and launch_scope is not _NO_LAUNCH_SCOPE):
                    import homecare_links
                    inside = homecare_links.in_scope_patient_ids(db, launch_scope)
                if route == "facility-board":
                    if db is None:
                        raise ValueError("bad_request")
                    import facility_board
                    if facility is None:
                        return facility_board.facility_summaries(view, db, allowed, patient_ids=patient_ids,
                                                                 launch_patients=inside)
                    return facility_board.facility_board(view, db, facility, allowed, patient_ids=patient_ids,
                                                         launch_patients=inside)
                if route == "board":
                    import patient_board
                    return patient_board.board(view, allowed, homecare_db=db, patient_ids=patient_ids)
                if db is None:
                    raise ValueError("bad_request")
                import patient_directory
                return patient_directory.people(view, allowed, db, query=text, patient_ids=patient_ids,
                                                schedule_patients=inside, chat_links=directory_view == "chat_links",
                                                partial_id=partial_id == "1", sort=sort, filters=filters,
                                                station=station, registry=homecare_registry)
        if route == "followups":
            import followup_items
            if badge == "counts":
                result = {"snapshot": view.meta, **followup_items.count_summary(view, allowed)}
            else:
                result = local_chat_view.followups(view, allowed, cursor=cursor,
                                                   kinds=None if kinds is None else kinds.split(","))
            if badge and scope != "all" and result["computed"]:
                try:
                    result["outside"] = followup_items.outside_urgent(view, authorized=launch_scope, selected=allowed)
                except sqlite3.Error:
                    result["outside"] = None  # An unavailable advisory count must not hide the selected items.
            return result
        if route == "summaries":
            return periodic_summary_view.summaries(view, allowed, cursor=cursor)
        if route == "digest":
            return local_chat_view.digest(view, allowed, days=days)
        if route == "chats":
            return local_chat_view.chats(view, allowed, project=project, cursor=cursor,
                                         replies_cursor=replies_cursor, pipeline_scope=pipeline_scope)
        if route == "search-all":
            return local_chat_view.search_all(view, allowed, text, limit=search_limit)
        if route == "drug-search":
            return local_chat_view.drug_search(view, text)
        if route == "item" and item_id is not None:
            import followup_items
            return followup_items.detail(view, allowed, item_id)
        if route == "item":
            if not (item and item.isascii() and len(item) == 32
                    and all(char in "0123456789abcdef" for char in item)):
                raise ValueError("bad_arguments")
            row = view.db.execute(
                "SELECT project_id,message_id FROM followup_items WHERE item_id=?", (item,)).fetchone()
            if row is None or row["message_id"] is None:
                raise ValueError("bad_request")
            local_chat_view.require_project(row["project_id"], allowed)
            return {"snapshot": view.meta, "project_id": row["project_id"],
                    "message_id": row["message_id"], "item_id": item}
        if route == "registered":
            return local_chat_view.registered(view, allowed, project, position=registered_at)
        if route == "counts":
            return local_chat_view.counts(view, allowed, project)
        if route == "sources":
            return local_chat_view.source_search(view, allowed, project, text, cursor=cursor)
        if route == "brief":
            return local_chat_view.brief(view, allowed, project, since=since)
        if route == "panel":
            return local_chat_view.panel(view, allowed, project, section, page=page, role=role,
                                         message_id=int(message) if message else None, since=since, state_item=state_item)
        return local_chat_view.read(view, allowed, route, project, query=text,
                                    cursor=cursor, message_id=int(message) if message else None, side=side == "1")
    finally:
        view.close()


def read_subject(route, query, result=None):
    """``(project_id, patient ids, searched)`` of an MCS read, for its access record: the room the request
    names (or the patient list jumped to) and every room the answer showed, and whether it carried a search term."""
    params = parse_qs(query, max_num_fields=10)
    searched = bool(params.get("q") or route == "search-all" and params.get("group"))
    if route == "summaries":
        return None, periodic_summary_view.listed_projects(result), searched
    if route == "digest":
        return None, list((result or {}).get("project_ids") or ()), False
    if route in ("search-all", "chats"):
        # A chats page also shows replies whose room has no root on it (or a replies-only page).
        rows = [*(result or {}).get("items", ()), *(result or {}).get("replies", ())]
        projects = [row["project_id"] for row in rows if row.get("project_id") is not None]
        return None, list(dict.fromkeys(projects)), searched
    if route in ("patients", "followups", "board", "facility-board", "people"):
        result = result or {}
        rows = [*result.get("items", ()), *result.get("not_counted", ())]
        if route == "patients" and result.get("focused"):
            rows.append(result["focused"])
        projects = [pid for row in rows for pid in row.get("project_ids", [row["project_id"]]) if pid is not None]
        focus = params.get("focus", [""])[0]   # digits, as response() already required
        target = int(focus) if focus else None
        # A room the answer does not hold was not shown, so the record must not name it.
        return target if target in projects else None, list(dict.fromkeys(projects)), searched
    if route == "item":
        project = (result or {}).get("project_id") or (result or {}).get("item", {}).get("project_id")
        return project, [] if project is None else [project], searched
    asked = params.get("project", [])
    project = int(asked[0]) if len(asked) == 1 and asked[0].isascii() and asked[0].isdigit() else None
    if result and result.get("project_ids"):
        return project, result["project_ids"], searched
    if result and route in ("evidence", "thread", "attachments", "panel", "registered"):
        project = result.get("project_id", project)
    return project, [] if project is None else [project], searched


def route_surface(route, modules=None):
    """``static``, ``api`` or ``page``: the kind of path a request asked for, never the path or its query."""
    if route and local_chat_assets.serves(route, modules=modules):   # an empty route is the page itself
        return "static"
    return "api" if route.startswith("api/") else "page"


class DenialRecords:
    """Which refusals of one launch still go to the access log: one per login, reason and kind of path
    (``surface``) in each window."""

    def __init__(self):
        self._lock, self._recorded = threading.Lock(), {}

    def due(self, login, reason, now=None, *, surface=None):
        now = time.monotonic() if now is None else now
        with self._lock:
            last = self._recorded.get((login, reason, surface))
            if last is not None and now - last < DENIED_RECORD_WINDOW_S:
                return False
            if len(self._recorded) >= DENIED_RECORD_KEYS:
                self._recorded = {key: at for key, at in self._recorded.items()
                                  if now - at < DENIED_RECORD_WINDOW_S}
                if len(self._recorded) >= DENIED_RECORD_KEYS:
                    # More distinct refused logins within one window than the table holds: stay bounded.
                    return False
            self._recorded[(login, reason, surface)] = now
            return True

    def forget(self, login, reason, *, surface=None):
        """The record was not written after all: the next refusal tries again."""
        with self._lock:
            self._recorded.pop((login, reason, surface), None)


STATUS_FILENAME = "local_chat_status.json"
STATUS_INTERVAL_S = 30
SERVICE_TICK_SECONDS = 1.0


def record_startup_refusal(access_log_dir, reason, now=None):
    """Add why the resident did not start to its last status, so health_watch can say why the board is down.

    Only a code and a time. The next successful start rewrites the whole file, which clears it."""
    if access_log_dir is None:
        return
    from health_policy import STATUS_MAX_BYTES
    path = str(Path(access_log_dir) / STATUS_FILENAME)
    try:
        status = safe_io.read_json_nofollow(path, STATUS_MAX_BYTES)
    except (OSError, ValueError, RecursionError):
        status = None
    if not isinstance(status, dict):
        status = {"version": 1}
    status["startup_refused"] = {"reason": reason, "at": time.time() if now is None else now}
    try:
        safe_io.atomic_publish_text(path, json.dumps(status, ensure_ascii=False))
    except OSError:
        pass


class ChatServer(ThreadingHTTPServer):
    """A loopback capability URL or a resident workspace. Both resident transports share staff sessions,
    access logging and the same read-only route restrictions. A login-restricted (personal) workspace is
    read-only unless direct TLS verifies every connection's Tailscale account itself."""

    # One page load can open a socket for each stylesheet, script and initial API read
    # at once. The small default listen backlog can reject part of that burst on macOS.
    request_queue_size = 32

    def __init__(self, snapshot, allowed, port=0, homecare=None, modules=None, route_settings=None,
                 tailnet_host=None, access_log_dir=None, socket_path=None, cmd_int=None,
                 command_inbox=None, live_ledger=None, read_only=False, viewer_login=None, https_identity=None):
        if modules is None:
            selected_modules = homecare_catalog.configured(None)
        else:
            if isinstance(modules, str) or not isinstance(modules, (list, tuple)):
                raise ValueError("homecare_modules_invalid")
            selected_modules = homecare_catalog.configured({"homecare": {"modules": list(modules)}})
        resident = tailnet_host is not None
        if read_only and (not resident or any(v is not None for v in
                                             (route_settings, cmd_int, command_inbox, live_ledger))):
            raise ValueError("read-only mode needs a resident workspace without write or route settings")
        if viewer_login is not None and (not (read_only or https_identity) or not viewer_login.strip()):
            raise ValueError("a restricted login needs a read-only workspace or direct TLS, and a nonempty login")
        if https_identity is not None and (not viewer_login or not https_identity or port):
            raise ValueError("direct TLS requires a pinned personal viewer and a fixed port")
        self.https_identity = https_identity
        self.https_probe = None
        self.https_gateway = None
        self.ceremonies = passkeys.Ceremonies() if https_identity else None
        self.read_only = read_only
        self.viewer_login = viewer_login.strip().lower() if viewer_login is not None else None
        if resident and (homecare is None or socket_path is None or not TAILNET_HOST.match(tailnet_host)
                         or access_log_dir is None):
            raise ValueError("resident mode needs a home-care ledger, a private socket, a *.ts.net name and "
                             "an access log directory")
        if socket_path is not None and not resident:
            raise ValueError("socket_path needs resident mode")
        self.tailnet_host = tailnet_host
        # A non-secret label of the screen code. An open page compares it to see that the service was updated.
        self.build = None
        self.socket_path = None if socket_path is None else Path(socket_path)
        self._socket_identity = None
        self.access_log_dir = None if access_log_dir is None else Path(access_log_dir)
        self.status_path = self.access_log_dir / STATUS_FILENAME if resident else None
        self.started_at = time.time()
        self._status_lock = threading.Lock()
        self._resume_lock = threading.Lock()
        self.resume_marks = {}
        self._next_status_at = 0.0
        self._import_failures = 0
        self._import_failing_since = None
        self._http_5xx = 0
        self._handler_errors = 0
        self._service_errors = 0
        self._service_stop = threading.Event()
        self._service_thread_lock = threading.Lock()
        self._service_thread = None
        self._activity_lock = threading.Lock()
        self._last_activity = time.monotonic()
        self._active_requests = 0
        self._snapshot_missing_since = None
        self._last_snapshot_stat = 0.0
        self._idle_exit_triggered = False
        self._on_idle_exit = None
        self.snapshot = Path(snapshot)
        self.allowed = None if allowed is None else frozenset(allowed)
        self.token = secrets.token_urlsafe(32)
        # Writes carry this value in a header that a cross-site page cannot read or set. It changes on every
        # launch of a loopback URL; the resident workspace keeps it across launches (resident_csrf_key).
        self.csrf = secrets.token_urlsafe(32)
        self.csrf_key_fallback = False
        self.denials = DenialRecords()
        self.llm_key_reviews = local_chat_llm_keys.Reviews()
        self.homecare = None if homecare is None else Path(homecare)
        self.homecare_registry = homecare_catalog.registry(selected_modules)
        self.local_chat_asset_modules = self.homecare_registry.modules[1:]
        if tailnet_host:
            self.build = local_chat_assets.build_hash(self.local_chat_asset_modules)
        self.route_settings = route_settings
        self.inference_runs = (homecare_inference_runs.Runs(self.homecare, self.homecare_registry)
                               if self.homecare is not None and not read_only else None)
        self.transcription = (homecare_transcription.Worker(self.homecare, self.homecare_registry)
                              if self.homecare is not None and resident and not read_only and allowed is None else None)
        self.map_downloads = (homecare_map_downloads.MapDownloads(self.homecare, self.homecare_registry)
                              if self.homecare is not None and not read_only else None)
        self.cmd_int = None if cmd_int is None else Path(cmd_int)
        self.command_inbox = None if command_inbox is None else Path(command_inbox)
        self.live_ledger = None if live_ledger is None else Path(live_ledger)
        if self.homecare is not None:
            import patient_brief
            patient_brief.prepare_reader()
            db_init = homecare_store.connect(self.homecare, self.homecare_registry.modules)
            try:
                if self.transcription is not None:
                    with suppress(Exception):
                        import mcs_util as _mcs_util
                        local_chat_audio_switch.commit_if_ready(_mcs_util.HOME, db_init)
            finally:
                db_init.close()
        if resident:
            self.address_family = socket.AF_UNIX
            _prepare_unix_socket(self.socket_path)
            self.csrf, self.csrf_key_fallback = _load_resident_csrf_key(
                self.socket_path, f"{tailnet_host}\0{https_identity or ''}")
            super().__init__(str(self.socket_path), ChatHandler)
        else:
            super().__init__(("127.0.0.1", port), ChatHandler)
        self.patient_import = hc.PatientImport(self)
        try:
            self.patient_import.refresh()
        except Exception:
            # The first import is the same service boundary as later passes: unexpected input must
            # not keep the login screen itself from starting. The service thread retries it.
            self.record_service_error()
        self.write_status(force=True)

    def record_http_5xx(self):
        with self._status_lock:
            self._http_5xx += 1

    def record_import_outcome(self, ok, now=None):
        """Count one decided patient-import attempt. A status write itself decides nothing,
        so a certificate renewal or a heartbeat never counts the same failure twice."""
        now = time.time() if now is None else now
        with self._status_lock:
            if ok:
                self._import_failures = 0
                self._import_failing_since = None
            elif not hc.snapshot_unpublished(self.snapshot):
                # Before the first publication there is nothing to import: not a failure.
                self._import_failures += 1
                if self._import_failing_since is None:
                    self._import_failing_since = now

    def status_snapshot(self, now=None):
        """Non-PHI operational status for local_chat_status.json (codes, timestamps and counts only)."""
        now = time.time() if now is None else now
        gateway = self.https_gateway
        tls_info = gateway.tls_status() if gateway is not None else {
            "state": "disabled", "not_after": None, "last_renew_at": None,
            "last_error": None, "consecutive_failures": 0}
        with self._status_lock:
            state_name = (self.patient_import.state or {}).get("state", "waiting")
            return {
                "version": 1,
                "pid": os.getpid(),
                "started_at": self.started_at,
                "heartbeat_at": now,
                "mode": "direct_https" if self.https_identity else "serve",
                "read_only": bool(self.read_only),
                "build": self.build,
                "csrf_key_fallback": bool(self.csrf_key_fallback),
                "patient_import": {
                    "state": state_name,
                    "consecutive_failures": self._import_failures,
                    "failing_since": self._import_failing_since,
                },
                "tls": tls_info,
                "recent_errors": {
                    "http_5xx": self._http_5xx,
                    "handler_errors": self._handler_errors,
                    "service_errors": getattr(self, "_service_errors", 0),
                },
            }

    def write_status(self, *, force=False):
        """Atomically publish non-PHI runtime status to data/local_chat_status.json."""
        if self.status_path is None:
            return False
        mono = time.monotonic()
        if not force and mono < self._next_status_at:
            return False
        payload = self.status_snapshot()
        self._next_status_at = mono + STATUS_INTERVAL_S
        try:
            safe_io.atomic_publish_text(str(self.status_path), json.dumps(payload, ensure_ascii=False))
        except OSError:
            return False
        return True

    def record_service_error(self):
        """Count one failed background-service pass without patient data."""
        with self._status_lock:
            self._service_errors += 1

    def mark_activity(self):
        """Record a verified loopback request's activity timestamp."""
        with self._activity_lock:
            self._last_activity = time.monotonic()

    def process_request_thread(self, request, client_address):
        with self._activity_lock:
            self._active_requests += 1
        try:
            super().process_request_thread(request, client_address)
        finally:
            with self._activity_lock:
                self._active_requests = max(0, self._active_requests - 1)

    def check_idle_exit(self, *, missing_after_s=1800.0):
        """Exit an unattended loopback server whose snapshot has been missing for ``missing_after_s``."""
        if self.tailnet_host or self._on_idle_exit is None or self._idle_exit_triggered:
            return False
        now = time.monotonic()
        if now - self._last_snapshot_stat < 5.0:
            return False
        self._last_snapshot_stat = now
        try:
            os.stat(self.snapshot)
        except FileNotFoundError:
            if self._snapshot_missing_since is None:
                self._snapshot_missing_since = now
        except OSError:
            self._snapshot_missing_since = None
            return False
        else:
            self._snapshot_missing_since = None
            return False
        with self._activity_lock:
            idle_s = now - self._last_activity
            active = self._active_requests
        if active == 0 and now - self._snapshot_missing_since >= missing_after_s and idle_s >= missing_after_s:
            self._idle_exit_triggered = True
            self._on_idle_exit("snapshot_missing")
            return True
        return False

    def service_actions(self):
        """socketserver's accept-loop hook stays empty; database work never runs beside accept()."""

    def run_service_pass(self):
        """Run one import/notification pass; a failed step is counted and neither the other step nor later passes stop."""
        before = (self.patient_import.state or {}).get("state")
        try:
            self.patient_import.refresh()
        except Exception:
            self.record_service_error()
        try:
            hc.background_sync(self)
        except Exception:
            self.record_service_error()
        homecare_path = getattr(self, "homecare", None)
        homecare_registry = getattr(self, "homecare_registry", None)
        if (
            homecare_path is not None
            and getattr(self, "transcription", None) is not None
            and homecare_registry is not None
            and Path(homecare_path).is_file()
        ):
            try:
                import mcs_util as _mcs_util
                if local_chat_audio_switch.has_pending_switch(_mcs_util.HOME):
                    db_sw = homecare_store.connect(homecare_path, homecare_registry.modules, migrate=False)
                    try:
                        local_chat_audio_switch.commit_if_ready(_mcs_util.HOME, db_sw)
                    finally:
                        db_sw.close()
            except Exception:
                self.record_service_error()
        after = (self.patient_import.state or {}).get("state")
        try:
            self.write_status(force=after != before)
        except Exception:
            self.record_service_error()

    def _service_loop(self):
        while not self._service_stop.wait(SERVICE_TICK_SECONDS):
            try:
                self.run_service_pass()
                local_chat_models.sample_host(self)
                self.check_idle_exit()
            except Exception:
                # The passes guard their own steps; this backstop guards the loop itself.
                self.record_service_error()

    def start_service_thread(self):
        """Run background actions independently of the HTTP accept loop."""
        with self._service_thread_lock:
            thread = self._service_thread
            if thread is not None and thread.is_alive():
                return thread
            self._service_stop.clear()
            thread = threading.Thread(target=self._service_loop, name="mcs-local-chat-service", daemon=True)
            self._service_thread = thread
            thread.start()
            return thread

    def stop_service_thread(self, timeout=2.0):
        """Ask the background pass to stop; a long database operation is not allowed to hang shutdown."""
        self._service_stop.set()
        with self._service_thread_lock:
            thread = self._service_thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)

    def serve_forever(self, poll_interval=0.5):
        self.start_service_thread()
        try:
            return super().serve_forever(poll_interval)
        finally:
            self.stop_service_thread()

    def server_bind(self):
        TCPServer.server_bind(self)
        if self.socket_path is None:
            self.server_name, self.server_port = self.server_address
        else:
            os.chmod(self.socket_path, 0o600)
            bound = self.socket_path.stat()
            self._socket_identity = (bound.st_dev, bound.st_ino)
            self.server_name, self.server_port = self.tailnet_host, 0

    def finish_request(self, request, client_address):
        # A private socket in direct mode only verifies the listeners and the certificate. It carries no login.
        if self.https_identity:
            if self.https_probe:
                self.https_probe(request, client_address)
            return
        super().finish_request(request, client_address)

    def server_close(self):
        if getattr(self, "transcription", None):
            self.transcription.close()
        if getattr(self, "inference_runs", None):
            self.inference_runs.close()
        if getattr(self, "map_downloads", None):
            self.map_downloads.close()
        self.stop_service_thread()
        super().server_close()
        if self.socket_path is not None and self._socket_identity is not None:
            try:
                current = self.socket_path.lstat()
                if stat.S_ISSOCK(current.st_mode) and (current.st_dev, current.st_ino) == self._socket_identity:
                    self.socket_path.unlink()
            except OSError:
                pass

    @property
    def url(self):
        if self.tailnet_host:
            return f"https://{remote_authority(self.tailnet_host, self.https_identity)}/"
        return f"http://127.0.0.1:{self.server_port}/{self.token}/"

    def handle_error(self, request, client_address):
        # No request paths, patient data or exceptions in console logs.
        with self._status_lock:
            self._handler_errors += 1


class ChatHandler(BaseHTTPRequestHandler):
    """Transport, authentication and dispatch of one request; each feature answers through the helpers below."""

    # On a direct Tailscale TLS connection (one device), a page load reuses a few connections instead of
    # a new handshake and peer lookup per file. Each request is still authorized from its own cookie, and
    # the approval and session are read again from the ledger. Only the verified peer is reused, for a
    # bounded time. Serve's shared upstream connection is never kept open.
    protocol_version = "HTTP/1.1"
    KEEPALIVE_IDLE = 2
    KEEPALIVE_AGE = 30
    KEEPALIVE_REQUESTS = 100

    verified_peer = None
    device_policy = None

    def __init__(self, request, client_address, server, *, verified_peer=None):
        self.verified_peer = verified_peer
        super().__init__(request, client_address, server)

    def setup(self):
        self.request.settimeout(10)
        self.serve_peer = (self.server.tailnet_host is not None and not self.server.https_identity
                           and _peer_uid(self.request) == 0)
        super().setup()

    def handle(self):
        started, served = time.monotonic(), 0
        while True:
            gateway = getattr(self.server, "https_gateway", None)
            if gateway is not None and gateway.stopped.is_set():
                return
            served += 1
            # Decide before answering, so the last response of a connection says so.
            self._reusable = (self.verified_peer is not None and served < self.KEEPALIVE_REQUESTS
                              and time.monotonic() - started < self.KEEPALIVE_AGE)
            self._answered = False
            self.handle_one_request()
            if self.close_connection or not self._answered:
                return
            # An idle browser connection releases its worker and the shared connection slot quickly.
            self.request.settimeout(self.KEEPALIVE_IDLE)

    def parse_request(self):
        # The short wait applies only between requests. Bodies and answers keep the regular limit.
        self.request.settimeout(10)
        return super().parse_request()

    def _keeps_connection(self, status):
        """Only a successful read without a request body, on a reusable connection, stays open."""
        if not getattr(self, "_reusable", False) or status >= 400 or self.command not in ("GET", "HEAD"):
            return False
        # An unread body would be parsed as the next request.
        return (self.headers.get("Content-Length", "0").strip() == "0"
                and "Transfer-Encoding" not in self.headers and "Expect" not in self.headers)

    # URLs contain a per-launch capability; never write them or clinical queries to logs.
    def log_message(self, *_args):
        pass

    def send_response(self, code, message=None):
        super().send_response(code, message)
        # The standard library calls send_error before dispatch (and before _send
        # marks the request answered). Keep its HTTP framing and HEAD handling.
        if code >= 400 and not getattr(self, "_answered", False):
            self._response_policy()

    def _response_policy(self, data=None, mime=None, headers=()):
        if not any(name.lower() == "cache-control" for name, _ in headers):
            self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        # Only the care board page may ask for the microphone (to record a visit with consent); it says so itself.
        if not any(name.lower() == "permissions-policy" for name, _ in headers):
            self.send_header("Permissions-Policy", "microphone=()")
        # a served PDF stays inline but runs in an opaque origin: no script or form reaches this site
        enrollment = data is ENROLL_PAGE or any(data is page for page in DEVICE_PAGES.values())
        scripts = ENROLL_SCRIPT_HASH if enrollment else ""
        styles = ENROLL_STYLE_HASH if enrollment else ""
        if not any(name.lower() == "content-security-policy" for name, _ in headers):
            self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'" + scripts + "; "
                             "style-src 'self'" + styles + "; connect-src 'self'; img-src 'self'; "
                             "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
                             + ("; sandbox" if mime == "application/pdf" else ""))

    def _send(self, status, data=b"", mime="text/plain; charset=utf-8", headers=()):
        # A write may leave an unread body, and a refusal makes the browser start over on a fresh connection.
        self._answered = True
        if status >= 500:
            recorder = getattr(self.server, "record_http_5xx", None)
            if callable(recorder):
                recorder()
        if not self._keeps_connection(status):
            self.close_connection = True
        self.send_response(status)
        self.send_header("Content-Type", mime)
        # RFC 9110 §8.6: a 304 carries no Content-Length unless it equals the 200
        # answer's length. An empty body never does, so the header is omitted.
        streamed = hasattr(data, "read")
        if status != 304:
            self.send_header("Content-Length", str(data.length if streamed else len(data)))
        if getattr(self, "close_connection", True):
            self.send_header("Connection", "close")
        for name, value in headers:
            self.send_header(name, value)
        self._response_policy(data, mime, headers)
        self.end_headers()
        try:
            if streamed:
                written = 0
                try:
                    while chunk := data.read(262144):
                        self.wfile.write(chunk)
                        written += len(chunk)
                    if written != data.length:
                        self.close_connection = True
                finally:
                    close = getattr(data, "close", None)
                    if callable(close):
                        close()
            else:
                self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True

    def _accepts_gzip(self):
        encodings = self.headers.get_all("Accept-Encoding") or ()
        return any(part.strip().lower() == "gzip" for value in encodings for part in value.split(","))

    def _json(self, status, data, headers=(), *, compress=True):
        body = json.dumps(data, ensure_ascii=False).encode()
        extra = tuple(headers) if headers else ()
        if compress and len(body) >= 1024 and self._accepts_gzip():
            body = gzip.compress(body, compresslevel=4, mtime=0)
            extra = extra + (("Content-Encoding", "gzip"), ("Vary", "Accept-Encoding"))
        if extra:
            self._send(status, body, "application/json", extra)
        else:
            self._send(status, body, "application/json")

    def _error(self, status, code):
        """A JSON error carrying one fixed code."""
        self._json(status, {"error": code}, compress=False)

    def _cookie_header(self):
        cookies = self.headers.get_all("Cookie") or ()
        return "; ".join(cookies) if cookies else None

    def _csrf_token(self):
        if not self.server.tailnet_host:
            return self.server.csrf
        return hc.browser_csrf(self.server.csrf, hc.session_cookie(self._cookie_header()), self.user)

    def _csrf_matches(self):
        values = self.headers.get_all("X-MCS-CSRF") or []
        expected = self._csrf_token()
        return bool(expected and len(values) == 1 and hmac.compare_digest(values[0].encode(), expected.encode()))

    def _csrf_ok(self, content_type="application/json"):
        """Both JSON and binary writes must pass the same launch and browser check."""
        return self.headers.get_all("Content-Type") == [content_type] and self._csrf_matches()

    @contextmanager
    def _view(self):
        view = View(self.server.snapshot)
        try:
            yield view
        finally:
            view.close()

    def _audit(self, op, kind, **fields):
        """Whether this staff member's operation was appended to the access log (no names, text or bodies)."""
        try:
            actor = (f"staff:{self.user['staff_id']}" if self.device_policy and self.device_policy.shared
                     else f"tailscale:{self.login}")
            access_log.record(self.server.access_log_dir, via="local_chat", actor=actor,
                              op=op, kind=kind, **fields)
        except (access_log.AccessLogError, OSError, ValueError):
            return False
        return True

    def _denied(self, login, reason, route=None):
        """A security audit of a refused resident request: no patient data, only the fixed reason and, when
        the refused ``route`` is known, its kind (``route_surface``) in the record's channel."""
        surface = None if route is None else route_surface(
            route, modules=getattr(self.server, "local_chat_asset_modules", None))
        if (getattr(self.server, "access_log_dir", None) is None
                or not self.server.denials.due(login, reason, surface=surface)):
            return
        try:
            access_log.record(self.server.access_log_dir, via="local_chat",
                              actor=f"tailscale:{login}" if login else "tailscale:unknown",
                              channel=surface, op="denied", kind=reason, outcome="denied")
        except (access_log.AccessLogError, OSError, ValueError):
            self.server.denials.forget(login, reason, surface=surface)

    def _peer_login(self):
        if getattr(self.server, "https_identity", None):
            forbidden = ("tailscale-", "x-forwarded-", "forwarded", "x-real-ip")
            if not self.verified_peer or any(name.lower().replace("_", "-").startswith(forbidden)
                                             for name in self.headers):
                return None
            return self.verified_peer.login
        logins = self.headers.get_all(IDENTITY) or []
        if self.serve_peer and len(logins) == 1:
            return logins[0].strip().lower() or None
        return None

    def _conflicting_content_length(self):
        """RFC 9112 §6.3: duplicated lengths are one framing only when every decimal value agrees."""
        values = set()
        for header in self.headers.get_all("Content-Length") or []:
            for part in header.split(","):
                part = part.strip()
                if part:
                    # Compared as normalized digit strings: int() would raise past the
                    # conversion digit limit on a hostile length, and a length of leading
                    # zeros is still one decimal value.
                    if part.isascii() and part.isdigit():
                        part = part.lstrip("0") or "0"
                    values.add(part)
        return len(values) > 1

    def _route(self, *, write=False):
        """The route after the capability prefix, or None once a refusal was sent.

        A resident request needs a verified transport and, outside the login exchange, an active
        staff session. On approved shared PCs these are intentionally separate identities."""
        if self._conflicting_content_length():
            # A mis-framed request is rejected before dispatch and the connection closed;
            # reading it as either length could desynchronize every request after it.
            self._send(400)
            return None
        local, resident = f"127.0.0.1:{self.server.server_port}", self.server.tailnet_host
        identity = getattr(self.server, "https_identity", None)
        authority = remote_authority(resident, identity if self.verified_peer else None) if resident else local
        page_origin = ("https://" if resident else "http://") + authority
        origin = self.headers.get("Origin")
        host = self.headers.get_all("Host") or []
        # A link in another site (a browser chat app) opens only the login page. Its script then checks
        # the session with a same-origin request. No other cross-site request reaches a route.
        landing = bool(resident and not write and self.headers.get_all("Sec-Fetch-Site") == ["cross-site"]
                       and self.headers.get_all("Sec-Fetch-Mode") == ["navigate"]
                       and self.headers.get_all("Sec-Fetch-Dest") == ["document"] and self.command == "GET")
        if (host != [authority] or origin not in (None, page_origin)
                or len(self.headers.get_all("Origin") or []) > 1
                or len(self.headers.get_all("Sec-Fetch-Site") or []) > 1
                or self.headers.get("Sec-Fetch-Site") not in (None, "same-origin", "none") and not landing
                or write and (origin is None or self.headers.get("Sec-Fetch-Site") not in (None, "same-origin"))):
            if not resident and host in ([f"localhost:{self.server.server_port}"], ["localhost"]):
                self._send(
                    403,
                    f"localhost ではなく 127.0.0.1 の URL（http://{local}/<専用トークン>/）をそのまま開いてください。\n".encode(),
                )
            else:
                self._send(403)
            return None
        if len(self.path) > 8192:
            self._send(414)
            return None
        parts = urlsplit(self.path)
        prefix = "/" if resident else "/" + self.server.token + "/"
        if not hmac.compare_digest(parts.path[:len(prefix)].encode(), prefix.encode()):
            self._send(404)
            return None
        if not resident:
            self.server.mark_activity()
        route = parts.path[len(prefix):]
        self.user, self.login = None, None
        if landing and route not in ("", "enroll", local_chat_developer.PAGE):
            self._send(403)
            return None
        if resident:
            # In direct HTTPS mode the private Unix socket can only answer this owner-local probe.
            if not self.verified_peer and (route == SERVE_PROBE_PATH or route.startswith(SERVE_PROBE_PATH + "/")):
                # The setup's expectation of this workspace: personal over direct TLS (with writes), personal
                # through Serve (read-only) or the read-only staff viewer. The writable staff workspace has none.
                mode = ("personal-https" if identity else "personal" if getattr(self.server, "viewer_login", None)
                        else "staff" if getattr(self.server, "read_only", False) else None)
                matches = mode is not None and route == f"{SERVE_PROBE_PATH}/{mode}"
                self._send(403, UNREGISTERED if route == SERVE_PROBE_PATH or matches else b"")
                return None
            if not self.serve_peer and not self.verified_peer:
                self._send(403)
                return None
            self.login = self._peer_login()
            if not self.login:
                self._denied(None, "header_invalid", route)
                self._send(403)
                return None
            # Only direct TLS can supply the verified node needed for explicit device grants.
            # Serve's personal viewer still accepts only its pinned login.
            restricted = getattr(self.server, "viewer_login", None)
            peer = self.verified_peer
            if (peer and (not identity or self.server.read_only
                          or peer.personal_owner and self.login != restricted)
                    or not peer and restricted is not None and self.login != restricted):
                self._denied(self.login, "login_not_allowed", route)
                self._send(403)
                return None
            if local_chat_developer.owns(route) and (not landing or route == local_chat_developer.PAGE):
                local_chat_developer.handle(self, route, write=write)
                return None
            try:
                # The landing never resolves or refreshes a session, whatever cookie a browser sends.
                header = None if landing else self._cookie_header()
                if peer:
                    self.device_policy, self.user = hc.direct_session(
                        self.server, header, peer, signing_out=write and route == "api/hc/session.signout",
                        describe=not write and route == "api/session")
                else:
                    self.user = hc.session_user(self.server, hc.session_cookie(header), self.login)
            except ValueError:
                self._denied(self.login, "device_not_approved", route)
                self._send(403, DEVICE_REFUSED, headers=(("X-MCS-Session", "required"),))
                return None
            except (OSError, sqlite3.Error, RuntimeError):
                self._send(503)
                return None
            if landing:
                self._enrollment(200)
                return None
            # Only the sign-in flow can answer without an active staff session.
            auth_exchange = write and peer and route in passkeys.ROUTES and not self.server.read_only
            if self.user is None and route not in UNAUTHENTICATED_ROUTES and not auth_exchange:
                self._denied(self.login, "session_required", route)
                # The fixed URL of a viewer or personal workspace carries no code, and a browser opening the
                # bookmark can enroll even after its cookie expired: both open the code entry. Keep the
                # non-HTML response and the owner-local readiness probe compatible.
                wants_html = "text/html" in self.headers.get("Accept", "").lower()
                if not write and not route and (getattr(self.server, "read_only", False)
                                                or restricted is not None or wants_html):
                    self._enrollment(403)
                else:
                    self._send(403, UNREGISTERED, "text/plain; charset=utf-8", (("X-MCS-Session", "required"),))
                return None
            # A tab can outlive the server process or the registration in another tab.
            # Reject a stale page before parsing a write or returning a different member's data.
            # A session check itself never needs the old token; the cookie and tailnet login still apply.
            if (self.user and route.startswith("api/") and route not in UNAUTHENTICATED_ROUTES
                    and "X-MCS-CSRF" in self.headers and not self._csrf_matches()):
                self._send(403, b'{"error":"screen_changed"}', "application/json", (("X-MCS-Session", "refresh"),))
                return None
            if getattr(self.server, "read_only", False) and not reader_route(
                    route, write=write, modules=getattr(self.server, "local_chat_asset_modules", None)):
                self._send(403)
                return None
        return route, parts.query

    def _enrollment(self, status):
        page = DEVICE_PAGES[self.device_policy.mode] if self.device_policy else ENROLL_PAGE
        self._send(status, page, "text/html; charset=utf-8")

    def _resume_allowed(self):
        """Whether this personal session may reopen the workspace without a new sign-in, recording
        the attempt when it may. None when reopening is out of scope anyway (no valid personal
        session), so the answer carries no signal an unauthenticated probe could use."""
        if not (self.server.tailnet_host and self.user and self.device_policy
                and self.device_policy.mode == "personal"):
            return None
        cookie = hc.session_cookie(self._cookie_header())
        if not cookie:
            return None
        key = hc.screen_id(cookie)
        now = time.monotonic()
        with self.server._resume_lock:
            marks = self.server.resume_marks
            last = marks.get(key)
            if last is not None and now - last < RESUME_GAP_SECONDS:
                return False
            # Only a reopen the browser is told to make is recorded; a throttled check leaves
            # the window where it is, so the next minute can try again. Entries older than the
            # gap are dead weight and dropped with each write.
            marks[key] = now
            for stale, stamp in list(marks.items()):
                if now - stamp >= RESUME_GAP_SECONDS:
                    del marks[stale]
            return True

    def _session(self):
        if self.server.tailnet_host and self.user is None:
            # pre-authentication the answer carries neither the CSRF token nor any record
            return {"authenticated": False, "resident": True}
        reader = getattr(self.server, "read_only", False)
        device = {}
        if self.device_policy and self.user:
            # Stable across a service restart, changes on every new login. Never a bearer credential.
            cookie = hc.session_cookie(self._cookie_header())
            device["device"] = {"mode": self.device_policy.mode,
                                "session": hc.screen_id(cookie),
                                "has_passkey": self.user.get("has_passkey", bool(self.device_policy.shared)),
                                "idle_seconds": self.user.get("idle_seconds"),
                                "can_register": self.user.get("can_register", False)}
        if self.user and not reader:
            device["round_batch"] = local_chat_rounds.batch_limits(self)
        return {**device, "csrf": self._csrf_token(), "homecare": self.server.homecare is not None and not reader,
                # The launch-time project restriction (#1147): office-wide artifacts like the cooperation
                # settlement confirmation are only produced when the launch is not restricted (#1206).
                "office_wide": self.server.allowed is None,
                "local_ai": local_chat_models.permitted(self.server),
                "staff_admin": bool(self.user and self.user.get("admin")),
                "read_only": reader, "vocabulary": local_chat_vocabulary.payload(),
                "personal_viewer": bool(self.user and getattr(self.server, "viewer_login", None)
                                        and (not self.verified_peer or self.verified_peer.personal_owner
                                             and not self.device_policy.shared)),
                "stamps": False if reader else local_chat_stamps.available(self),
                "routes": not reader and getattr(self.server.route_settings, "local", False),
                "visit_map": self.server.homecare is not None and not reader,
                "route_state": None if reader else getattr(self.server.route_settings, "state", "unconfigured"),
                "summary": periodic_summary_view.enabled(),
                "resident": bool(self.server.tailnet_host),
                "build": getattr(self.server, "build", None),
                "snapshot_ready": not hc.snapshot_unpublished(getattr(self.server, "snapshot", None)),
                "login": "shared" if self.device_policy and self.device_policy.shared else self.login,
                "user": self.user and {"staff_id": self.user["staff_id"], "name": self.user["name"]}}

    def do_GET(self):
        found = self._route()
        if found is None:
            return
        route, query = found
        if local_chat_assets.serves(route, modules=getattr(self.server, "local_chat_asset_modules", None)):
            if self.server.tailnet_host and self.user is None:
                # static assets are part of the authenticated surface in resident mode
                self._send(403)
                return
            try:
                data, mime, headers = local_chat_assets.content(
                    route, bool(self.server.tailnet_host), self.headers.get_all("Accept-Encoding", []), bundled=True,
                    modules=getattr(self.server, "local_chat_asset_modules", None))
            except KeyError:
                self._send(404)
                return
            etag = dict(headers).get("ETag")
            if etag and etag_matches(self.headers.get("If-None-Match"), etag):
                self._send(304, b"", mime, tuple(h for h in headers if h[0] != "Content-Encoding"))
            else:
                self._send(200, data, mime, headers)
        elif route == "enroll" and self.server.tailnet_host:
            self._enrollment(200)
        elif route == "api/session":
            # Never compress responses carrying per-session CSRF secrets (BREACH defense-in-depth).
            session = self._session()
            if "resume" in parse_qs(query, keep_blank_values=True):
                allowed = self._resume_allowed()
                if allowed is not None:
                    session["resume"] = allowed
            self._json(200, session, compress=False)
        elif route == "api/hc/install-settings":
            local_chat_install_settings.read(self, query)
        elif route == "api/hc/stamp-operators":
            stamp_operators.read(self, query)
        elif route == "api/hc/stamp-status":
            local_chat_stamps.status(self, query)
        elif route == "api/hc/stamp-batch-status":
            local_chat_stamps.batch_status(self, query)
        elif route == "api/ops/receipt":
            local_chat_requests.receipt(self, query)
        elif route == "api/ops/notification-holds":
            local_chat_notifications.holds(self, query)
        elif route == "api/ops/round.marks":
            local_chat_rounds.marks(self, query)
        elif route == "api/ops/closing.history":
            local_chat_closing.history(self, query)
        elif route == "api/ops/closing.carryover":
            local_chat_closing.carryover(self, query)
        elif route == "api/ops/statistics.period":
            local_chat_system.statistics(self, query, period=True)
        elif route == "api/ops/statistics":
            local_chat_system.statistics(self, query)
        elif route == "api/ops/model.status":
            local_chat_models.status(self)
        elif route == "api/ops/llm.status":
            local_chat_llm.status(self, query)
        elif route == "api/ops/model.progress":
            local_chat_models.progress(self, query)
        elif route == "api/ops/model.runs":
            local_chat_model_runs.status(self)
        elif route == "api/ops/audio.status":
            local_chat_audio_ops.status(self, query)
        elif route == "api/ops/audio.runs":
            local_chat_audio_runs.status(self, query)
        elif route == "api/ops/system.status":
            local_chat_system.status(self, query)
        elif route == "api/ops/system.news":
            local_chat_news.read(self, query)
        elif route == "api/ops/requests-all":
            local_chat_requests.read_all(self, query)
        elif route == "api/requests":
            local_chat_requests.read(self, query)
        elif route == "api/mcs-attachment":
            local_chat_files.mcs_attachment(self, query)
        elif route == "api/hc/file":
            # files have no existence outside the resident mode: a normal launch cannot even probe them
            if not self.server.tailnet_host:
                self._send(404)
            elif self.user is None:
                self._send(403)
            else:
                hc.handle(self, "GET", route[7:], query)
        elif route.startswith("api/hc/"):
            hc.handle(self, "GET", route[7:], query)
        elif route.startswith("api/"):
            self._mcs(route[4:], query)
        else:
            self._send(404)

    def _recorded(self, route, query, result=None, outcome="ok"):
        """Log the verified actor of a resident read (staff ID on a shared PC, Tailscale login elsewhere) after
        it was computed and before it is answered, since the record says which or how many patients it shows.
        Withhold any read that cannot be recorded. No names, query text or bodies are logged."""
        if not self.server.tailnet_host:
            return True
        try:
            project, patients, searched = read_subject(route, query, result)
        except ValueError:
            return False
        # The access log keeps only [a-z0-9_.] kinds: facility-board is spelled facility_board, not "invalid".
        return self._audit("view", route.replace("-", "_"), outcome=outcome, query=searched,
                           **local_chat_access.fields(route, query, project, patients))

    def _read_scope(self, route, query, allowed):
        """Resolve both room IDs and ledger patients. One shared room can span multiple units."""
        values = parse_qs(query, max_num_fields=10)
        scope = values.get("scope", ["all"])[0]
        filter_values = {part for part in values.get("filter", [""])[0].split(",") if part}
        needs_ledger = scope != "all" or filter_values & {"mine", "unlinked"}
        if not needs_ledger or route not in SCOPED_VIEWS:
            return allowed, None
        if self.server.homecare is None or getattr(self.server, "read_only", False):
            raise ValueError("bad_scope")
        actor_values = values.get("actor", [])
        actor = self.user and self.user.get("staff_id")
        assignment_scope = scope == "mine" or "mine" in filter_values
        if assignment_scope:
            if actor is None and actor_values and actor_values[0]:
                # A query parameter never supplies assignment authority. 担当の絞り込みは
                # 職員セッション本人だけが使える。
                raise ValueError("bad_scope")
            if actor_values and actor_values[0] and str(actor) != actor_values[0]:
                raise ValueError("bad_scope")
        # ``actor`` is meaningless for home/facility/unit scopes. まちそいが選択中の
        # 操作者IDを添えても、担当者に関係しない範囲の読み取りを拒否しない。
        projects, patients = None, None
        db = homecare_store.connect_readonly(self.server.homecare)
        try:
            if scope != "all":
                params = {"scope": scope}
                if scope == "mine" and actor is not None:
                    params["actor"] = str(actor)
                resolved = homecare_api.read(
                    db, "scope", params, registry=self.server.homecare_registry, allowed=allowed,
                    mcs_patients=lambda: hc.mcs_patients(self.server.snapshot, allowed))
                projects = set(resolved["projects"])
                patients = set(resolved["patients"])
            if "mine" in filter_values:
                if type(actor) is not int:
                    raise ValueError("actor_required")
                resolved = homecare_api.read(
                    db, "scope", {"scope": "mine", "actor": str(actor)},
                    registry=self.server.homecare_registry, allowed=allowed,
                    mcs_patients=lambda: hc.mcs_patients(self.server.snapshot, allowed))
                mine = set(resolved["projects"])
                projects = mine if projects is None else projects & mine
                if route == "people":
                    assigned = set(resolved["patients"])
                    patients = assigned if patients is None else patients & assigned
            if "unlinked" in filter_values and route != "people":
                import homecare_links
                rooms = hc.mcs_patients(self.server.snapshot, allowed)
                candidates = {row["project_id"] for row in rooms}
                unlinked = candidates - {row["project_id"] for row in homecare_links.current_rows(db, rooms=rooms)}
                projects = unlinked if projects is None else projects & unlinked
        finally:
            db.close()
        if projects is None:
            return allowed, patients
        if allowed is not None:
            projects &= set(allowed)
        # None allows all rooms. An empty selection must stay empty: scope_temp accepts
        # an empty table and rejects non-positive project IDs.
        return projects, patients

    def _mcs(self, route, query):
        try:
            if route in ROOM_ROUTES or route in SCOPED_VIEWS:
                hc.refresh_import(self.server)
            allowed, patients = self._read_scope(route, query, self.server.allowed)
            terms = self.headers.get_all(local_chat_search.HEADER) if route == "search-all" else None
            if terms is not None:
                result = local_chat_search.grouped(self.server, query, terms, user=self.user,
                                                   projects=allowed, patients=patients)
            else:
                result = response(self.server.snapshot, allowed, route, query,
                                  homecare_path=None if getattr(self.server, "read_only", False) else self.server.homecare,
                                  patient_ids=patients, launch_scope=self.server.allowed,
                                  homecare_registry=getattr(self.server, "homecare_registry", None))
            if route == "people" and hasattr(self.server, "patient_import"):
                result["patient_import"] = self.server.patient_import.state
        except ValueError as exc:
            code = str(exc)
            if code in {"snapshot_upgrade_required", "published_snapshot_required"}:
                self._error(503, "snapshot_unavailable")
                return
            # Only fixed, non-clinical codes reach the browser.
            code = code if code in MCS_ERRORS else "bad_request"
            if code == "project_not_allowed":
                # A refused room is worth a record too; the refusal itself never depends on it.
                self._recorded(route, query, outcome=code)
            self._error(400, code)
        except OverflowError:
            # An id beyond SQLite's integer range names no room.
            self._error(400, "bad_request")
        except local_chat_view.ReadDeadline:
            # Nothing of a read stopped at its deadline is answered.
            self._error(503, "read_timeout")
        except ProviderSettingsUnreadable:
            # The settings file exists but cannot be read: not the same as "not configured".
            self._error(503, "config_unreadable")
        except (OSError, sqlite3.Error):
            self._error(503, "snapshot_unavailable")
        else:
            # The catalogue routes and the generation probe carry no patient record.
            if route in ("sections", "drugs", "drug-search", "generation") or self._recorded(route, query, result):
                if route == "generation":
                    etag = '"' + _generation_tag(result) + '"'
                    if etag_matches(self.headers.get("If-None-Match"), etag):
                        self._send(304, b"", "text/plain; charset=utf-8", (("ETag", etag),))
                    else:
                        self._json(200, result, headers=(("ETag", etag),))
                else:
                    self._json(200, result)
            else:
                self._error(503, "access_log_unavailable")

    def _read_json(self, limit=MAX_BODY):
        """The JSON request body, or ``_NO_BODY`` once a refusal was sent."""
        length = hc.body_length(self, limit)
        if length is None:
            return _NO_BODY
        try:
            raw = self.rfile.read(length)
            if len(raw) != length:
                raise ValueError("bad_request")
            return strict_json(raw or b"null")
        except (ValueError, RecursionError):
            self._error(400, "bad_request")
            return _NO_BODY

    def read_json(self):
        """The JSON request body, or None once a refusal was sent (a JSON null is refused by its reader)."""
        body = self._read_json()
        return None if body is _NO_BODY else {} if body is None else body

    def do_POST(self):
        found = self._route(write=True)
        if found is None:
            return
        route, _query = found
        if route in local_chat_llm_keys.ROUTES:
            return local_chat_llm_keys.handle(self, route, _query)
        if route not in REQUEST_OPS and not route.startswith("api/hc/"):
            self._send(404)
            return
        if route == "api/hc/file.upload":
            local_chat_files.upload(self, _query)
            return
        if raw := module_http.raw_post(route, getattr(self.server, "homecare_registry", None)):
            raw(self)
            return
        body = self._read_json(hc.module_json_limit(route, MAX_BODY))
        if body is _NO_BODY:
            return
        if route in REQUEST_OPS:
            REQUEST_OPS[route](self, body)
        elif route in passkeys.ROUTES or route == passkeys.ACTIVITY:
            passkeys.handle(self, route, body)
        elif route == "api/hc/enroll" and self.server.tailnet_host:
            # Pre-authentication by design: the single-use token is the authority here, so
            # no CSRF token exists yet.  Success sets the session cookie and nothing else.
            hc.enroll(self, body)
        elif route == "api/hc/install-settings":
            local_chat_install_settings.change(self, _query, body)
        elif route == "api/hc/stamp-operators":
            stamp_operators.change(self, _query, body)
        elif route == "api/hc/stamp":
            local_chat_stamps.queue(self, body)
        elif route == "api/hc/stamp-batch":
            local_chat_stamps.queue_batch(self, body)
        elif route == "api/hc/stamp-batch-cancel":
            local_chat_stamps.cancel_batch(self, body)
        elif not self._csrf_ok():
            self._send(403)
        elif route == local_chat_drafts.ROUTE:
            local_chat_drafts.handle(self, body)
        else:
            if self.server.tailnet_host and isinstance(body, dict):
                # A write naming someone other than the signed-in member is refused, not re-attributed (#452).
                if body.get("actor") is not None and body["actor"] != (self.user and self.user["staff_id"]):
                    self._error(403, "actor_mismatch")
                    return
                # Who writes is the authenticated staff member, never what the page says.
                body = {**body, "actor": self.user and self.user["staff_id"]}
                if route == "api/hc/session.signout":
                    # the token being revoked is the one this request was authenticated with,
                    # never one the page supplies — the cookie is HttpOnly for a reason
                    body["session"] = hc.session_cookie(self._cookie_header())
                    module_http.signed_out(getattr(self.server, "homecare_registry", None), self.user and self.user["staff_id"])
            hc.handle(self, "POST", route[7:], body=body)


# Codes the direct-TLS start can fail with; any other failure is recorded as https_start_failed.
HTTPS_START_CODES = frozenset({"unavailable_personal_https", "certificate_unavailable", "invalid_tunnel",
                               "tunnel_unavailable", "invalid_address", "not_tailnet"})


@contextmanager
def _install_sigterm(on_sigterm):
    """Register a graceful SIGTERM handler on the main thread and restore the prior handler on exit.

    The handler itself only writes one byte to a non-blocking pipe. A Python signal handler runs
    in the main thread between bytecodes — possibly while that very thread holds a non-reentrant
    lock, such as the condition lock inside Event.wait(). Calling Event.set() or Thread.start()
    there would wait on a lock the interrupted execution itself holds and deadlock the shutdown.
    A daemon reader performs ``on_sigterm`` in its own ordinary thread context instead."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    read_fd, write_fd = os.pipe()
    os.set_blocking(write_fd, False)

    def _handle(_signum, _frame):
        try:
            os.write(write_fd, b"\x00")
        except OSError:
            # A full pipe means the stop was already requested; a closed one means it finished.
            pass

    def _pump():
        try:
            while os.read(read_fd, 4096):
                try:
                    on_sigterm()
                except Exception:
                    # A failed translation must not kill the reader: the next signal retries.
                    pass
        except OSError:
            pass

    reader = threading.Thread(target=_pump, daemon=True)
    reader.start()
    previous = signal.signal(signal.SIGTERM, _handle)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)
        # Closing the write side ends the reader's blocking read with EOF. Joining before the
        # read side closes keeps the fd valid for the whole of the reader's lifetime.
        os.close(write_fd)
        reader.join(timeout=5)
        os.close(read_fd)


def exit_record(reason):
    """One JSON line on stderr (the agent's log) saying why the workspace stopped serving: a fixed code,
    never a login, host name, address or path."""
    print(json.dumps({"event": "local_chat_exit", "reason": reason}), file=sys.stderr, flush=True)


def resident_argv(cfg, root):
    """The arguments of the resident workspace that `mcs setup remote` saved under ``remote_access``:
    this Mac's published snapshot, all its patients and its ledger, behind its tailnet name."""
    remote = remote_access(cfg)
    if remote is None:
        raise ValueError("remote_access_not_configured")
    argv = ["--snapshot", str(Path(root) / "data" / "snapshots" / "ledger-snapshot.db"), "--all-patients",
            "--homecare-db", str(homecare_store.default_path(root)),
            "--socket", str(resident_socket_path(root)), "--tailnet-host", remote["tailnet_host"],
            "--access-log-dir", str(Path(root) / "data")]
    if not board_writable(cfg):
        argv.append("--read-only")
    else:
        argv += ["--cmd-int", str(Path(root) / "data" / "cmd_int"),
                 "--command-inbox", str(Path(root) / "data" / "cmd"),
                 "--live-ledger", str(Path(root) / "data" / "ledger.db")]
    if remote.get("viewer") == "personal":
        argv.append("--my-devices")
    for module in homecare_catalog.configured(cfg):
        argv += ["--homecare-module", module]
    return argv + (["--route-settings", remote["route_settings"]] if "route_settings" in remote else [])


def configured_modules():
    """Validate the saved occupation for a manual ledger start, including one with --homecare-module."""
    import mcs_util
    cfg = mcs_util.load_config_checked(missing_ok=True)
    if cfg is None:
        sys.exit("config.json を読めないため、有効にするモジュールが分かりません。サーバーは起動していません。")
    try:
        return homecare_catalog.configured(cfg)
    except ValueError:
        sys.exit(homecare_catalog.refusal(cfg) + "サーバーは起動していません。")


def _refuse_unfinished_return(ledger=None):
    """Exit while an interrupted rollback has the older home-care copy in place (``ledger`` None: the resident's)."""
    import update_homecare
    if update_homecare.return_unfinished(ledger):       # launchd asks the resident again until recovery is done
        if update_homecare.journal_unreadable():
            sys.exit("更新記録（data/update_state.json）を読めず、在宅の記録を戻す処理が終わったか確かめられないため、"
                     "まちそいを起動していません。自動では復旧しません。data/ の中は変えずに、管理担当者に確認してください。")
        sys.exit("元の版へ戻す処理が途中で止まっているため、まちそいを起動していません。"
                 "自動の復旧が終わると、常駐のまちそいは起動します。端末で開いたものは、もう一度起動してください。")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    https_identity = None
    resident = argv == ["--resident"]
    if resident:
        # The LaunchAgent form: every setting comes from config.json, so the agent's plist stays fixed.
        import mcs_util
        _refuse_unfinished_return()
        cfg = mcs_util.load_config_checked()
        try:
            argv = resident_argv(cfg or {}, mcs_util.HOME)
            https_identity = remote_access(cfg).get("https_identity")
        except ValueError as exc:
            if str(exc) == "remote_access_not_configured":
                sys.exit("remote_access が未設定です。先に mcs setup remote を実行してください。サーバーは起動していません。")
            sys.exit(homecare_catalog.refusal(cfg) + "サーバーは起動していません。")
    parser = JapaneseArgumentParser(description=__doc__,
                                    epilog="--resident は mcs setup remote で保存した設定で常駐起動します。")
    parser.add_argument("--snapshot", type=Path, required=True,
                        help="公開済みの ledger-snapshot.db を指定します。原本の台帳は指定できません")
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--project", type=int, action="append", help="閲覧を許可する患者のプロジェクトIDを指定します。複数指定できます")
    scope.add_argument("--all-patients", action="store_true", help="指定したスナップショットの全患者の閲覧を許可します")
    parser.add_argument("--port", type=int, default=0, help="このMac内で接続するポート番号。省略時は空きポートを選びます")
    parser.add_argument("--homecare-db", type=Path,
                        help="訪問記録を読み書きする専用の台帳（初回利用時に作成）")
    parser.add_argument("--read-only", action="store_true",
                        help="職員の認証とサインアウトだけを許可し、公開済みのMCS情報を閲覧専用で開きます")
    parser.add_argument("--my-devices", action="store_true",
                        help="このMacと同じTailscaleアカウントで閲覧します。通常は --read-only が必要です。"
                             "Tailscale専用HTTPSでの常駐時は、管理者が承認した個人端末や共用PCでも編集できます")
    fixed_modules = homecare_catalog.configured(None)
    parser.add_argument("--homecare-module", action="append",
                        help="初期設定と同じ職種だけを同じ順序で指定できます。起動時に職種は変更できません")
    parser.add_argument("--route-settings", type=Path,
                        help="端末内での訪問ルート計算に使う非公開のJSONファイル（権限600）")
    parser.add_argument("--socket", type=Path,
                        help="--tailnet-host 用の非公開のUnixソケット。転送は管理者権限で動くTailscaleからだけ受け付けます")
    parser.add_argument("--tailnet-host", metavar="NAME.ts.net",
                        help="Tailscale Serveで使う端末のDNS名。職員認証には --homecare-db、--socket、--access-log-dir が必要です")
    parser.add_argument("--access-log-dir", type=Path,
                        help="患者ごとの閲覧者を記録する事業所のデータフォルダ。配下の access_log/ を mcs_compliance.py で確認できます")
    parser.add_argument("--cmd-int", type=Path,
                        help="まちそいのスタンプ操作を受け付けるフォルダ（data/cmd_int）を明示します")
    parser.add_argument("--command-inbox", type=Path,
                        help="まちそいからの依頼を受け付けるフォルダ（data/cmd）を明示します")
    parser.add_argument("--live-ledger", type=Path,
                        help="依頼の処理結果を確認する原本の ledger.db を明示します。読み取り専用です")
    args = parser.parse_args(argv)
    # resident_argv already validated the saved configuration. A viewer without a ledger does not need it.
    if resident:
        modules = tuple(args.homecare_module or ())
    elif args.homecare_db:
        modules = configured_modules()
    else:
        modules = fixed_modules
    if args.homecare_module and tuple(args.homecare_module) != modules:
        parser.guidance_error("--homecare-module は初期設定と同じ職種だけを同じ順序で指定してください。")
    if args.read_only and (not args.tailnet_host or args.cmd_int or args.command_inbox
                           or args.live_ledger or args.route_settings):
        parser.guidance_error("--read-only には --tailnet-host が必要です。操作受付、原本の台帳、訪問ルートは指定できません。")
    viewer_login = None
    if args.my_devices:
        if not args.read_only and not https_identity:
            parser.guidance_error("--my-devices には --read-only が必要です。Tailscale専用HTTPSのまちそいは例外です。")
        from remote_access_setup import device_login
        viewer_login = device_login(args.tailnet_host)
        if viewer_login is None:
            record_startup_refusal(args.access_log_dir, "tailscale_unconfirmed")
            parser.exit(2, "このMacのTailscaleアカウントを確認できません。画面は起動していません。\n")
    if args.tailnet_host and (not args.homecare_db or args.socket is None
                              or not TAILNET_HOST.match(args.tailnet_host) or not args.access_log_dir):
        parser.guidance_error("--tailnet-host に *.ts.net の端末名を指定し、--homecare-db、--socket、--access-log-dir を併用してください。")
    if (args.access_log_dir or args.socket or args.cmd_int or args.command_inbox or args.live_ledger) and not args.tailnet_host:
        parser.guidance_error("--access-log-dir、--socket、--cmd-int、--command-inbox、--live-ledger には --tailnet-host が必要です。")
    if args.project and any(pid <= 0 for pid in args.project) or not 0 <= args.port <= 65535:
        parser.guidance_error("プロジェクトIDは1以上の整数、ポート番号は0〜65535で指定してください。")
    snapshot_ready = True
    first_day = False
    try:
        view = View(args.snapshot)
        view.close()
    except (ValueError, OSError, sqlite3.Error):
        first_day = hc.snapshot_unpublished(args.snapshot)
        if not args.tailnet_host:
            if first_day:
                parser.exit(
                    2,
                    "初回収集のスナップショットがまだ作成されていません。"
                    "収集完了後に起動するか、Tailscale固定URL（mcs setup accounts --local-staff）の"
                    "常駐まちそいを使ってください。"
                    "公開済みのスナップショットを開けないため、サーバーは起動していません。\n",
                )
            parser.exit(2, "公開済みのスナップショットを開けないため、サーバーは起動していません。\n")
        # Resident enrollment and the staff register do not depend on the first
        # collection snapshot. Every MCS read still fails closed with 503 until
        # the published snapshot exists, while home-care enrollment can finish.
        snapshot_ready = False
    if args.route_settings and not args.homecare_db:
        parser.guidance_error("--route-settings には --homecare-db が必要です。")
    try:
        routes = None if args.route_settings is None else homecare_route.RouteSettings(args.route_settings)
    except (OSError, ValueError, SystemExit):
        routes = None
        print("訪問ルートの設定を確認できません。移動時間は手入力してください。", file=sys.stderr)
    if routes is not None and not routes.local:
        print("外部サービス用の設定は無効です。端末内計算用の設定を別に作成してください。", file=sys.stderr)
    if args.homecare_db:
        _refuse_unfinished_return(args.homecare_db)     # last, right before the ledger is opened and migrated
    try:
        server = ChatServer(args.snapshot, args.project, args.port, homecare=args.homecare_db,
                            modules=modules if args.homecare_db else None, route_settings=routes,
                            tailnet_host=args.tailnet_host, access_log_dir=args.access_log_dir,
                            socket_path=args.socket, cmd_int=args.cmd_int,
                            command_inbox=args.command_inbox, live_ledger=args.live_ledger,
                            read_only=args.read_only, viewer_login=viewer_login, https_identity=https_identity)
    except ValueError:
        record_startup_refusal(args.access_log_dir, "server_settings_invalid")
        parser.exit(2, "まちそいを起動できません。ソケットの場所とアクセス権、接続設定を確認してください。\n")
    except (OSError, sqlite3.Error, RuntimeError):
        record_startup_refusal(args.access_log_dir, "homecare_ledger_unavailable")
        parser.exit(2, "訪問台帳を開けないため、サーバーは起動していません。\n")
    with server:
        if server.https_identity:
            import tailnet_https
            from remote_access_setup import tailscale_cli
            stop_event = threading.Event()
            sigterm = threading.Event()

            def _stop_https():
                sigterm.set()
                stop_event.set()

            try:
                server.start_service_thread()
                try:
                    with _install_sigterm(_stop_https):
                        reason = tailnet_https.serve(server, tailscale_cli(), ChatHandler, stop_event=stop_event)
                finally:
                    server.stop_service_thread()
            except (OSError, ValueError, RuntimeError) as exc:
                exit_record(str(exc) if isinstance(exc, ValueError) and str(exc) in HTTPS_START_CODES
                            else "https_start_failed")
                parser.exit(2, "Tailscale専用のHTTPS画面を開始できません。Tailscaleの接続と証明書を確認してください。\n")
            except KeyboardInterrupt:
                exit_record("interrupted")
                return
            # The listeners closed: launchd starts the agent again and re-resolves the pinned identity.
            exit_record(reason or ("sigterm" if sigterm.is_set() else "https_stopped"))
            return
        if server.tailnet_host:
            print("常駐モードです。自分の tailnet にだけ公開するには次のコマンドを使ってください。Funnel は使わないでください。", flush=True)
            if first_day:
                print("初回収集のsnapshotができるまでMCSの閲覧APIは503を返しますが、職員登録は進められます。", flush=True)
            elif not snapshot_ready:
                print("公開済みのスナップショットを開けないため、MCSの閲覧APIは503を返します。"
                      "スナップショットの再公開・更新を確認してください。職員登録と在宅台帳は使えます。", flush=True)
            print(f"  tailscale serve --bg unix:{server.socket_path}", flush=True)
            print(f"職員は登録リンク（mcs setup remote-enroll）で {server.url} へ登録してください。"
                  "セッションを持つ職員だけが使えます。", flush=True)
        else:
            print("この Mac で次の専用 URL を開いてください（localhost ではなく 127.0.0.1 の URL をそのまま開いてください）。"
                  "この URL は共有しないでください。", flush=True)
            print(server.url, flush=True)
        shutting_down = threading.Event()

        def _stop_server():
            if not shutting_down.is_set():
                shutting_down.set()
                # server.shutdown() waits for serve_forever() and must not run inside the signal handler thread.
                threading.Thread(target=server.shutdown, daemon=True).start()

        if not server.tailnet_host:
            def _idle_exit(code):
                exit_record(code)
                print("スナップショットが30分以上見つからず操作もなかったため、端末内まちそいを終了します。", flush=True)
                _stop_server()

            server._on_idle_exit = _idle_exit

        try:
            with _install_sigterm(_stop_server):
                server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()

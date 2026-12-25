"""管理者がケアボードのスタンプ操作者だけを確認し、職員ごとに変更する。"""
from contextlib import closing
from pathlib import Path
import sqlite3

import homecare_devices
import homecare_sessions
import homecare_store
import local_chat_homecare as hc
import mcs_account
import mcs_requests
import mcs_util
import settings_ops
import stamp_contract
import stamp_operator_settings
from local_chat_requests import staff_actor

_FIELDS = {"staff_id", "allowed", "version", "command_id", "reason", "confirm_human"}
_UNAVAILABLE = (OSError, sqlite3.Error, RuntimeError, ValueError, RecursionError, mcs_util.ProviderSettingsUnreadable)


def _admin(handler):
    server = handler.server
    return (server.tailnet_host and server.homecare is not None and server.allowed is None
            and not server.read_only and handler.user and handler.user.get("admin"))


def _site_db(server):
    return Path(server.homecare).resolve() == homecare_store.default_path(mcs_util.HOME).resolve()


def _current_admin(handler, db):
    header = handler._cookie_header()
    cookie = hc.session_cookie(header)
    peer = handler.verified_peer
    if not cookie:
        return False
    if peer and homecare_devices.policy(db, peer).shared and not hc._shared_unlocked(header, cookie):
        return False
    user = homecare_sessions.resolve(db, cookie, peer.login if peer else handler.login, peer=peer)
    return user and user.get("admin") and user["staff_id"] == handler.user["staff_id"]


def _state(db):
    state, cfg, meta = settings_ops.read_current()
    approval = settings_ops.approval_hash(state, cfg, meta)
    options = cfg.get("stamps", {})
    if stamp_contract.config_error(options):
        raise ValueError("settings_invalid")
    actors = stamp_contract.operator_set(options)
    rows = [{"staff_id": sid, "name": name, "active": bool(active), "allowed": f"homecare:{sid}" in actors}
            for sid, name, active in db.execute("SELECT staff_id, name, active FROM staff ORDER BY staff_id")
            if active or f"homecare:{sid}" in actors]
    return cfg, approval, {"operators": rows, "version": mcs_util.payload_hash([approval, rows]),
                           "enabled": options.get("enabled", True),
                           "registration_full": len(actors) >= stamp_contract.OPERATORS_MAX,
                           "account_configured": mcs_account.account_user_id(cfg) is not None}


def read(handler, query):
    if not _admin(handler):
        return handler._error(403, "forbidden")
    if query:
        return handler._error(400, "bad_request")
    if not handler._audit("view", "stamp_operators", outcome="ok"):
        return handler._error(503, "access_log_unavailable")
    try:
        if not _site_db(handler.server):
            return handler._error(403, "forbidden")
        with closing(homecare_store.connect_readonly(handler.server.homecare)) as db:
            _, _, view = _state(db)
    except _UNAVAILABLE:
        return handler._error(503, "settings_unavailable")
    handler._json(200, view)


def _valid(body):
    return (isinstance(body, dict) and body.keys() == _FIELDS and body["confirm_human"] is True
            and type(body["allowed"]) is bool and mcs_util.positive(body["staff_id"])
            and mcs_util.valid_uuid(body["command_id"]) and mcs_util.valid_hash(body["version"])
            and mcs_util.valid_text(body["reason"], settings_ops.REASON_MAX))


def _checked_command(handler, body, db):
    """The validated settings command of one operator change, or its fixed ``(status, code)`` error.

    The checks run inside the staff write transaction so a session refresh joins it. The command
    itself is applied later by the command drain, which re-checks ``expected_config_hash`` then —
    every other human-confirmed change of this workspace takes the same queue, so the save never
    depends on how long the writer lock stays busy."""
    if not _current_admin(handler, db):
        return 403, "forbidden"
    cfg, approval, view = _state(db)
    row = next((r for r in view["operators"] if r["staff_id"] == body["staff_id"]), None)
    if (view["version"] != body["version"] or not row or row["allowed"] == body["allowed"]
            or (body["allowed"] and not row["active"])):
        return 409, "settings_changed"
    try:
        changes = stamp_operator_settings.changes_for(cfg, body["staff_id"], body["allowed"])
    except ValueError as error:
        if str(error) == "stamp_operator_limit":
            return 400, "stamp_operator_limit"
        return 400, "settings_invalid"
    req = {"version": 1, "cmd": settings_ops.CMD, "command_id": body["command_id"],
           "actor": staff_actor(handler), "human_confirmed": True, "reason": body["reason"].strip(),
           "expected_config_hash": approval, "changes": changes}
    if mcs_requests.validate(req):
        return 400, "settings_invalid"
    return req


def change(handler, query, body):
    if not _admin(handler) or not handler._csrf_ok():
        return handler._error(403, "forbidden")
    if query or not _valid(body):
        return handler._error(400, "bad_request")
    if not handler._audit("stamp", "stamp_operators", outcome="submit"):
        return handler._error(503, "access_log_unavailable")
    try:
        if not _site_db(handler.server):
            return handler._error(403, "forbidden")
        with closing(homecare_store.connect(handler.server.homecare,
                                            handler.server.homecare_registry.modules)) as db:
            with homecare_store.transaction(db):
                result = _checked_command(handler, body, db)
    except _UNAVAILABLE:
        return handler._error(503, "settings_unavailable")
    if isinstance(result, tuple):
        return handler._error(*result)
    if getattr(handler.server, "command_inbox", None) is None:
        return handler._error(503, "settings_unavailable")
    try:
        receipt = mcs_requests.enqueue(result, str(handler.server.command_inbox))
    except (OSError, ValueError):
        handler._audit("stamp", "stamp_operators", outcome="enqueue_failed")
        return handler._error(503, "enqueue_failed")
    handler._json(200, {"outcome": receipt["outcome"], "command_id": result["command_id"],
                        "payload_hash": receipt["payload_hash"]})

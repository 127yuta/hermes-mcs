"""常駐のまちそいで、管理者が確認した運用設定の変更を受け付ける。"""
from contextlib import closing
import sqlite3

import config_edit
import homecare_catalog
import homecare_store
import install_dictionary
import install_settings
import local_chat_admin as admin
from local_chat_requests import staff_actor
import mcs_config
import mcs_requests
import mcs_runtime
import mcs_util
import settings_ops

_FIELDS = {"section", "changes", "version", "command_id", "reason", "confirm_human"}
_UNAVAILABLE = (OSError, sqlite3.Error, RuntimeError, ValueError, TypeError, RecursionError)


class _Refused(Exception):
    """Only fixed status codes and error names may leave this endpoint."""


def _valid(body):
    return (isinstance(body, dict) and body.keys() == _FIELDS and body["confirm_human"] is True
            and mcs_util.valid_text(body["section"], 64) and isinstance(body["changes"], dict)
            and mcs_util.valid_uuid(body["command_id"]) and mcs_util.valid_hash(body["version"])
            and mcs_util.valid_text(body["reason"], settings_ops.REASON_MAX))


def _review(handler, db, expected=None):
    if not admin.current(handler, db):
        raise _Refused(403, "forbidden")
    state, cfg, meta = settings_ops.read_current()
    approval = settings_ops.approval_hash(state, cfg, meta)
    # A new sign-in cannot approve the previous tab's review, even for the same member.
    version = mcs_util.payload_hash([approval, staff_actor(handler), handler._csrf_token()])
    if expected is not None and version != expected:
        raise _Refused(409, "settings_changed")
    return state, cfg, meta, approval, version


def read(handler, query):
    if not admin.allowed(handler):
        return handler._error(403, "forbidden")
    if query not in ("", "section=dictionary"):
        return handler._error(400, "bad_request")
    if not handler._audit("view", "install_settings", outcome="ok"):
        return handler._error(503, "access_log_unavailable")
    try:
        if not admin.site_db(handler.server):
            return handler._error(403, "forbidden")
        with closing(homecare_store.connect(handler.server.homecare, (), existing_only=True, migrate=False)) as db:
            with homecare_store.transaction(db):
                _, cfg, _, _, version = _review(handler, db)
        homecare_catalog.configured(cfg)
        if query:
            view = {"dictionary": install_dictionary.view(cfg)}
        else:
            # Historical modules and the current operator do not determine the installation type.
            module = homecare_catalog.installation_module()
            if module is None:
                return handler._error(503, "settings_unavailable")
            view = {"sections": install_settings.sections(cfg), "tenant_label": module.label}
        if not query and mcs_runtime.standalone(cfg):
            view["restart_notice"] = ("MCS単独の構成では、設定ファイルの変更を検知すると収集と通知が一時停止します。"
                                      "標準構成では配信元のMacが自動で起動し直します。")
    except _Refused as error:
        return handler._error(*error.args)
    except _UNAVAILABLE:
        return handler._error(503, "settings_unavailable")
    handler._json(200, {"version": version, **view})


def _dictionary_changes(handler, body, db):
    with homecare_store.transaction(db):
        _, cfg, _, _, _ = _review(handler, db, body["version"])
    # Conversion can take time. Release the staff lock so a sign-out or revocation can proceed.
    try:
        return install_dictionary.changes_for(cfg, body["changes"], staff_actor(handler))
    except RuntimeError as error:
        if str(error) == "settings_changed":
            raise _Refused(409, "settings_changed") from None
        raise
    except ValueError:
        raise _Refused(400, "settings_invalid") from None


def _command(handler, body, db, changes):
    state, cfg, meta, approval, _ = _review(handler, db, body["version"])
    try:
        if body["section"] != "dictionary":
            try:
                changes = install_settings.changes_for(cfg, body["section"], body["changes"])
            except ValueError as error:
                if str(error) in ("settings_ocr_not_configured", "settings_notification_not_configured",
                                  "settings_cooldown_required"):
                    raise _Refused(400, str(error)) from None
                raise
        if not changes:
            raise _Refused(409, "settings_changed")
        req = {"version": 1, "cmd": settings_ops.CMD, "command_id": body["command_id"],
               "actor": staff_actor(handler), "human_confirmed": True, "reason": body["reason"].strip(),
               "expected_config_hash": approval, "changes": changes}
        if mcs_requests.validate(req):
            raise _Refused(400, "settings_invalid")
        after, trial = settings_ops.validated_state_and_view(cfg, changes, meta)
        if config_edit.tenant_problem(cfg, trial) or mcs_config.validate_config(trial)[0]:
            raise _Refused(400, "settings_invalid")
        if settings_ops.state_hash(state) == settings_ops.state_hash(after):
            raise _Refused(409, "settings_changed")
        return req
    except ValueError:
        raise _Refused(400, "settings_invalid") from None


def _submit(handler, body, db):
    changes = _dictionary_changes(handler, body, db) if body["section"] == "dictionary" else None
    with homecare_store.transaction(db):
        req = _command(handler, body, db, changes)

    def authorized():
        # The queue can be busy. Never wait for it with the staff write lock held.
        with homecare_store.transaction(db):
            return (admin.allowed(handler) and admin.site_db(handler.server) and handler._csrf_ok()
                    and admin.current(handler, db))

    try:
        return mcs_requests.enqueue(req, str(handler.server.command_inbox), authorized=authorized)
    except (OSError, ValueError) as error:
        if str(error) == "command_scope_changed":
            raise _Refused(403, "forbidden") from None
        handler._audit("command", "install_settings", outcome="enqueue_failed")
        raise _Refused(503, "enqueue_failed") from None


def change(handler, query, body):
    if not admin.allowed(handler) or not handler._csrf_ok():
        return handler._error(403, "forbidden")
    if query or not _valid(body):
        return handler._error(400, "bad_request")
    if not handler._audit("command", "install_settings", outcome="submit"):
        return handler._error(503, "access_log_unavailable")
    try:
        if not admin.site_db(handler.server):
            return handler._error(403, "forbidden")
        if getattr(handler.server, "command_inbox", None) is None:
            return handler._error(503, "settings_unavailable")
        with closing(homecare_store.connect(handler.server.homecare, (), existing_only=True, migrate=False)) as db:
            receipt = _submit(handler, body, db)
    except _Refused as error:
        return handler._error(*error.args)
    except _UNAVAILABLE:
        return handler._error(503, "settings_unavailable")
    handler._json(200, {"outcome": receipt["outcome"], "command_id": body["command_id"],
                        "payload_hash": receipt["payload_hash"]})

"""開発者の画面（/developer）からの更新: 影響の表示・今すぐ/翌朝の承認・取消し・直前の更新を元に戻す承認。承認は既存の受付へ登録するだけで、ここでは更新しない。"""
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
import os
import re
import shutil
import sqlite3
import time
from urllib.parse import parse_qs, urlsplit
import uuid

import homecare_audio_retention
import homecare_store
import local_backup
import local_chat_notifications
import local_chat_requests
import mcs_requests
import mcs_util
import request_build
import update_developers
import update_journal
import update_offer
import update_policy
import update_reservation
from postinstall_watch import REPOSITORY_URL

READ = "api/developer/update"
_JST = timezone(timedelta(hours=9))
_CLOSED = ("commands_unavailable", "state_unreadable", "reserved", "in_progress", "update_off")
_IMPACT = ("schema_bump", "restarts", "rollback", "recovery_tool_changed", "blockers", "reinstall")
_AGREED = re.compile(r"導入先の了承: (.+)（(\d{4}-\d{2}-\d{2})）")
_CANCEL_TRIES = 50                          # refusals to pass; beyond it the last refusal is answered again
_UNDOABLE = ("program", "homecare")         # what this page can undo; the rest needs a person at the Mac


def _actor(handler):
    return f"tailscale:{handler.login}"


def _size(path) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def _storage(server, data_dir) -> dict:
    """The free space, and what the updater's own check asks for plus the home-care copy."""
    return {"free_bytes": shutil.disk_usage(data_dir).free,
            "need_bytes": local_backup.update_need_bytes(server.live_ledger) + _size(server.homecare)}


def _closed(handler, state, reservation) -> str | None:
    """Why neither an update nor its undo can be approved here now, or None."""
    inbox = handler.server.command_inbox
    if inbox is None or not inbox.is_dir():
        return "commands_unavailable"
    if state.get("_corrupt"):
        return "state_unreadable"
    if reservation is not None and reservation["status"] in update_reservation.UNFINISHED:
        return "reserved"
    if state.get("applying") or state.get("stages"):
        return "in_progress"
    if update_policy.update_mode(update_developers.require_approval_config()) == "off":
        return "update_off"
    return None


def _blocked(offer, storage) -> str | None:
    """Why the offered update cannot be approved, or None. The updater repeats every check itself."""
    if offer["state"] != "available":
        return "offer_" + offer["state"]
    if offer["impact"]["reinstall"]:
        return "reinstall"
    if offer["impact"]["blockers"] or offer["impact"]["route"] != "apply":
        return "blockers"
    return "insufficient_disk" if storage["free_bytes"] < storage["need_bytes"] else None


def _situation(handler) -> dict:
    """What the page shows and every write re-reads. Raises OSError, ValueError or sqlite3.Error."""
    server = handler.server
    data_dir = local_chat_notifications._data_dir(server)
    if data_dir is None or server.live_ledger is None:
        raise OSError("update_unavailable")
    offer = update_offer.read(data_dir, os.path.dirname(os.path.abspath(data_dir)))
    state = update_journal.load_state(os.path.join(data_dir, "update_state.json"))
    reservation = update_reservation.read(server.live_ledger, state)
    storage, closed = _storage(server, data_dir), _closed(handler, state, reservation)
    pair = None if closed else update_reservation.undone_from(state)
    if offer["state"] == "available":    # the saved check does not know of a rollback made after it
        offer = {**offer, "rolled_back": offer["rolled_back"] or update_reservation.went_back(state, offer["target"]["tag"])}
    return {"offer": offer, "reservation": reservation, "storage": storage,
            "blocked": closed or _blocked(offer, storage), "undo": pair and _undo(server, data_dir, pair)}


def _undo(server, data_dir, pair) -> dict | None:
    """The last update when it may be undone, with what that needs; None when nothing current was written."""
    checkout = os.path.dirname(os.path.abspath(data_dir))
    undo = update_offer.read_undo(data_dir, checkout, pair)
    if undo is None or undo["reach"] not in _UNDOABLE:
        return undo
    if server.homecare and os.path.realpath(server.homecare) != os.path.realpath(homecare_store.default_path(checkout)):
        return {**undo, "reach": "unverified"}  # the checks read only the standard home-care ledger
    if undo.get("audio_retention") is not True:
        blocked = homecare_audio_retention.legacy_rollback_blocker(data_dir)
        if blocked:
            return {**undo, "reach": "none", "reason": blocked}
    if undo["reach"] == "homecare":
        if update_offer.recovery_tool_outdated(checkout):       # asked now: reinstalling it is the remedy
            return {**undo, "reach": "none", "reason": "recovery_tool_outdated"}
        try:                            # counted now: people keep working until it starts
            return {**undo, "lost": local_backup.homecare_entries_since(undo["homecare_copy"], str(server.homecare))}
        except (OSError, sqlite3.Error):
            return {**undo, "reach": "unverified"}
    return undo


def _public(situation) -> dict:
    offer, reservation = situation["offer"], situation["reservation"]
    answer = {**situation, "offer": {"state": offer["state"], "checked_at": offer.get("checked_at")}}
    if offer["state"] == "available":
        tag = offer["target"]["tag"]
        answer["offer"].update(tag=tag, versions=offer["versions"], rolled_back=offer["rolled_back"],
                               url=f"{REPOSITORY_URL}/releases/tag/{tag}",
                               impact={key: offer["impact"].get(key) for key in _IMPACT})
    if situation["undo"]:
        answer["undo"] = {key: situation["undo"][key] for key in ("tag", "to_name", "reach", "reason", "gate")}
        answer["undo"]["lost"] = situation["undo"].get("lost")
    if reservation is not None:
        answer["reservation"] = {key: reservation[key] for key in (
            "command_id", "status", "detail", "at", "tag", "undo", "start", "not_before", "not_after", "reason", "actor")}
    return answer


def read(handler, csrf):
    """The offer, its impact, the current approval and, when asked, one command's receipt."""
    query = parse_qs(urlsplit(handler.path).query)
    if set(query) - {"command_id", "payload_hash"}:
        handler._error(400, "bad_request")
        return
    try:
        answer = _public(_situation(handler))
        # Only release text may be reused. Authorization, current reservations,
        # storage, undo impact, CSRF and any receipt are read on every request.
        offer = answer["offer"]
        if offer.get("versions"):
            revision = mcs_util.payload_hash([offer["tag"], offer["versions"]])
            offer["notes_revision"] = revision
            if handler.headers.get_all("X-MCS-Release-Notes") == [revision]:
                del offer["versions"]
                offer["notes_unchanged"] = True
    except (OSError, ValueError, sqlite3.Error):
        handler._error(503, "status_unavailable")
        return
    if query:
        found = request_build.lookup_command_receipt(
            handler.server.live_ledger, *(query.get(key, [""])[0] for key in ("command_id", "payload_hash")))
        answer["receipt"] = {key: found.get(key) for key in ("outcome", "error")}
    # The board restarts during an update and signs with a new key afterwards. Never compressed: see _status.
    handler._json(200, {**answer, "csrf": csrf}, compress=False)


def _agreement(body, now) -> str:
    """The approval's reason: who at the installed site agreed, and when. Raises ValueError with a fixed code."""
    who, day = body.get("agreed_with"), body.get("agreed_on")
    if not isinstance(who, str) or not who.strip() or len(who) > 60 or not who.isprintable():
        raise ValueError("agreed_with_required")
    try:
        agreed = date.fromisoformat(day) if isinstance(day, str) else None
    except ValueError:
        agreed = None
    if agreed is None or not timedelta(0) <= datetime.fromtimestamp(now, _JST).date() - agreed <= timedelta(days=90):
        raise ValueError("agreed_on_required")
    return f"導入先の了承: {who.strip()}（{agreed.isoformat()}）"


def _agreed(reason, now) -> bool:
    """Whether an update's reason is one the preview would have written."""
    found = _AGREED.fullmatch(reason) if isinstance(reason, str) else None
    try:
        return found is not None and _agreement({"agreed_with": found[1], "agreed_on": found[2]}, now) == reason
    except ValueError:
        return False


def _payload(handler, command, fields) -> dict:
    payload = {**request_build.command_base(_actor(handler), {}, None, command), **fields}
    error = mcs_requests.validate(payload)
    if error:
        raise ValueError(error)
    return payload


def _refused(handler, *, undo=False) -> dict | None:
    """The situation when the update (or its undo) can be approved; otherwise None after answering why not."""
    try:
        situation = _situation(handler)
    except (OSError, ValueError, sqlite3.Error):
        handler._error(503, "status_unavailable")
        return None
    why = situation["blocked"]
    if undo and situation["undo"]:
        why = None if situation["undo"]["reach"] in _UNDOABLE else "undo_needs_terminal"
    elif undo:
        why = why if why in _CLOSED else "undo_not_available"
    if why:
        handler._error(409, why)
        return None
    return situation


def preview(handler, body):
    """Fix one approval: the shown version, both commits, the window and the site's agreement."""
    if not isinstance(body, dict) or set(body) != {"tag", "start", "agreed_with", "agreed_on"} \
            or body["start"] not in (update_reservation.NOW, update_reservation.MORNING):
        handler._error(400, "bad_request")
        return
    situation = _refused(handler)
    if situation is None:
        return
    offer, now = situation["offer"], time.time()
    if body["tag"] != offer["target"]["tag"]:
        handler._error(409, "offer_changed")
        return
    begin, end = update_reservation.window(body["start"], now)
    try:
        payload = _payload(handler, update_reservation.SCHEDULE, {
            "tag": offer["target"]["tag"], "target_sha": offer["target"]["sha"], "base_sha": offer["current"]["sha"],
            "start": body["start"], "not_before": begin, "not_after": end, "reason": _agreement(body, now)})
    except ValueError as error:
        handler._error(400, local_chat_requests.fixed_code(error))
        return
    _shown(handler, payload)


def _shown(handler, payload, **shown):
    if not handler._audit("view", "update_preview", outcome="ok"):
        handler._error(503, "access_log_unavailable")
        return
    handler._json(200, {"payload": payload, "payload_hash": mcs_util.payload_hash(payload), **shown})


def undo_preview(handler, body):
    """Fix one undo: the installed version, the one before it and why. It starts at once or not at all."""
    if not isinstance(body, dict) or set(body) != {"tag", "reason", "understood", "loss_understood"} or not isinstance(body["reason"], str):
        handler._error(400, "bad_request")
        return
    reason = body["reason"].strip()
    if not reason or len(reason) > 200 or not reason.isprintable():
        handler._error(400, "undo_reason_required")
        return
    if body["understood"] is not True:
        handler._error(400, "undo_not_understood")
        return
    situation = _refused(handler, undo=True)
    if situation is None:
        return
    undo = situation["undo"]
    if body["tag"] != undo["tag"]:
        handler._error(409, "undo_not_available")
        return
    loses = undo["reach"] == "homecare"
    if loses and body["loss_understood"] is not True:
        handler._error(400, "undo_loss_not_understood")
        return
    begin, end = update_reservation.window(update_reservation.NOW, time.time())
    try:
        payload = _payload(handler, update_reservation.UNDO, {
            "tag": undo["tag"], "target_sha": undo["to"], "base_sha": undo["from"],
            "start": update_reservation.NOW, "not_before": begin, "not_after": end, "reason": reason,
            **({"homecare_loss": True} if loses else {})})
    except ValueError as error:
        handler._error(400, local_chat_requests.fixed_code(error))
        return
    _shown(handler, payload, **({"lost": undo["lost"]} if loses else {}))


def _enqueue(handler, payload):
    """Record the operation first, then queue it: an operation that cannot be recorded is never queued."""
    if not handler._audit("command", payload["cmd"], outcome="submit"):
        handler._error(503, "access_log_unavailable")
        return
    try:
        receipt = mcs_requests.enqueue(payload, str(handler.server.command_inbox))
    except (OSError, ValueError):
        handler._audit("command", payload["cmd"], outcome="enqueue_failed")
        handler._error(503, "enqueue_failed")
        return
    handler._json(200, {"receipt": receipt})


def _receipts(handler):
    """The intake's receipts, read-only. Raises OSError, sqlite3.Error or AttributeError when unreadable."""
    return closing(sqlite3.connect(f"{handler.server.live_ledger.resolve().as_uri()}?mode=ro", uri=True, timeout=2))


def _outcome(db, command_id) -> str | None:
    """How the intake answered this command, or None before it did."""
    row = db.execute("SELECT outcome FROM command_receipts WHERE command_id=?", (command_id,)).fetchone()
    return row and row[0]


def _cancel_id(handler, reservation_id) -> str:
    """One id per operator and approval, so two presses are one command; the next one once the intake refused it."""
    command_id = uuid.uuid5(uuid.UUID(reservation_id), _actor(handler))
    with _receipts(handler) as db:
        for _refusal in range(_CANCEL_TRIES):
            if _outcome(db, str(command_id)) != "rejected":
                break
            command_id = uuid.uuid5(command_id, _actor(handler))
    return str(command_id)


def confirm(handler, body):
    """Queue the unchanged preview once. The same command sent twice is one receipt."""
    error = local_chat_requests.signed_command_error(
        handler, body, (update_reservation.SCHEDULE, update_reservation.UNDO), actor=_actor(handler))
    if error is None and mcs_requests.validate(body["payload"]):
        error = "invalid_command"
    if error is None and body["payload"]["cmd"] == update_reservation.SCHEDULE \
            and not _agreed(body["payload"]["reason"], time.time()):
        error = "agreed_with_required"
    if error is not None:
        handler._error(400, error)
        return
    payload = body["payload"]
    try:
        with _receipts(handler) as db:
            repeated = _outcome(db, payload["command_id"])
    except (OSError, sqlite3.Error, AttributeError):
        handler._error(503, "status_unavailable")
        return
    if repeated:                                # the first press was taken in already: answer it again
        handler._json(200, {"receipt": {"command_id": payload["command_id"],
                                        "payload_hash": body["payload_hash"], "outcome": "queued"}})
        return
    undoing = payload["cmd"] == update_reservation.UNDO
    situation = _refused(handler, undo=undoing)
    if situation is None:
        return
    offer, undo, now = situation["offer"], situation["undo"], time.time()
    shown = (undo["tag"], undo["to"], undo["from"]) if undoing else (
        offer["target"]["tag"], offer["target"]["sha"], offer["current"]["sha"])
    if (payload["tag"], payload["target_sha"], payload["base_sha"]) != shown \
            or undoing and (undo["reach"] == "homecare") is not payload.get("homecare_loss", False):
        handler._error(409, "undo_not_available" if undoing else "offer_changed")
    elif now > (payload["not_after"] if payload["start"] == update_reservation.NOW else payload["not_before"]):
        handler._error(409, "reservation_window_passed")
    else:
        _enqueue(handler, payload)


def cancel(handler, body):
    """Queue the cancellation of the approval on screen; pressing twice sends the same command until it is refused."""
    if not isinstance(body, dict) or set(body) != {"reservation_id"} or not mcs_util.valid_uuid(body["reservation_id"]):
        handler._error(400, "bad_request")
        return
    try:
        situation = _situation(handler)
    except (OSError, ValueError, sqlite3.Error):
        handler._error(503, "status_unavailable")
        return
    held = situation["reservation"]
    if situation["blocked"] == "commands_unavailable":
        handler._error(409, "commands_unavailable")
    elif held is None or held["command_id"] != body["reservation_id"] \
            or held["status"] not in update_reservation.UNFINISHED:
        handler._error(409, "reservation_not_found")
    elif held["status"] == "running":
        handler._error(409, "update_already_started")
    else:
        try:
            command_id = _cancel_id(handler, held["command_id"])
        except (OSError, sqlite3.Error, AttributeError):
            handler._error(503, "status_unavailable")
            return
        payload = _payload(handler, update_reservation.CANCEL, {
            "reservation_id": held["command_id"], "reason": "ケアボードで取り消し"})
        payload["command_id"] = command_id
        _enqueue(handler, payload)


WRITES = {"api/developer/update/preview": preview, "api/developer/update/confirm": confirm,
          "api/developer/update/cancel": cancel, "api/developer/update/undo": undo_preview}

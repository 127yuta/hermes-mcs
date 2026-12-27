"""まちそいの1日締め操作と締め履歴を、原本DBの記録から提供する。"""
import json
import sqlite3
from urllib.parse import parse_qs
import time
import uuid
from datetime import datetime, timedelta

import closing_view
import homecare_team_view
import local_chat_homecare
import local_chat_rounds
import mcs_requests
import patient_channels
from local_chat_requests import _gate, signed_command_error, staff_actor
from mcs_util import payload_hash


def _scope(handler):
    return None if handler.server.allowed is None else sorted(handler.server.allowed)


def _live(handler):
    return local_chat_rounds.open_readonly_sqlite(getattr(handler.server, "live_ledger", None))


def _stored_ids(value):
    return [item for item in value if type(item) is int] if isinstance(value, list) else []


def _message_projects(db, message_ids):
    if not message_ids:
        return {}
    return {row["message_id"]: row["project_id"] for row in db.execute(
        "SELECT message_id,project_id FROM messages WHERE message_id IN (SELECT value FROM json_each(?))",
        (json.dumps(sorted(message_ids)),))}


def _audit_read(handler, kind, projects):
    projects = sorted({project for project in projects if type(project) is int})
    # Keep every ID searchable, without truncation or an oversized access-log record.
    batch_size = 100
    return all(handler._audit("view", kind, patients=projects[start:start + batch_size], outcome="ok")
               for start in range(0, len(projects) or 1, batch_size))


def _today():
    return datetime.fromtimestamp(time.time(), closing_view.JST).date().isoformat()


def _payload(handler, db, close_date):
    current = closing_view.closing_input(db, close_date, _scope(handler), now=time.time(),
                                         contacts=local_chat_homecare.contact_reader(handler.server))
    return current, {"version": 1, "cmd": "ops.daily_close", "command_id": str(uuid.uuid4()),
                     "actor": staff_actor(handler), "human_confirmed": True, "project_id": None,
                     "close_date": close_date, "input_hash": current["input_hash"],
                     "project_ids": _scope(handler), "reason": "巡回画面で今日を締める"}


def _contact_summary(current):
    """Unanswered contacts per next staff member, without patients; no key when this launch has no care ledger."""
    contacts = current.get("contacts")
    if contacts is None:
        return {}
    return {"contacts": {"total": contacts["total"],
                         "by_staff": [{"staff_id": staff, "count": n} for staff, n in contacts["by_staff"].items()]}}


def preview(handler, body):
    # ops.daily_close is queued to command_inbox (data/cmd); the cmd_int drain does not take it
    denied = _gate(handler, write=True)
    if denied:
        handler._send(denied)
        return
    close_date = body.get("close_date", _today()) if isinstance(body, dict) else None
    if not isinstance(body, dict) or set(body) - {"close_date"}:
        handler._error(400, "bad_close_date")
        return
    error = closing_view.close_date_error(close_date, time.time())
    if error:
        handler._error(400, error)
        return
    if getattr(handler.server, "live_ledger", None) is None:
        handler._send(404)
        return
    db = None
    try:
        db = _live(handler)
        current, payload = _payload(handler, db, close_date)
    except (OSError, sqlite3.Error, ValueError):
        handler._error(503, "closing_unavailable")
        return
    finally:
        if db is not None:
            db.close()
    error = mcs_requests.validate(payload)
    if error:
        handler._error(400, error)
        return
    if not handler._audit("view", "closing_preview", outcome="ok"):
        handler._error(503, "access_log_unavailable")
        return
    handler._json(200, {"operation": "closing", "phase": "preview", "payload": payload,
                        "payload_hash": payload_hash(payload), "closing": {
                            "counts": current["counts"], "unconfirmed_count": len(current["unconfirmed"]),
                            "uncounted_count": len(current["uncounted"]), "input_hash": current["input_hash"],
                            **_contact_summary(current)}})


def _confirmation_error(handler, body):
    error = signed_command_error(handler, body, ("ops.daily_close",))
    if error is not None:
        return error
    payload = body["payload"]
    error = mcs_requests.validate(payload)
    if error:
        return error
    if payload.get("project_ids") != _scope(handler):
        return "project_not_allowed"
    return None


def confirm(handler, body):
    denied = _gate(handler, write=True)
    if denied:
        handler._send(denied)
        return
    error = _confirmation_error(handler, body)
    if error is not None:
        handler._error(400, error)
        return
    payload = body["payload"]
    error = closing_view.close_date_error(payload["close_date"], time.time())
    if error:
        handler._error(400, error)
        return
    if getattr(handler.server, "live_ledger", None) is None:
        handler._send(404)
        return
    db = None
    try:
        db = _live(handler)
        current = closing_view.closing_input(db, payload["close_date"], _scope(handler), now=time.time())
    except (OSError, sqlite3.Error, ValueError):
        handler._error(503, "closing_unavailable")
        return
    finally:
        if db is not None:
            db.close()
    if current["input_hash"] != payload["input_hash"]:
        handler._error(409, "closing_input_changed")
        return
    if not handler._audit("command", payload["cmd"], outcome="submit"):
        handler._error(503, "access_log_unavailable")
        return
    try:
        receipt = mcs_requests.enqueue(payload, str(handler.server.command_inbox))
    except (OSError, ValueError):
        handler._audit("command", payload["cmd"], outcome="enqueue_failed")
        handler._error(503, "enqueue_failed")
        return
    handler._json(200, {"operation": "closing", "phase": "confirm", "receipt": receipt,
                        "closing": {"counts": current["counts"], "unconfirmed_count": len(current["unconfirmed"]),
                                    "uncounted_count": len(current["uncounted"])}})


def _carryover_team(handler, rooms, items, projects):
    """Resolve personal links once. Audit any sibling rooms actually used by the review."""
    server = handler.server
    active = {room["project_id"] for room in rooms if not patient_channels.inactive(room)}
    for item in items:
        item.update(patient_id=None, member_review=None)
        if item["project_id"] not in active:
            item.update(organization=None, profession=None)
    eligible = {room["project_id"] for room in rooms if patient_channels.eligible(room)}
    if eligible.isdisjoint(projects) or server.homecare is None:
        return
    local_chat_homecare.refresh_import(server)
    with local_chat_homecare.directory_snapshot(server.homecare) as db:
        owners = homecare_team_view.room_owners(db, None, server.allowed, rooms=rooms)
        patients = {owners[project] for project in projects & eligible if project in owners}
        if not patients:
            return
        sources = {project for project in eligible if owners.get(project) in patients}

        def record_access(project):
            if project not in sources:
                return False
            projects.add(project)
            return True

        reviews = {}
        if not local_chat_homecare.snapshot_unpublished(server.snapshot):
            observe = local_chat_homecare.professional_reader(db, server.snapshot, active, record_access=record_access)
            reviews = homecare_team_view.member_review(db, patients, allowed=sources, observe=observe,
                                                       actor=handler.user["staff_id"])
        for item in items:
            if item["project_id"] in sources:
                patient = owners[item["project_id"]]
                item.update(patient_id=patient, member_review=reviews.get(patient))


def carryover(handler, query):
    """Yesterday closing's leftover message ids and room ids, without post bodies."""
    denied = local_chat_rounds.local_gate(handler)
    if denied:
        handler._send(denied)
        return
    if query:
        handler._error(400, "bad_request")
        return
    if getattr(handler.server, "live_ledger", None) is None:
        handler._send(404)
        return
    today = datetime.fromtimestamp(time.time(), closing_view.JST).date()
    close_date = (today - timedelta(days=1)).isoformat()
    if local_chat_homecare.before_first_collection(handler.server):
        if not _audit_read(handler, "closing_carryover", ()):
            handler._error(503, "access_log_unavailable")
            return
        handler._json(200, {"close_date": close_date, "items": [], "count": 0, "snapshot_ready": False})
        return
    db = None
    try:
        db = _live(handler)
        db.execute("BEGIN")
        ids = closing_view.carryover_ids(db, close_date)
        items = closing_view.carryover_rows(db, ids, handler.server.allowed)
        rooms = patient_channels.rooms(db, handler.server.allowed) if items else []
        db.rollback()
        projects = {item["project_id"] for item in items}
        _carryover_team(handler, rooms, items, projects)
    except local_chat_homecare.AccessLogError:
        handler._error(503, "access_log_unavailable")
        return
    except (OSError, sqlite3.Error, ValueError):
        handler._error(503, "closing_unavailable")
        return
    finally:
        if db is not None:
            db.close()
    if not _audit_read(handler, "closing_carryover", projects):
        handler._error(503, "access_log_unavailable")
        return
    handler._json(200, {"close_date": close_date, "items": items, "count": len(items)})


def _version_page(db, close_date, before, allowed):
    limit = closing_view.HISTORY_LIMIT
    rows = closing_view.latest(db, close_date, limit=limit + 1, before=before)
    page = rows[:limit]
    next_before = page[-1]["version"] if close_date and len(rows) > limit else None
    owners = _message_projects(db, {mid for row in page for mid in _stored_ids(row.get("unconfirmed"))})
    projects = set()
    for row in page:
        unconfirmed = _stored_ids(row.get("unconfirmed"))
        uncounted = _stored_ids(row.get("uncounted"))
        if allowed is not None:
            # Keep the recorded closing totals, but never return a room/message id outside the viewer's permission.
            if row.get("unconfirmed") is not None:
                row["unconfirmed"] = unconfirmed = [mid for mid in unconfirmed if owners.get(mid) in allowed]
            if row.get("uncounted") is not None:
                row["uncounted"] = uncounted = [pid for pid in uncounted if pid in allowed]
        projects.update(owners[mid] for mid in unconfirmed if mid in owners)
        projects.update(uncounted)
    return {"items": page, "next_before": next_before, "restricted": allowed is not None}, projects


def history(handler, query):
    denied = local_chat_rounds.local_gate(handler)
    if denied:
        handler._send(denied)
        return
    try:
        params = parse_qs(query or "", keep_blank_values=True, max_num_fields=2)
        if (params.keys() - {"date", "through", "before"}
                or any(len(values) != 1 or not values[0] for values in params.values())
                or "through" in params and len(params) != 1 or "before" in params and "date" not in params):
            raise ValueError("bad_request")
        close_date = params.get("date", [None])[0]
        through = params.get("through", [None])[0]
        before = int(params["before"][0]) if "before" in params else None
        if before is not None and not 0 < before < 2**63:
            raise ValueError("bad_request")
    except ValueError:
        handler._error(400, "bad_request")
        return
    if any(day is not None and not closing_view.valid_close_date(day) for day in (close_date, through)):
        handler._error(400, "bad_close_date")
        return
    if getattr(handler.server, "live_ledger", None) is None:
        handler._send(404)
        return
    if local_chat_homecare.before_first_collection(handler.server):
        handler._error(503, "closing_not_ready")
        return
    db = None
    try:
        db = _live(handler)
        allowed = handler.server.allowed
        # The fortnight view returns counts only, so it names no patient in the audit.
        answer, projects = ((closing_view.fortnight(db, through, allowed), ()) if through is not None
                            else _version_page(db, close_date, before, allowed))
    except (OSError, sqlite3.Error, OverflowError):
        handler._error(503, "closing_unavailable")
        return
    finally:
        if db is not None:
            db.close()
    if not _audit_read(handler, "closing_history", projects):
        handler._error(503, "access_log_unavailable")
        return
    handler._json(200, answer)

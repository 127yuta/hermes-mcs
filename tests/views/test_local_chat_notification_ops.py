"""Resident operations on notifications: held ones, card feedback and repeated urgent alerts."""
import json
import sqlite3
import time
import uuid

import ledger
import mcs_util
from local_chat_ops_testkit import HASH1, HASH2, call
from local_chat_ops_testkit import env as env  # noqa: F401


def held_system_alert(env, kind="run_failed"):
    store = ledger.Ledger(str(env.live))
    event_id = store.outbox_add(kind, None, {"code": "synthetic_crash"})
    progress = {"sending": {"chunk": 0}, "fingerprint": "synthetic-fp",
                "sent": {"chunk": 0}, "hold_reason": "send_outcome_unknown"}
    store.db.execute(
        "UPDATE notify_outbox SET state='failed',next_try=NULL,route='text',progress=?,attempts=2 "
        "WHERE event_id=?", (json.dumps(progress), event_id))
    store.db.commit()
    store.close()
    return event_id


def test_notification_holds_list_is_operational_metadata_only_and_audited(env):
    import access_log
    event_id = held_system_alert(env)
    status, raw = call(env.server, "GET", "/api/ops/notification-holds", cookie=env.cookie)
    answer = json.loads(raw)
    assert status == 200
    [item] = answer["items"]
    assert item["event_id"] == event_id and item["kind"] == "run_failed"
    assert item["retirable"] is True and item["hold_reason"] == "send_outcome_unknown"
    assert "synthetic_crash" not in json.dumps(answer) and "payload" not in item
    entries = [entry for entry in access_log.read(env.server.access_log_dir)
               if entry.get("kind") == "notification_holds"]
    assert len(entries) == 1 and entries[0]["op"] == "view" and entries[0]["project_id"] is None


def test_notification_holds_list_requires_an_administrator(env):
    held_system_alert(env)
    db = sqlite3.connect(env.server.homecare)
    db.execute("UPDATE staff SET admin=0")
    db.commit()
    db.close()
    status, raw = call(env.server, "GET", "/api/ops/notification-holds", cookie=env.cookie)
    assert status == 403 and json.loads(raw)["error"] == "admin_required"


def test_notification_holds_keep_retirable_alerts_visible_behind_failed_noise(env):
    event_id = held_system_alert(env)
    store = ledger.Ledger(str(env.live))
    for _ in range(20):
        noise_id = store.outbox_add("run_failed", None, {"code": "synthetic_noise"})
        store.db.execute(
            "UPDATE notify_outbox SET state='failed',next_try=NULL,route='text',progress='{}' "
            "WHERE event_id=?", (noise_id,))
        store.db.commit()
    store.close()

    status, raw = call(env.server, "GET", "/api/ops/notification-holds", cookie=env.cookie)
    answer = json.loads(raw)
    ids = [item["event_id"] for item in answer["items"]]
    assert status == 200 and ids == [event_id]


def notification_preview(env, event_id, **kw):
    kw.setdefault("cookie", env.cookie)
    return call(env.server, "POST", "/api/ops/notification-retire.preview", {"event_id": event_id}, **kw)


def test_notification_retire_preview_confirm_and_replay(env):
    event_id = held_system_alert(env)
    status, raw = notification_preview(env, event_id)
    answer = json.loads(raw)
    assert status == 200 and answer["phase"] == "preview"
    assert mcs_util.valid_uuid(answer["command_id"])
    assert answer["plan"]["action"] == "retire_operational_alert"
    assert answer["plan"]["events"][0]["event_id"] == event_id
    body = {"command_id": answer["command_id"], "plan": answer["plan"], "reason": "配送状況を人が確認したため"}
    status, raw2 = call(env.server, "POST", "/api/ops/notification-retire.confirm", body, cookie=env.cookie)
    outcome = json.loads(raw2)
    assert status == 200 and outcome["receipt"]["outcome"] == "applied"
    assert outcome["receipt"]["delivery_outcome"] == "unknown"
    assert outcome["receipt"]["residual"] == "orphan_delivery_unproven"
    db = sqlite3.connect(env.live)
    row = db.execute("SELECT state,next_try,progress,attempts FROM notify_outbox WHERE event_id=?", (event_id,)).fetchone()
    assert row[0] == "suppressed" and row[1] is None
    assert json.loads(row[2])["hold_reason"] == "send_outcome_unknown" and row[3] == 2
    db.close()
    assert list((env.live.parent / "backups").glob("op-notification_cancel-*.db"))
    # Repeating the exact confirmed request is the same operation, never a second retirement.
    status, raw3 = call(env.server, "POST", "/api/ops/notification-retire.confirm", body, cookie=env.cookie)
    assert status == 200 and json.loads(raw3)["receipt"]["outcome"] == "applied"


def test_notification_retire_confirm_rejects_stale_or_bad_input(env):
    event_id = held_system_alert(env)
    _status, raw = notification_preview(env, event_id)
    answer = json.loads(raw)
    db = sqlite3.connect(env.live)
    db.execute("UPDATE notify_outbox SET state='suppressed' WHERE event_id=?", (event_id,))
    db.commit()
    db.close()
    body = {"command_id": answer["command_id"], "plan": answer["plan"], "reason": "合成の確認"}
    status, raw2 = call(env.server, "POST", "/api/ops/notification-retire.confirm", body, cookie=env.cookie)
    assert status == 400 and json.loads(raw2)["error"] == "unsupported_event"
    assert json.loads(call(env.server, "POST", "/api/ops/notification-retire.confirm",
                           {"command_id": answer["command_id"], "plan": answer["plan"]}, cookie=env.cookie)[1])["error"] == "bad_confirmation"
    assert json.loads(notification_preview(env, event_id)[1])["error"] == "unsupported_event"


def test_notification_retire_confirm_rejects_a_cancel_plan_for_patient_history(env):
    import initial_import_state
    import notification_cancel
    store = ledger.Ledger(str(env.live))
    with store.db:
        initial_import_state.start_tx(store, 1, 1000, time.time(), boundary_source="server")
        state = initial_import_state.load(store.db, 1)
        event_id = store._outbox_insert(
            "patient_history", 1,
            {"source": "initial_history", "cohort_id": state["cohort_id"], "message_ids": []},
            route="interactive")
        store.db.execute("UPDATE notify_outbox SET next_try=?,progress='{}' WHERE event_id=?",
                         (time.time(), event_id))
    plan = notification_cancel.build_plan(store.db, [event_id])
    plan["action"] = "cancel"
    store.close()

    body = {"command_id": str(uuid.uuid4()), "plan": plan, "reason": "合成の確認"}
    status, raw = call(env.server, "POST", "/api/ops/notification-retire.confirm", body, cookie=env.cookie)
    assert status == 400 and json.loads(raw)["error"] == "bad_plan"
    db = sqlite3.connect(env.live)
    state = db.execute("SELECT state FROM notify_outbox WHERE event_id=?", (event_id,)).fetchone()[0]
    db.close()
    assert state == "pending"
    assert not list((env.live.parent / "backups").glob("op-notification_cancel-*.db"))


def test_notification_operations_require_session_and_csrf(env):
    event_id = held_system_alert(env)
    assert call(env.server, "GET", "/api/ops/notification-holds", cookie=None)[0] == 403
    assert notification_preview(env, event_id, cookie=None)[0] == 403
    status, _raw = notification_preview(env, event_id)
    assert status == 200
    status, raw = call(env.server, "GET", "/api/session", cookie=env.cookie)
    assert status == 200
    previous = json.loads(raw)["csrf"]
    env.server.csrf = "other-csrf"
    assert notification_preview(env, event_id, csrf=previous)[0] == 403
    assert notification_preview(env, event_id)[0] == 200


def test_notification_retire_backup_failure_is_structured_and_unchanged(env, monkeypatch):
    import maintenance_errors
    import notification_cancel
    event_id = held_system_alert(env)
    _status, raw = notification_preview(env, event_id)
    answer = json.loads(raw)

    def no_room(*args, **kwargs):
        raise maintenance_errors.MaintenanceError("backup_disk_low")

    monkeypatch.setattr(notification_cancel, "operation_backup", no_room)
    body = {"command_id": answer["command_id"], "plan": answer["plan"], "reason": "合成の確認"}
    status, raw2 = call(env.server, "POST", "/api/ops/notification-retire.confirm", body, cookie=env.cookie)
    assert status == 503 and json.loads(raw2)["error"] == "backup_disk_low"
    db = sqlite3.connect(env.live)
    state = db.execute("SELECT state FROM notify_outbox WHERE event_id=?", (event_id,)).fetchone()[0]
    db.close()
    assert state == "failed"



def _notification_feedback_env(env, tmp_path):
    """A synthetic extraction and open signal on post 100, and one MCS notification for the signed-in staff."""
    import homecare_store
    from inference_version import CURRENT_VERSION, VERSION_KEY
    import extract_llm
    store = ledger.Ledger(str(env.live))
    with store.db:
        artifact = store.db.execute(
            "INSERT INTO artifacts(kind,project_id,message_id,content,model,meta,created_at) "
            "VALUES('extract_llm',1,100,'{\"urgency\":\"high\"}','test',?,1000)",
            (json.dumps({"hash": HASH1, VERSION_KEY: CURRENT_VERSION,
                         "extract_version": extract_llm.EXTRACT_VERSION}),)).lastrowid
        signal = store.artifact_add_tx(
            "signal_v1", json.dumps({"project_id": 1, "state": "open", "type": "med_followup",
                                     "evidence": {"message_ids": [100]}, "detected_at": 1000}),
            project_id=1, meta={"key": "synthetic-key", "type": "med_followup"})
    env.server.snapshot = ledger.publish_snapshot(str(env.live), str(tmp_path / "data" / "snapshots"))
    store.close()
    db = homecare_store.connect(env.server.homecare, env.server.homecare_registry.modules)
    with db:
        ids = [db.execute(
            "INSERT INTO staff_notifications(recipient_staff_id,category,severity,title,os_title,entity_type,"
            "entity_id,project_id,mcs_message_id,dedupe_key,created_at) "
            "VALUES(?,?,?,?,?,'mcs_message',100,?,100,?,1000)",
            (env.staff["staff_id"], "mcs_urgent", "urgent", "【緊急MCS】合成", "合成", project, key)).lastrowid
            for project, key in ((1, "mcs:1:100"), (2, "mcs:2:100"))]
    db.close()
    return artifact, signal, ids


def feedback(env, body):
    return call(env.server, "POST", "/api/ops/notification-retire.preview", body, cookie=env.cookie)


def test_notification_feedback_builds_card_commands_from_the_stored_notification(env, tmp_path):
    artifact, signal, (nid, _other) = _notification_feedback_env(env, tmp_path)
    status, raw = feedback(env, {"notification_id": nid})
    options = json.loads(raw)
    assert status == 200 and options["phase"] == "options" and options["report"] is True
    assert [s["signal_key"] for s in options["signals"]] == ["synthetic-key"]
    assert "合成記録" not in raw.decode()
    # the same vocabulary as the chat card forms and the runner
    import operation_contract
    assert options["fields"] == list(operation_contract.EXTRACT_FEEDBACK_FIELDS)
    assert options["reason_codes"] == list(operation_contract.DISMISS_REASON_CODES)

    status, raw = feedback(env, {"notification_id": nid, "operation": "dismiss", "signal_key": "synthetic-key",
                                 "reason_code": "false_positive", "reason": "合成の却下理由"})
    answer = json.loads(raw)
    payload = answer["payload"]
    assert status == 200 and payload["cmd"] == "ops.signal_dismiss" and payload["human_confirmed"] is True
    assert payload["expected_signal_artifact_id"] == signal and payload["project_id"] == 1
    assert payload["actor"] == f"homecare:{env.staff['staff_id']}"
    status, raw = call(env.server, "POST", "/api/ops/notification-retire.confirm",
                       {"notification_id": nid, "payload": payload, "payload_hash": answer["payload_hash"]},
                       cookie=env.cookie)
    assert status == 200 and json.loads(raw)["receipt"]["outcome"] == "queued"
    assert json.loads(raw)["operation"] == "notification_feedback"
    queued = [json.loads(path.read_text()) for path in env.inbox.glob("*.json")]
    assert [q["cmd"] for q in queued] == ["ops.signal_dismiss"] and queued[0]["reason_code"] == "false_positive"

    status, raw = feedback(env, {"notification_id": nid, "operation": "report", "field": "urgency",
                                 "reason": "緊急ではない合成の理由"})
    report = json.loads(raw)
    assert status == 200 and report["payload"]["cmd"] == "ops.extract_feedback"
    assert (report["payload"]["message_id"], report["payload"]["artifact_id"]) == (100, artifact)
    import access_log
    logged = [e for e in access_log.read(env.server.access_log_dir) if e.get("kind") == "notification_feedback_preview"]
    assert logged and all(entry.get("patients") == [1] for entry in logged)
    assert "合成の却下理由" not in json.dumps(logged, ensure_ascii=False)


def test_notification_feedback_refuses_other_targets_tampering_and_stale_signals(env, tmp_path):
    _artifact, _signal, (nid, outside) = _notification_feedback_env(env, tmp_path)
    assert json.loads(feedback(env, {"notification_id": nid, "actor": "homecare:999"})[1])["error"] == "bad_request"
    env.server.allowed = {1}
    status, raw = feedback(env, {"notification_id": outside})
    assert status == 404 and json.loads(raw)["error"] == "not_found"
    status, raw = feedback(env, {"notification_id": nid, "operation": "dismiss", "signal_key": "other-key",
                                 "reason_code": "other", "reason": "合成"})
    assert status == 400 and json.loads(raw)["error"] == "signal_not_open"
    status, raw = feedback(env, {"notification_id": nid, "operation": "report", "field": "nope", "reason": "合成"})
    assert status == 400 and json.loads(raw)["error"] == "bad_field"
    assert json.loads(feedback(env, {"notification_id": nid, "operation": "report", "field": "urgency"})[1])[
        "error"] == "reason_required"
    answer = json.loads(feedback(env, {"notification_id": nid, "operation": "dismiss", "signal_key": "synthetic-key",
                                       "reason_code": "duplicate", "reason": "合成"})[1])

    def confirm(payload):
        return call(env.server, "POST", "/api/ops/notification-retire.confirm",
                    {"notification_id": nid, "payload": payload, "payload_hash": mcs_util.payload_hash(payload)},
                    cookie=env.cookie)
    unpinned = {k: v for k, v in answer["payload"].items() if k != "expected_signal_artifact_id"}
    assert json.loads(confirm(unpinned)[1])["error"] == "invalid_command"
    # the signal moves to a new generation before confirm: nothing is enqueued
    store = ledger.Ledger(str(env.live))
    with store.db:
        store.artifact_add_tx("signal_v1", json.dumps({"project_id": 1, "state": "resolved", "type": "med_followup",
                                                       "evidence": {"message_ids": [100]}, "detected_at": 1000}),
                              project_id=1, meta={"key": "synthetic-key", "type": "med_followup"})
    env.server.snapshot = ledger.publish_snapshot(str(env.live), str(tmp_path / "data" / "snapshots"))
    store.close()
    status, raw = confirm(answer["payload"])
    assert status == 409 and json.loads(raw)["error"] == "signal_changed"
    assert not list(env.inbox.glob("*.json"))



def test_notification_feedback_confirm_accepts_only_what_its_own_notification_builds(env, tmp_path):
    """The payload hash is unkeyed: a hand-made payload, another staff member's notification or the generic
    task confirms must not dismiss a signal or report an extraction the caller was not notified about."""
    import homecare_store
    _artifact, _signal, (nid, _other) = _notification_feedback_env(env, tmp_path)
    store = ledger.Ledger(str(env.live))
    with store.db:
        # an open signal of the same room that cites another post
        foreign = store.artifact_add_tx(
            "signal_v1", json.dumps({"project_id": 1, "state": "open", "type": "med_followup",
                                     "evidence": {"message_ids": [101]}, "detected_at": 1000}),
            project_id=1, meta={"key": "foreign-key", "type": "med_followup"})
    env.server.snapshot = ledger.publish_snapshot(str(env.live), str(tmp_path / "data" / "snapshots"))
    store.close()
    db = homecare_store.connect(env.server.homecare, env.server.homecare_registry.modules)
    with db:
        colleague = db.execute("INSERT INTO staff(name,version,created_at,updated_at) "
                               "VALUES('合成 職員',1,0,0)").lastrowid
        theirs = db.execute(
            "INSERT INTO staff_notifications(recipient_staff_id,category,severity,title,os_title,entity_type,"
            "entity_id,project_id,mcs_message_id,dedupe_key,created_at) "
            "VALUES(?,'mcs_urgent','urgent','【緊急MCS】合成','合成','mcs_message',100,1,100,'mcs:1:100',1000)",
            (colleague,)).lastrowid
    db.close()
    answer = json.loads(feedback(env, {"notification_id": nid, "operation": "dismiss", "signal_key": "synthetic-key",
                                       "reason_code": "duplicate", "reason": "合成"})[1])
    payload = answer["payload"]
    report = json.loads(feedback(env, {"notification_id": nid, "operation": "report", "field": "urgency",
                                       "reason": "合成"})[1])["payload"]

    def confirm(command, route="notification-retire.confirm", notification_id=nid):
        body = {"payload": command, "payload_hash": mcs_util.payload_hash(command)}
        if notification_id is not None:
            body["notification_id"] = notification_id
        status, raw = call(env.server, "POST", "/api/ops/" + route, body, cookie=env.cookie)
        return status, json.loads(raw).get("error")
    # a hand-made dismissal of a signal that does not cite the notified post
    forged = payload | {"signal_key": "foreign-key", "expected_signal_artifact_id": foreign}
    assert confirm(forged) == (409, "notification_mismatch")
    # an error report on another post of the room, under the caller's own notification
    assert confirm(report | {"message_id": 101})[0] == 409
    assert confirm(payload | {"signal_key": ["synthetic-key"]})[0] == 400
    assert confirm(payload | {"cmd": ["ops.signal_dismiss"]}) == (400, "invalid_command")
    # the genuine command under another staff member's notification, or under none
    assert confirm(payload, notification_id=theirs) == (404, "not_found")
    assert confirm(payload, notification_id=None) == (400, "bad_confirmation")
    # the task and off-MCS confirms never enqueue a dismissal or error report
    for route in ("request.confirm", "external.confirm"):
        assert confirm(forged, route, None) == (400, "invalid_command")
        assert confirm(payload, route, None) == (400, "invalid_command")
        assert confirm(report, route, None) == (400, "invalid_command")
    assert not list(env.inbox.glob("*.json"))
    assert confirm(payload) == (200, None)
    assert confirm(report) == (200, None)
    queued = sorted((json.loads(path.read_text()) for path in env.inbox.glob("*.json")), key=lambda q: q["cmd"])
    assert [(q["cmd"], q.get("signal_key"), q.get("message_id")) for q in queued] == [
        ("ops.extract_feedback", None, 100), ("ops.signal_dismiss", "synthetic-key", None)]

ESCALATION = {"urgency_escalation": {"mode": "on", "after_min": 30, "repeat_min": 60, "max_repeats": 2,
                                     "max_per_day": 10, "room_cooldown_min": 1},
              "signals": {"self_organizations": ["合成薬局"]}}
T0 = 1_800_000_000


def _publish(env, tmp_path, *statements):
    store = ledger.Ledger(str(env.live))
    with store.db:
        for sql, args in statements:
            store.db.execute(sql, args)
    env.server.snapshot = ledger.publish_snapshot(str(env.live), str(tmp_path / "data" / "snapshots"))
    store.close()


def _urgent_alert_env(env, tmp_path):
    """Post 100's current LLM verdict is high, and its first alert reached the staff member at T0."""
    import homecare_store
    from inference_version import CURRENT_VERSION, VERSION_KEY
    import extract_llm
    # the fixture's request on post 100 is itself engagement (request_registered): start without it
    _publish(env, tmp_path, ("DELETE FROM requests", ()),
             ("UPDATE messages SET body_text=? WHERE message_id=100", ("本人が急変し至急確認が必要です。",)), (
        "INSERT INTO artifacts(kind,project_id,message_id,content,model,meta,created_at) VALUES('extract_llm',1,100,?,'test',?,1000)",
        (json.dumps({"urgency": "high", "urgency_evidence": ["本人が急変し至急確認が必要です"]}, ensure_ascii=False),
         json.dumps({"hash": HASH1, VERSION_KEY: CURRENT_VERSION, "extract_version": extract_llm.EXTRACT_VERSION}))))
    db = homecare_store.connect(env.server.homecare, env.server.homecare_registry.modules)
    sid = env.staff["staff_id"]
    with db:
        # created_at is the MCS posting time; the delivery time is the sync marker's
        db.execute("INSERT INTO staff_notifications(recipient_staff_id,category,severity,title,summary,os_title,"
                   "entity_type,entity_id,project_id,mcs_message_id,dedupe_key,created_at) "
                   "VALUES(?,'mcs_urgent','urgent','【緊急MCS】合成 花子（合成 看護師）','合成記録','合成',"
                   "'mcs_message',100,1,100,'mcs:1:100',?)", (sid, T0 - 86400))
        db.execute("INSERT INTO notification_sync_state(key,value,updated_at) VALUES(?,?,?)",
                   (f"mcs_urgent_sent:1:100:{sid}", "1", T0))
    return db


def _inbox(db):
    return [dict(r) for r in db.execute(
        "SELECT title,summary,dedupe_key,read_at,dismissed_at FROM staff_notifications ORDER BY notification_id")]


def test_unconfirmed_urgent_alert_is_repeated_under_the_card_escalation_limits(env, tmp_path):
    import local_chat_notifications as lcn
    db = _urgent_alert_env(env, tmp_path)
    snap = env.server.snapshot
    # default off, and shadow shows staff nothing
    assert lcn.renotify_urgent(db, snap, {}, now=T0 + 3600) == 0
    assert lcn.renotify_urgent(db, snap, {**ESCALATION, "urgency_escalation": {
        **ESCALATION["urgency_escalation"], "mode": "shadow"}}, now=T0 + 3600) == 0
    assert lcn.renotify_urgent(db, snap, ESCALATION, now=T0 + 29 * 60) == 0
    assert lcn.renotify_urgent(db, snap, ESCALATION, allowed={2}, now=T0 + 31 * 60) == 0
    assert lcn.renotify_urgent(db, snap, ESCALATION, now=T0 + 31 * 60) == 1
    first, repeat = _inbox(db)
    assert first["dismissed_at"] == T0 + 31 * 60 and first["read_at"] is None
    assert repeat["title"] == "【緊急MCS・再通知】合成 花子（合成 看護師）" and repeat["dismissed_at"] is None
    assert repeat["summary"] == "この緊急投稿を開いた記録がまだありません。合成記録"
    assert lcn.renotify_urgent(db, snap, ESCALATION, now=T0 + 60 * 60) == 0          # repeat interval
    assert lcn.renotify_urgent(db, snap, ESCALATION, now=T0 + 92 * 60) == 1
    assert _inbox(db)[-1]["summary"] == "この緊急投稿を開いた記録がまだありません。合成記録"
    assert lcn.renotify_urgent(db, snap, ESCALATION, now=T0 + 300 * 60) == 0         # max_repeats
    assert len(_inbox(db)) == 3
    db.close()


def test_urgent_alert_is_not_repeated_once_read_or_handled_by_a_colleague(env, tmp_path):
    import local_chat_notifications as lcn
    db = _urgent_alert_env(env, tmp_path)
    with db:
        db.execute("UPDATE staff_notifications SET read_at=?", (T0 + 60,))
    assert lcn.renotify_urgent(db, env.server.snapshot, ESCALATION, now=T0 + 31 * 60) == 0
    with db:
        db.execute("UPDATE staff_notifications SET read_at=NULL")
    # the same rules as the chat cards: a later post from our own office, or a registered request, is engagement
    import notify_urgent
    view = sqlite3.connect(env.server.snapshot)
    view.row_factory = sqlite3.Row
    assert notify_urgent.still_unhandled(view, ESCALATION, 100, T0 + 31 * 60) is None
    view.close()
    _publish(env, tmp_path, (
        "INSERT INTO messages(message_id,project_id,sender_id,sender_name,organization,posted_at_ts,body_text,"
        "body_state,content_hash,first_seen) VALUES(101,1,8,'合成 薬剤師','合成薬局',2000,'合成の返信','full',?,2000)",
        (HASH2,)))
    assert lcn.renotify_urgent(db, env.server.snapshot, ESCALATION, now=T0 + 31 * 60) == 0
    db.close()


def test_invalid_archive_reasons_do_not_hide_other_rooms_alerts_or_notification_holds(env):
    import local_chat_notifications as lcn
    held_system_alert(env)
    store = ledger.Ledger(str(env.live))
    try:
        with store.db:
            for pid, fields in enumerate((
                {"reason": "forbidden"},
                {"reason": ["forbidden"]},
                {"reason": None},
                {"reason": {"reason": "http_error"}},
                {},
                {"reason": "unknown"},
                {"reason": "http_error"},
            ), start=1):
                event = {"project_id": pid, "at": T0, **fields}
                store.artifact_add_tx("frontier_auto_archive_v1", json.dumps(event), project_id=pid)
    finally:
        store.close()

    alerts = lcn.collect_system_alerts(env.server)
    assert any(alert["code"] == "notification_holds" for alert in alerts)
    keys = [alert["dedupe_key"] for alert in alerts if alert["code"] == "frontier_auto_archived"]
    assert keys == [f"sysalert:frontier_auto_archived:{pid}:{T0}" for pid in (7, 5, 3, 1)]

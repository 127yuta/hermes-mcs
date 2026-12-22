"""Resident-screen human-approval operations: preview, confirm, receipt lookup and the requests read.

Synthetic only — a real ledger and its published snapshot, never any live data."""
from email.message import Message
from io import BytesIO
import json
import sqlite3
import time
from types import SimpleNamespace
import uuid

import pytest

import ledger
import local_chat_homecare as hc
import mcs_local_chat as chat
import stamp_contract
import mcs_util
import request_build

TAILNET = "synthetic-mac.example-tail.ts.net"
IDENT = chat.IDENTITY
HASH1 = "ab" * 32
HASH2 = "cd" * 32


@pytest.fixture
def env(tmp_path):
    import homecare_store
    import homecare_catalog
    root = tmp_path
    live = root / "data" / "ledger.db"
    live.parent.mkdir()
    store = ledger.Ledger(str(live))
    with store.db:
        store.db.execute("INSERT INTO patients(project_id,patient_name,fetch_state) VALUES(1,'合成 花子','incomplete')")
        store.db.execute("INSERT INTO messages(message_id,project_id,sender_id,sender_name,posted_at_ts,"
                         "body_text,body_state,content_hash,first_seen) VALUES(100,1,7,'合成 看護師',1000,'合成記録','full',?,1000)",
                         (HASH1,))
        store.db.execute("INSERT INTO requests(project_id,source_message_id,source_hash,title,status,revision,"
                         "created_at,updated_at) VALUES(1,100,?,'合成の依頼','open',1,1000,1000)", (HASH1,))
        store.db.execute("INSERT INTO followup_items(item_id,source_key,kind,project_id,message_id,priority,"
                         "first_seen_at,last_seen_at,opened_at) VALUES(?,?,?,?,?,?,?,?,?)",
                         ("a" * 32, "own:100", "mention", 1, 100, 20, 1000, 1000, 1000))
    snapdir = root / "data" / "snapshots"
    snapshot = ledger.publish_snapshot(str(live), str(snapdir))
    store.close()
    inbox = root / "data" / "cmd"
    inbox.mkdir()
    cmd_int = root / "data" / "cmd_int"
    cmd_int.mkdir()
    homecare = root / "homecare.db"
    registry = homecare_catalog.registry(("pharmacy",))
    homecare_store.connect(homecare, registry.modules).close()
    server = SimpleNamespace(server_port=8765, token="cap", csrf="synthetic-csrf", snapshot=snapshot,
                             allowed=None, homecare=homecare, homecare_registry=registry, route_settings=None,
                             tailnet_host=TAILNET, cmd_int=cmd_int, access_log_dir=root / "data",
                             command_inbox=inbox, live_ledger=live, denials=chat.DenialRecords())
    import homecare_sessions
    db = homecare_store.connect(homecare, registry.modules)
    token = homecare_sessions.issue_enrollment(db, first_admin=True)
    session, staff = homecare_sessions.redeem(db, token, "nurse@example.invalid", registry=registry, name="合成 薬剤師")
    db.close()
    return SimpleNamespace(server=server, cookie=session, staff=staff, inbox=inbox, cmd_int=cmd_int, live=live, snapshot=snapshot)


def call(server, method, path, body=None, cookie=None, login="nurse@example.invalid", capability=False, csrf=None):
    obj = chat.ChatHandler.__new__(chat.ChatHandler)
    obj.server, obj.path, obj.headers, obj.serve_peer = server, path, Message(), True
    data = b"" if body is None else json.dumps(body).encode()
    host = "127.0.0.1:8765" if capability else TAILNET
    rows = [("Host", host), ("Origin", f"http://{host}" if capability else "https://" + TAILNET),
            ("Sec-Fetch-Site", "same-origin"),
            ("Content-Type", "application/json"), ("Content-Length", str(len(data)))]
    if csrf is not None:
        rows.append(("X-MCS-CSRF", csrf))
    elif capability:
        rows.append(("X-MCS-CSRF", server.csrf))
    elif method == "POST" and cookie:
        code, raw = call(server, "GET", "/api/session", cookie=cookie, login=login)
        if code == 200 and (csrf := json.loads(raw).get("csrf")):
            rows.append(("X-MCS-CSRF", csrf))
    if cookie is not None:
        rows.append(("Cookie", f"{hc.SESSION_COOKIE}={cookie}"))
    for name, value in rows + ([(IDENT, login)] if login else []):
        obj.headers[name] = value
    obj.rfile = BytesIO(data)
    results = []
    obj._send = lambda *args: results.append(args)
    obj.wfile = BytesIO()
    obj.send_response = lambda status: results.append((status,))
    obj.send_header = lambda *a: None
    obj.end_headers = lambda: None
    obj.do_POST() if method == "POST" else obj.do_GET()
    if results and len(results[0]) == 1:
        return results[0][0], obj.wfile.getvalue() or b"{}"
    return results[0][0], (results[0][1:] or (b"{}",))[0]


CREATE = {"action": "create", "project_id": 1, "source_message_id": 100,
          "title": "合成タイトル", "reason": "合成の理由"}


def preview(env, body=CREATE, **kw):
    kw.setdefault("cookie", env.cookie)
    return call(env.server, "POST", "/api/ops/request.preview", body, **kw)


def test_session_carries_the_canonical_vocabulary(env):
    status, raw = call(env.server, "GET", "/api/session", cookie=env.cookie)
    answer = json.loads(raw)
    assert status == 200 and answer["personal_viewer"] is False
    vocabulary = answer["vocabulary"]
    assert vocabulary["followup_states"] == {
        "unseen": "未確認", "acknowledged": "確認済み", "assigned": "担当あり",
        "digest": "まとめへ", "external_done": "MCSの外で対応済み"}
    assert vocabulary["acquisition_states"] == {
        "not_fetched": "未取得", "fetch_failed": "取得失敗", "pending": "判定中"}
    assert vocabulary["request_statuses"]["open"] == "受け入れ待ち"


def test_session_marks_the_launch_restriction(env):
    # The copy buttons of office-wide documents key on this flag, never on the display filter (#1206).
    status, raw = call(env.server, "GET", "/api/session", cookie=env.cookie)
    assert status == 200 and json.loads(raw)["office_wide"] is True
    env.server.allowed = {2}
    status, raw = call(env.server, "GET", "/api/session", cookie=env.cookie)
    assert status == 200 and json.loads(raw)["office_wide"] is False


def test_preview_builds_only_server_side_payload(env):
    status, raw = preview(env)
    answer = json.loads(raw)
    assert status == 200 and answer["phase"] == "preview"
    payload = answer["payload"]
    assert payload["actor"] == f"homecare:{env.staff['staff_id']}"
    assert payload["cmd"] == "request.create" and payload["human_confirmed"] is True
    assert payload["source_hash"] == HASH1  # derived from the snapshot, never from input
    assert answer["payload_hash"] == mcs_util.payload_hash(payload)
    assert mcs_util.valid_uuid(payload["command_id"])


def test_preview_refuses_browser_supplied_actor_and_bad_input(env):
    status, raw = preview(env, {**CREATE, "actor": "homecare:1"})
    assert status == 400 and json.loads(raw)["error"] == "bad_request"
    assert preview(env, {**CREATE, "command_id": "x"})[0] == 400
    missing_reason = {k: v for k, v in CREATE.items() if k != "reason"}
    assert json.loads(preview(env, missing_reason)[1])["error"] == "reason_required"
    assert json.loads(preview(env, {**CREATE, "source_message_id": 999})[1])["error"] == "source_missing"
    assert json.loads(preview(env, {**CREATE, "source_message_id": -1})[1])["error"] == "bad_source_message_id"
    assert json.loads(preview(env, {**CREATE, "unknown": 1})[1])["error"] == "bad_request"


def test_preview_update_checks_revision_and_source(env):
    body = {"action": "update", "project_id": 1, "request_id": 1, "patch": {"status": "done"},
            "expected_revision": 1, "expected_source_hash": HASH1, "reason": "完了したため"}
    status, raw = preview(env, body)
    assert status == 200
    payload = json.loads(raw)["payload"]
    assert payload["cmd"] == "request.update" and payload["expected_revision"] == 1
    stale = json.loads(preview(env, {**body, "expected_revision": 2})[1])
    assert stale["error"] == "revision_conflict"
    changed = json.loads(preview(env, {**body, "expected_source_hash": HASH2})[1])
    assert changed["error"] == "source_changed"
    assert json.loads(preview(env, {**body, "request_id": 999})[1])["error"] == "request_not_found"


def test_confirm_enqueues_with_access_log_and_receipt_is_not_success(env):
    _status, raw = preview(env)
    answer = json.loads(raw)
    status, raw2 = call(env.server, "POST", "/api/ops/request.confirm",
                        {"payload": answer["payload"], "payload_hash": answer["payload_hash"]}, cookie=env.cookie)
    outcome = json.loads(raw2)
    assert status == 200 and outcome["receipt"]["outcome"] == "queued"
    queued = list(env.inbox.glob("*.json"))
    assert len(queued) == 1
    published = json.loads(queued[0].read_text())
    assert published["command_id"] == answer["payload"]["command_id"]
    # the submission is in the access log with kind and project only — never the title or reason
    import access_log
    entries = [entry for entry in access_log.read(env.server.access_log_dir) if entry.get("op") == "command"]
    assert len(entries) == 1 and entries[0]["kind"] == "request.create" and entries[0]["outcome"] == "submit"
    assert "合成タイトル" not in json.dumps(entries, ensure_ascii=False)
    # queued is never displayed as a completed result: the live ledger has no row yet
    result = request_build.lookup_command_receipt(
        env.live, answer["payload"]["command_id"], answer["payload_hash"])
    assert result["outcome"] == "not_processed"


def test_confirm_rejects_tampering(env):
    _status, raw = preview(env)
    answer = json.loads(raw)
    payload = answer["payload"]
    def confirm(body):
        return call(env.server, "POST", "/api/ops/request.confirm", body, cookie=env.cookie)
    assert json.loads(confirm({"payload": payload, "payload_hash": HASH2})[1])["error"] == "payload_hash_mismatch"
    evil = {**payload, "actor": "homecare:999"}
    assert json.loads(confirm({"payload": evil, "payload_hash": mcs_util.payload_hash(evil)})[1])["error"] == "actor_mismatch"
    assert json.loads(confirm({"payload": payload})[1])["error"] == "bad_confirmation"
    broken = {**payload, "title": ""}
    assert json.loads(confirm({"payload": broken, "payload_hash": mcs_util.payload_hash(broken)})[1])["error"] == "invalid_command"
    assert not list(env.inbox.glob("*.json"))


def test_confirm_detects_snapshot_state_change(env, tmp_path):
    _status, raw = preview(env, {"action": "update", "project_id": 1, "request_id": 1,
                                 "patch": {"status": "done"}, "reason": "完了したため"})
    answer = json.loads(raw)
    # someone else updates the request before confirm: revision moves, republish the snapshot
    store = ledger.Ledger(str(env.live))
    with store.db:
        store.db.execute("UPDATE requests SET revision=2 WHERE request_id=1")
    snapshot = ledger.publish_snapshot(str(env.live), str(tmp_path / "data" / "snapshots"))
    store.close()
    env.server.snapshot = snapshot
    status, raw2 = call(env.server, "POST", "/api/ops/request.confirm",
                        {"payload": answer["payload"], "payload_hash": answer["payload_hash"]}, cookie=env.cookie)
    assert status == 409 and json.loads(raw2)["error"] == "snapshot_changed"
    assert not list(env.inbox.glob("*.json"))


def test_operations_api_is_resident_and_session_only(env):
    env.server.tailnet_host = None
    # normal launch: the operations API does not exist at all
    assert call(env.server, "POST", "/cap/api/ops/request.preview", CREATE, cookie=env.cookie, capability=True)[0] == 404
    env.server.tailnet_host = TAILNET
    assert preview(env, cookie=None)[0] == 403  # no session: never the operations API
    env.server.command_inbox = None
    assert preview(env)[0] == 403


def test_receipt_lookup_matches_command_and_payload(env):
    command_id = "12345678-1234-4234-8234-123456789abc"
    digest = "ef" * 32
    db = sqlite3.connect(env.live)
    db.execute("INSERT INTO command_receipts VALUES(?,?,NULL,NULL,'applied',?,?)",
               (command_id, digest, json.dumps({"outcome": "applied"}), time.time()))
    db.commit()
    db.close()
    found = request_build.lookup_command_receipt(env.live, command_id, digest)
    assert found["outcome"] == "applied"
    conflict = request_build.lookup_command_receipt(env.live, command_id, "ab" * 32)
    assert conflict["outcome"] == "rejected" and conflict["error"] == "command_id_conflict"
    missing = request_build.lookup_command_receipt(env.live, "22345678-1234-4234-8234-123456789abc", digest)
    assert missing["outcome"] == "not_processed"
    unavailable = request_build.lookup_command_receipt(env.live.parent / "absent.db", command_id, digest)
    assert unavailable["outcome"] == "result_unavailable"
    corrupt = sqlite3.connect(env.live)
    corrupt.execute("INSERT INTO command_receipts VALUES(?,?,NULL,NULL,'applied','not json',?)",
                    ("32345678-1234-4234-8234-123456789abc", digest, time.time()))
    corrupt.commit()
    corrupt.close()
    bad = request_build.lookup_command_receipt(env.live, "32345678-1234-4234-8234-123456789abc", digest)
    assert bad["outcome"] == "unknown" and bad["error"] == "receipt_corrupt"


def test_receipt_endpoint_uses_only_the_live_ledger(env):
    command_id = "42345678-1234-4234-8234-123456789abc"
    digest = "ef" * 32
    db = sqlite3.connect(env.live)
    db.execute("INSERT INTO command_receipts VALUES(?,?,1,NULL,'rejected',?,?)",
               (command_id, digest, json.dumps({"outcome": "rejected", "error": "source_changed", "project_id": 1}),
                time.time()))
    db.commit()
    db.close()
    status, raw = call(env.server, "GET", f"/api/ops/receipt?command_id={command_id}&payload_hash={digest}",
                       cookie=env.cookie)
    answer = json.loads(raw)
    assert status == 200 and answer["receipt"]["outcome"] == "rejected"


def test_requests_read_lists_and_scopes(env):
    status, raw = call(env.server, "GET", "/api/requests?project=1&status=open", cookie=env.cookie)
    answer = json.loads(raw)
    assert status == 200
    rows = answer["items"]
    assert len(rows) == 1 and rows[0]["title"] == "合成の依頼" and rows[0]["source_state"] == "unchanged"
    env.server.allowed = {2}
    denied = json.loads(call(env.server, "GET", "/api/requests?project=1", cookie=env.cookie)[1])
    assert denied["error"] == "project_not_allowed"
    env.server.allowed = None
    env.server.tailnet_host = None
    assert call(env.server, "GET", "/cap/api/requests?project=1", cookie=env.cookie, capability=True)[0] == 404


def test_receipt_query_is_audited_even_when_pending_and_fail_closed(env, tmp_path):
    _status, raw = preview(env)
    answer = json.loads(raw)
    status0, raw0 = call(env.server, "POST", "/api/ops/request.confirm",
                         {"payload": answer["payload"], "payload_hash": answer["payload_hash"]}, cookie=env.cookie)
    assert status0 == 200 and json.loads(raw0)["receipt"]["outcome"] == "queued"
    query = f"command_id={answer['payload']['command_id']}&payload_hash={answer['payload_hash']}"
    import access_log
    before = len(list(access_log.read(env.server.access_log_dir)))
    status, raw2 = call(env.server, "GET", f"/api/ops/receipt?{query}", cookie=env.cookie)
    assert status == 200 and json.loads(raw2)["receipt"]["outcome"] == "not_processed"
    # even a pending answer is a logged view: the compliance contract covers every result query
    entries = [entry for entry in access_log.read(env.server.access_log_dir)
               if entry.get("op") == "view" and entry.get("kind") == "ops_receipt"]
    assert len(entries) == 1 and len(list(access_log.read(env.server.access_log_dir))) == before + 1
    # when the log cannot be written the answer is refused instead of returned unaudited
    blocker = tmp_path / "blocked"
    blocker.write_text("not a directory")
    env.server.access_log_dir = blocker
    status, _raw3 = call(env.server, "GET", f"/api/ops/receipt?{query}", cookie=env.cookie)
    assert status == 503


def test_preview_is_a_logged_view_and_refused_when_the_log_cannot_be_written(env, tmp_path):
    import access_log
    assert preview(env)[0] == 200
    entries = [entry for entry in access_log.read(env.server.access_log_dir)
               if entry.get("op") == "view" and entry.get("kind") == "request_preview"]
    assert len(entries) == 1 and entries[0]["project_id"] == 1 and entries[0]["outcome"] == "ok"
    # a refused input reads nothing and leaves no view behind
    assert preview(env, {**CREATE, "source_message_id": 999})[0] == 400
    assert len([entry for entry in access_log.read(env.server.access_log_dir)
                if entry.get("kind") == "request_preview"]) == 1
    # the preview answers from the room's records, so it is refused like any other read once the log cannot be written
    blocker = tmp_path / "blocked"
    blocker.write_text("not a directory")
    env.server.access_log_dir = blocker
    assert preview(env)[0] == 503


def test_refusals_are_logged_once_per_login_and_reason_in_a_window(env):
    import access_log
    for _attempt in range(5):
        assert preview(env, cookie=None)[0] == 403
    assert preview(env, cookie=None, login="other@example.invalid")[0] == 403
    denied = [(entry["actor"], entry["kind"]) for entry in access_log.read(env.server.access_log_dir)
              if entry.get("op") == "denied"]
    assert denied == [("tailscale:nurse@example.invalid", "session_required"),
                      ("tailscale:other@example.invalid", "session_required")]
    records = chat.DenialRecords()
    assert records.due("a", "session_required", now=0.0) and not records.due("a", "session_required", now=59.0)
    assert records.due("a", "enrollment_failed", now=59.0) and records.due("a", "session_required", now=60.0)
    # a refusal whose record could not be written is not counted: the next one is recorded once the log is back
    records.forget("a", "enrollment_failed")
    assert records.due("a", "enrollment_failed", now=59.5)
    log_dir, blocker = env.server.access_log_dir, env.server.access_log_dir / "blocked"
    blocker.write_text("not a directory")
    env.server.access_log_dir = blocker
    assert preview(env, cookie=None, login="late@example.invalid")[0] == 403
    env.server.access_log_dir = log_dir
    assert preview(env, cookie=None, login="late@example.invalid")[0] == 403
    assert ("tailscale:late@example.invalid", "session_required") in [
        (entry["actor"], entry["kind"]) for entry in access_log.read(log_dir) if entry.get("op") == "denied"]
    # more refused logins in one window than the table holds: nothing grows, and the next window records again
    flood = chat.DenialRecords()
    assert all(flood.due(f"login-{index}", "session_required", now=0.0) for index in range(chat.DENIED_RECORD_KEYS))
    assert not flood.due("one-more", "session_required", now=1.0)
    assert flood.due("one-more", "session_required", now=61.0)


def test_a_refused_session_records_which_kind_of_path_was_asked(env):
    import access_log
    for path in ("/", "/app.js", "/workspace.css", "/api/patients?project=1&q=private"):
        assert call(env.server, "GET", path, cookie=None)[0] == 403
    assert call(env.server, "GET", "/api/counts?project=1", cookie=None)[0] == 403    # same kind, same window
    denied = [entry for entry in access_log.read(env.server.access_log_dir) if entry.get("op") == "denied"]
    assert [(entry["kind"], entry["channel"]) for entry in denied] == [
        ("session_required", "page"), ("session_required", "static"), ("session_required", "api")]
    # only the kind of path: no path, room or query is kept
    assert all(entry["project_id"] is None and entry["patients"] == [] and entry["query"] is False
               for entry in denied)
    assert "private" not in json.dumps(denied, ensure_ascii=False)
    assert [chat.route_surface(route) for route in ("", "enroll", "app.js", "workspace.js", "api/session")] == [
        "page", "page", "static", "static", "api"]


def test_an_id_beyond_the_integer_range_is_a_bad_request(env):
    huge = 10 ** 30
    for path in (f"/api/messages?project={huge}", f"/api/hc/patient?patient_id={huge}"):
        status, raw = call(env.server, "GET", path, cookie=env.cookie)
        assert (status, json.loads(raw)) == (400, {"error": "bad_request"}), path


def test_stamp_kinds_match_the_stamp_contract():
    """ops.js matches one's own stamp by its emoji, so its copy of STAMP_TYPES must stay identical."""
    ops = (chat.ASSETS / "ops.js").read_text()
    expected = "{" + ", ".join(f'{kind}: ["{label}", "{emoji}"]' for kind, (label, emoji) in
                              stamp_contract.STAMP_TYPES.items()) + "}"
    assert f"const stampKinds = {expected};" in ops


def _stored_receipt(env, command_id, receipt):
    digest = "ef" * 32
    db = sqlite3.connect(env.live)
    db.execute("INSERT INTO command_receipts VALUES(?,?,?,NULL,?,?,?)",
               (command_id, digest, receipt.get("project_id"), receipt["outcome"], json.dumps(receipt), time.time()))
    db.commit()
    db.close()
    return f"/api/ops/receipt?command_id={command_id}&payload_hash={digest}"


def test_receipt_answer_is_scoped_to_its_project_and_logged_with_it(env):
    import access_log
    path = _stored_receipt(env, "52345678-1234-4234-8234-123456789abc", {
        "outcome": "applied", "error": None, "project_id": 1, "request_id": 1, "revision": 2,
        "reason": "合成の理由", "before": {"title": "合成の件名"}, "after": {"title": "合成の件名2"}})
    status, raw = call(env.server, "GET", path, cookie=env.cookie)
    assert status == 200
    assert json.loads(raw)["receipt"] == {"outcome": "applied", "error": None, "request_id": 1, "revision": 2}
    entries = [entry for entry in access_log.read(env.server.access_log_dir) if entry.get("kind") == "ops_receipt"]
    assert [(entry["project_id"], entry["patients"]) for entry in entries] == [(1, [1])]
    env.server.allowed = {2}
    status, raw = call(env.server, "GET", path, cookie=env.cookie)
    assert status == 400 and json.loads(raw)["error"] == "project_not_allowed"


def test_receipt_endpoint_does_not_answer_project_less_operation_receipts(env):
    path = _stored_receipt(env, "62345678-1234-4234-8234-123456789abc", {
        "outcome": "applied", "error": None, "project_id": None, "backup": "/synthetic/backup/path"})
    status, raw = call(env.server, "GET", path, cookie=env.cookie)
    assert status == 400 and b"synthetic/backup" not in raw


@pytest.mark.parametrize("body", [
    {k: v for k, v in CREATE.items() if k != "title"},
    {"action": "update", "project_id": 1, "request_id": 1, "reason": "合成の理由"},
    {**CREATE, "project_id": 2**63},
    {**CREATE, "source_message_id": 2**63},
    {"action": "update", "project_id": 1, "request_id": 2**63, "patch": {"status": "done"}, "reason": "合成の理由"},
])
def test_preview_answers_malformed_input_with_a_fixed_400(env, body):
    status, raw = preview(env, body)
    assert status == 400 and json.loads(raw)["error"].isidentifier()


def test_nonfinite_json_numbers_are_refused_as_bad_request(env):
    _status, raw = preview(env)
    answer = json.loads(raw)
    status, raw = call(env.server, "POST", "/api/ops/request.confirm",
                       {"payload": {**answer["payload"], "due_date": float("nan")}, "payload_hash": answer["payload_hash"]},
                       cookie=env.cookie)
    assert status == 400 and json.loads(raw)["error"] == "bad_request"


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
def round_preview(env, body=None, **kw):
    kw.setdefault("cookie", env.cookie)
    return call(env.server, "POST", "/api/ops/round.preview",
                body or {"project_id": 1, "message_id": 100, "state": "confirmed"}, **kw)


def test_round_preview_and_confirm_enqueue_a_server_built_operation(env):
    status, raw = round_preview(env)
    answer = json.loads(raw)
    assert status == 200 and answer["operation"] == "round"
    payload = answer["payload"]
    assert payload["cmd"] == "ops.round_confirmation"
    assert payload["actor"] == f"homecare:{env.staff['staff_id']}"
    assert payload["source_hash"] == HASH1
    assert payload["reason"] == "巡回画面で「確認を記録」を選択"

    status, raw2 = call(env.server, "POST", "/api/ops/round.confirm",
                        {"payload": payload, "payload_hash": answer["payload_hash"]}, cookie=env.cookie)
    outcome = json.loads(raw2)
    assert status == 200 and outcome["receipt"]["outcome"] == "queued"
    queued = list(env.cmd_int.glob("*.json"))
    assert len(queued) == 1 and json.loads(queued[0].read_text())["command_id"] == payload["command_id"]
    assert not list(env.inbox.glob("*.json"))


def test_round_operations_reject_browser_actor_bad_state_and_missing_session(env):
    assert round_preview(env, {"project_id": 1, "message_id": 100, "state": "confirmed", "actor": "homecare:1"})[0] == 400
    assert json.loads(round_preview(env, {"project_id": 1, "message_id": 100, "state": "closed"})[1])["error"] == "bad_state"
    assert round_preview(env, cookie=None)[0] == 403
    env.server.tailnet_host = None
    assert call(env.server, "POST", "/cap/api/ops/round.preview", {"project_id": 1, "message_id": 100, "state": "confirmed"}, cookie=env.cookie, capability=True)[0] == 404


def test_round_batch_preview_builds_one_operation_with_per_post_command_ids(env):
    status, raw = round_preview(env, {"project_id": 1, "item_ids": ["a" * 32]})
    answer = json.loads(raw)
    assert status == 200
    payload = answer["payload"]
    assert payload["cmd"] == "ops.round_confirmation_batch"
    assert payload["entries"] == [{"message_id": 100, "source_hash": HASH1,
                                   "entry_command_id": payload["entries"][0]["entry_command_id"]}]
    assert payload["entries"][0]["entry_command_id"] != payload["command_id"]
    status, raw2 = call(env.server, "POST", "/api/ops/round.confirm",
                        {"payload": payload, "payload_hash": answer["payload_hash"]}, cookie=env.cookie)
    assert status == 200 and json.loads(raw2)["receipt"]["outcome"] == "queued"


def test_round_batch_preview_rejects_a_mention_with_attention_evidence(env, tmp_path):
    store = ledger.Ledger(str(env.live))
    with store.db:
        store.db.execute("INSERT INTO followup_items(item_id,source_key,kind,project_id,message_id,priority,"
                         "first_seen_at,last_seen_at,opened_at) VALUES(?,?,?,?,?,?,?,?,?)",
                         ("b" * 32, "urgent:100", "urgent", 1, 100, 3, 1000, 1000, 1000))
    store.close()
    env.server.snapshot = ledger.publish_snapshot(str(env.live), str(tmp_path / "data" / "snapshots"))
    status, raw = round_preview(env, {"project_id": 1, "item_ids": ["a" * 32]})
    assert status == 400 and json.loads(raw)["error"] == "batch_forbidden_kind"


def test_round_batch_preview_rejects_individual_attention_kinds(env, tmp_path):
    store = ledger.Ledger(str(env.live))
    with store.db:
        store.db.execute("UPDATE followup_items SET kind='urgent' WHERE item_id=?", ("a" * 32,))
    store.close()
    env.server.snapshot = ledger.publish_snapshot(str(env.live), str(tmp_path / "data" / "snapshots"))
    status, raw = round_preview(env, {"project_id": 1, "item_ids": ["a" * 32]})
    assert status == 400 and json.loads(raw)["error"] == "batch_forbidden_kind"
    assert not list(env.inbox.glob("*.json"))


def test_closing_preview_confirm_and_history_are_resident_operations(env):
    db = sqlite3.connect(env.live)
    db.execute("UPDATE messages SET first_seen=? WHERE message_id=100", (time.time(),))
    db.commit()
    db.close()
    status, raw = call(env.server, "POST", "/api/ops/closing.preview", {}, cookie=env.cookie)
    answer = json.loads(raw)
    assert status == 200 and answer["operation"] == "closing"
    assert answer["payload"]["cmd"] == "ops.daily_close"
    assert answer["closing"]["counts"]["unconfirmed"] == 1
    status, raw2 = call(env.server, "POST", "/api/ops/closing.confirm",
                        {"payload": answer["payload"], "payload_hash": answer["payload_hash"]}, cookie=env.cookie)
    assert status == 200 and json.loads(raw2)["receipt"]["outcome"] == "queued"
    narrowed = {**answer["payload"], "project_ids": [1]}
    status, raw_narrowed = call(env.server, "POST", "/api/ops/closing.confirm",
                                {"payload": narrowed, "payload_hash": mcs_util.payload_hash(narrowed)}, cookie=env.cookie)
    assert status == 400 and json.loads(raw_narrowed)["error"] == "project_not_allowed"
    status, raw3 = call(env.server, "GET", "/api/ops/closing.history", cookie=env.cookie)
    assert status == 200 and json.loads(raw3)["items"] == []
    assert call(env.server, "POST", "/api/ops/closing.preview", {}, cookie=None)[0] == 403


def test_closing_write_gate_checks_the_inbox_it_queues_to(env):
    """The closing command goes to command_inbox (the cmd_int drain does not take it): a launch
    with only cmd_int wired must refuse closing writes instead of queueing to a missing inbox."""
    status, raw = call(env.server, "POST", "/api/ops/closing.preview", {}, cookie=env.cookie)
    assert status == 200
    answer = json.loads(raw)
    env.server.command_inbox = None
    assert call(env.server, "POST", "/api/ops/closing.preview", {}, cookie=env.cookie)[0] == 403
    status, _ = call(env.server, "POST", "/api/ops/closing.confirm",
                     {"payload": answer["payload"], "payload_hash": answer["payload_hash"]}, cookie=env.cookie)
    assert status == 403
    assert not list(env.cmd_int.iterdir()) and not list(env.inbox.iterdir())
    # the closing reads keep the shared resident gate, which accepts the wired cmd_int
    assert call(env.server, "GET", "/api/ops/closing.history", cookie=env.cookie)[0] == 200

def test_closing_preview_and_confirm_refuse_future_and_old_dates(env):
    from datetime import datetime, timedelta
    import closing_view
    today = datetime.now(closing_view.JST).date()
    for close_date, code in (((today + timedelta(days=1)).isoformat(), "close_date_in_future"),
                             ("1970-01-01", "close_date_too_old")):
        status, raw = call(env.server, "POST", "/api/ops/closing.preview", {"close_date": close_date},
                           cookie=env.cookie)
        assert status == 400 and json.loads(raw)["error"] == code
    answer = json.loads(call(env.server, "POST", "/api/ops/closing.preview", {}, cookie=env.cookie)[1])
    payload = {**answer["payload"], "close_date": (today + timedelta(days=1)).isoformat()}
    import mcs_util
    status, raw = call(env.server, "POST", "/api/ops/closing.confirm",
                       {"payload": payload, "payload_hash": mcs_util.payload_hash(payload)}, cookie=env.cookie)
    assert status == 400 and json.loads(raw)["error"] == "close_date_in_future"
    assert not list(env.inbox.glob("*.json"))


def test_system_status_returns_counts_and_operational_lines_without_patient_names(env):
    now = time.time()
    (env.server.access_log_dir / "health.json").write_text(json.dumps({
        "at": now, "overall": "ok", "unread_at": now, "collection": "incomplete",
        "semantic_jobs": {"pending": 2, "oldest_age_s": 30},
        "extract_qc_jobs": {"pending": 1, "oldest_age_s": 20},
        "notify": {"pending": 3, "oldest_age_s": 10},
        "run": {"last_interrupt": {"status": "recorded", "reason": None, "detected_at": None, "count_24h": 0}},
        "backup": {"state": "disabled", "local": {"state": "missing"}}}))
    status, raw = call(env.server, "GET", "/api/ops/system.status", cookie=env.cookie)
    answer = json.loads(raw)
    assert status == 200
    assert answer["patients"] == {"total": 1, "not_complete": 1}
    assert answer["operation"]["queues"]["semantic_jobs"]["pending"] == 2
    assert answer["operation"]["queues"]["notify"]["pending"] == 3
    assert any("意味チェック" in line for line in answer["operation"]["lines"])
    assert "合成 花子" not in raw.decode() and "合成記録" not in raw.decode()
    assert len(answer["operation"]["lines"]) == len(set(answer["operation"]["lines"]))


def test_system_status_keeps_operation_records_when_the_snapshot_cannot_be_opened(env, tmp_path):
    now = time.time()
    (env.server.access_log_dir / "health.json").write_text(json.dumps({
        "at": now, "overall": "ok", "unread_at": now, "collection": "incomplete",
        "notify": {"pending": 3, "oldest_age_s": 10}}))
    env.server.snapshot = str(tmp_path / "not-published.db")
    status, raw = call(env.server, "GET", "/api/ops/system.status", cookie=env.cookie)
    answer = json.loads(raw)
    assert status == 200 and answer["snapshot_error"] == "snapshot_unavailable"
    assert "snapshot" not in answer and "patients" not in answer
    assert answer["operation"]["queues"]["notify"]["pending"] == 3
    assert "homecare_files" in answer


def test_closing_history_fortnight_keeps_days_after_many_versions_and_scopes_ids(env):
    db = sqlite3.connect(env.live)
    db.executemany(
        "INSERT INTO daily_closings(close_date,version,actor,command_id,input_hash,counts_json,"
        "unconfirmed_json,uncounted_json,at) VALUES(?,?,'homecare:1',?,'hash',?,'[100]',?,?)",
        [("2028-02-28", 1, "bad", "invalid", "invalid", 1)] +
        [("2028-02-29", n, f"revision-{n}", json.dumps({"unconfirmed": n, "assigned": -1}),
          "[1,2]", n) for n in range(1, 104)])
    db.commit()
    db.close()
    env.server.allowed = {2}
    path = "/api/ops/closing.history?"
    status, raw = call(env.server, "GET", path + "through=2028-03-02", cookie=env.cookie)
    data = json.loads(raw)
    assert status == 200 and data["start"] == "2028-02-18" and data["restricted"] is True
    first, second = data["items"]
    assert first == {"close_date": "2028-02-29", "at": 103, "version": 103, "revisions": 103,
                     "counts": {"unconfirmed": 103}, "uncounted_count": 1}
    assert second["counts"] == {} and second["uncounted_count"] is None
    status, raw = call(env.server, "GET", path + "date=2028-02-29&before=103", cookie=env.cookie)
    page = json.loads(raw)
    assert status == 200 and page["next_before"] == 3 and len(page["items"]) == 100
    assert page["items"][0]["unconfirmed"] == [] and page["items"][0]["uncounted"] == [2]
    status, raw = call(env.server, "GET", path + "date=2028-02-29&before=3", cookie=env.cookie)
    assert status == 200 and [row["version"] for row in json.loads(raw)["items"]] == [2, 1]
    for query in ("before=2", "through=2026-02-29", "through=2026-01-01&date=2026-01-01",
                  "date=2028-02-29&before=0", "date=2028-02-29&before=9223372036854775808"):
        assert call(env.server, "GET", path + query, cookie=env.cookie)[0] == 400


def _record_closing(env, unconfirmed, uncounted):
    from datetime import datetime, timedelta
    import closing_view

    yesterday = (datetime.fromtimestamp(time.time(), closing_view.JST).date() - timedelta(days=1)).isoformat()
    with sqlite3.connect(env.live) as db:
        db.execute(
            "INSERT INTO daily_closings(close_date,version,actor,command_id,input_hash,counts_json,"
            "unconfirmed_json,uncounted_json,at) VALUES(?,1,'homecare:1','carry-command','hash','{}',?,?,?)",
            (yesterday, json.dumps(unconfirmed), json.dumps(uncounted), time.time()))
    return yesterday


def _closing_access(env, route):
    import access_log

    return [entry for entry in access_log.read(env.server.access_log_dir)
            if entry["kind"] == f"closing_{route}"]


@pytest.fixture
def recorded_closing(env):
    with sqlite3.connect(env.live) as db:
        db.executemany("INSERT INTO patients(project_id) VALUES(?)", [(2,), (3,), (4,)])
        db.execute("INSERT INTO messages(message_id,project_id,body_text) VALUES"
                   "(101,1,'合成記録2'),(200,2,'合成記録3')")
    return _record_closing(env, [100, 101, 200, 999], [1, 2, 3])


@pytest.mark.parametrize(("allowed", "message_ids", "projects"), [
    (None, [100, 101, 200], [1, 2]),
    ({1, 3, 4}, [100, 101], [1]),
    ({4}, [], []),
])
def test_closing_carryover_audits_only_returned_patients(env, recorded_closing, allowed, message_ids, projects):
    env.server.allowed = allowed
    status, raw = call(env.server, "GET", "/api/ops/closing.carryover", cookie=env.cookie)
    answer = json.loads(raw)
    # Each post carries the patient name and post time the list shows (unknown stays null), never the body.
    shown = {100: (1, "合成 花子", 1000), 101: (1, "合成 花子", None), 200: (2, None, None)}
    items = [dict(zip(("message_id", "project_id", "patient_name", "posted_at_ts"), (mid, *shown[mid])))
             for mid in message_ids]
    assert status == 200 and answer["items"] == items and answer["count"] == len(items)
    entry, = _closing_access(env, "carryover")
    assert entry["patients"] == projects and entry["outcome"] == "ok"
    assert "合成記録" not in raw.decode() and "合成記録" not in str(entry)


@pytest.mark.parametrize("query", ["", "?date={day}"])
@pytest.mark.parametrize(("allowed", "unconfirmed", "uncounted", "projects"), [
    (None, [100, 101, 200, 999], [1, 2, 3], [1, 2, 3]),
    ({1, 3, 4}, [100, 101], [1, 3], [1, 3]),
    ({4}, [], [], []),
])
def test_closing_history_audits_only_returned_patients(env, recorded_closing, allowed, unconfirmed, uncounted,
                                                       projects, query):
    env.server.allowed = allowed
    path = "/api/ops/closing.history" + query.format(day=recorded_closing)
    status, raw = call(env.server, "GET", path, cookie=env.cookie)
    row, = json.loads(raw)["items"]
    assert status == 200 and row["unconfirmed"] == unconfirmed and row["uncounted"] == uncounted
    entry, = _closing_access(env, "history")
    assert entry["patients"] == projects and entry["outcome"] == "ok"
    assert not any(text in str(entry) for text in ("合成 花子", "合成記録"))


def test_closing_history_fortnight_audits_no_patient(env, recorded_closing):
    status, raw = call(env.server, "GET", f"/api/ops/closing.history?through={recorded_closing}", cookie=env.cookie)
    assert status == 200 and json.loads(raw)["items"][0]["uncounted_count"] == 3
    entry, = _closing_access(env, "history")
    assert entry["patients"] == [] and entry["outcome"] == "ok"


def test_closing_history_keeps_each_patient_searchable_above_log_limit(env):
    projects = list(range(2**63 - 205, 2**63))
    _record_closing(env, [], projects)
    status, raw = call(env.server, "GET", "/api/ops/closing.history", cookie=env.cookie)
    assert status == 200 and json.loads(raw)["items"][0]["uncounted"] == projects
    entries = _closing_access(env, "history")
    assert [pid for entry in entries for pid in entry["patients"]] == projects
    assert all(entry["patients_more"] == 0 for entry in entries)


@pytest.mark.parametrize("route", ["carryover", "history"])
def test_closing_withholds_patient_ids_when_access_log_fails(env, recorded_closing, route):
    blocker = env.server.access_log_dir / "blocked"
    blocker.write_text("synthetic")
    env.server.access_log_dir = blocker
    status, raw = call(env.server, "GET", f"/api/ops/closing.{route}", cookie=env.cookie)
    assert status == 503 and json.loads(raw) == {"error": "access_log_unavailable"}


def _round_receipt(env, command_id, receipt, at, outcome="applied"):
    db = sqlite3.connect(env.live)
    db.execute("INSERT INTO command_receipts VALUES(?,?,?,NULL,?,?,?)",
               (command_id, "ef" * 32, receipt.get("project_id", 1), outcome, json.dumps(receipt), at))
    db.commit()
    db.close()


# Receipts sit inside the overlay's look-back window; T is the client's snapshot time.
T = time.time() - 600


def round_marks(env, since=T):
    return call(env.server, "GET", f"/api/ops/round.marks?message_ids=100&since={since}", cookie=env.cookie)


def test_round_marks_overlay_reads_only_applied_receipts(env):
    command = "72345678-1234-4234-8234-123456789abc"
    # A direct row in the feature table is intentionally ignored: this endpoint's live-ledger boundary is command_receipts.
    db = sqlite3.connect(env.live)
    db.execute("INSERT INTO round_confirmations(message_id,project_id,actor,state,command_id,at) VALUES(?,?,?,?,?,?)",
               (100, 1, "homecare:99", "confirmed", "82345678-1234-4234-8234-123456789abc", T + 1))
    db.commit()
    db.close()
    status, raw = round_marks(env)
    assert status == 200 and json.loads(raw)["items"] == [{"message_id": 100, "confirmations": []}]
    _round_receipt(env, command, {"outcome": "applied", "record": "round_confirmations", "message_id": 100,
                                  "state": "confirmed", "actor": "homecare:1", "command_id": command,
                                  "at": T + 2, "project_id": 1}, T + 2)
    status, raw = round_marks(env)
    answer = json.loads(raw)
    assert status == 200
    assert answer["items"][0]["confirmations"] == [{"actor": "homecare:1", "state": "confirmed",
                                                    "command_id": command, "at": T + 2}]
    assert answer["withdrawn"] == []
    status, raw = round_marks(env, since=T + 2.5)
    assert json.loads(raw)["items"][0]["confirmations"] == []


def test_round_marks_reads_no_further_back_than_the_lookback_window(env):
    import local_chat_rounds
    command = "d2345678-1234-4234-8234-123456789abc"
    old = time.time() - local_chat_rounds.MARKS_LOOKBACK_S - 60
    _round_receipt(env, command, {"outcome": "applied", "record": "round_confirmations", "message_id": 100,
                                  "state": "confirmed", "actor": "homecare:1", "command_id": command,
                                  "at": old, "project_id": 1}, old)
    status, raw = round_marks(env, since=0)
    assert status == 200 and json.loads(raw)["items"][0]["confirmations"] == []


def test_round_marks_apply_batch_and_withdrawal_receipts_in_order(env):
    batch = "92345678-1234-4234-8234-123456789abc"
    entry = "a2345678-1234-4234-8234-123456789abc"
    withdraw = "b2345678-1234-4234-8234-123456789abc"
    _round_receipt(env, batch, {"outcome": "applied", "record": "round_confirmations", "state": "confirmed",
                                "actor": "homecare:1", "at": T + 2, "count": 1, "project_id": 1,
                                "entries": [{"message_id": 100, "confirmation_id": 1, "command_id": entry}]}, T + 2)
    status, raw = round_marks(env)
    assert json.loads(raw)["items"][0]["confirmations"][0]["command_id"] == entry
    _round_receipt(env, withdraw, {"outcome": "applied", "record": "round_confirmations", "message_id": 100,
                                   "confirmation_command_id": entry, "withdrawn": True, "project_id": 1}, T + 3)
    status, raw = round_marks(env)
    answer = json.loads(raw)
    assert answer["items"][0]["confirmations"] == []
    assert answer["withdrawn"] == [{"message_id": 100, "command_id": entry}]


def test_round_marks_reports_withdrawal_of_a_confirmation_already_in_the_snapshot(env):
    withdraw = "e2345678-1234-4234-8234-123456789abc"
    snapshot_confirmation = "f2345678-1234-4234-8234-123456789abc"
    _round_receipt(env, withdraw, {"outcome": "applied", "record": "round_confirmations", "message_id": 100,
                                   "confirmation_command_id": snapshot_confirmation, "withdrawn": True,
                                   "project_id": 1}, T + 3)
    answer = json.loads(round_marks(env)[1])
    assert answer["items"][0]["confirmations"] == []
    assert answer["withdrawn"] == [{"message_id": 100, "command_id": snapshot_confirmation}]


def test_round_marks_requires_since_and_scopes_the_receipt_project(env):
    assert round_marks(env, since="")[0] == 400
    command = "c2345678-1234-4234-8234-123456789abc"
    _round_receipt(env, command, {"outcome": "applied", "record": "round_confirmations", "message_id": 100,
                                  "state": "confirmed", "actor": "homecare:1", "command_id": command,
                                  "at": T + 2, "project_id": 1}, T + 2)
    env.server.allowed = {2}
    assert round_marks(env)[0] == 403
    env.server.allowed = None


def test_round_confirm_reruns_the_batch_guard_on_a_payload_the_preview_built(env, tmp_path):
    status, raw = round_preview(env, {"project_id": 1, "item_ids": ["a" * 32]})
    answer = json.loads(raw)
    assert status == 200
    store = ledger.Ledger(str(env.live))
    with store.db:
        store.db.execute("INSERT INTO followup_items(item_id,source_key,kind,project_id,message_id,priority,"
                         "first_seen_at,last_seen_at,opened_at) VALUES(?,?,?,?,?,?,?,?,?)",
                         ("c" * 32, "urgent:100", "urgent", 1, 100, 3, 1000, 1000, 1000))
    store.close()
    env.server.snapshot = ledger.publish_snapshot(str(env.live), str(tmp_path / "data" / "snapshots"))
    status, raw = call(env.server, "POST", "/api/ops/round.confirm",
                       {"payload": answer["payload"], "payload_hash": answer["payload_hash"]}, cookie=env.cookie)
    assert status == 400 and json.loads(raw)["error"] == "batch_forbidden_kind"
    assert not list(env.cmd_int.glob("*.json")) and not list(env.inbox.glob("*.json"))


def test_system_status_homecare_file_counts(tmp_path, monkeypatch):
    import hashlib
    import homecare_catalog
    import homecare_store
    import local_backup
    import local_chat_system

    backups = tmp_path / "backups"
    monkeypatch.setattr(local_backup, "BACKUP_DIR", str(backups))
    monkeypatch.setattr(local_backup, "FILES_BACKUP_DIR", str(backups / "homecare_files"))
    monkeypatch.setattr(local_backup, "HOMECARE_DB", str(tmp_path / "missing.db"))

    handler = SimpleNamespace(server=SimpleNamespace(homecare=str(tmp_path / "missing.db")))
    assert local_chat_system._homecare_files(handler)["available"] is False

    registry = homecare_catalog.registry(["pharmacy"])
    homecare_db = tmp_path / "homecare.db"
    db = homecare_store.connect(homecare_db, registry.modules)
    db.close()
    files_root = tmp_path / "homecare_files"
    files_root.mkdir(mode=0o700)
    digest = hashlib.sha256(b"x").hexdigest()
    (files_root / digest).write_bytes(b"x")  # orphan: no ledger row names it

    handler = SimpleNamespace(server=SimpleNamespace(homecare=str(homecare_db)))
    info = local_chat_system._homecare_files(handler)
    assert info["available"] is True and info["orphan_content"] == 1
    assert info["missing_content"] == 0 and info["last_backup"] is None
    archived = backups / "homecare_files"
    archived.mkdir(parents=True, exist_ok=True)
    (archived / "unrelated.files").write_text("")
    (backups / "homecare-20261102.db").write_bytes(b"copy")
    (backups / "homecare-20261102.db.files").write_text("")
    (backups / "homecare-20261103.db").write_bytes(b"copy")
    (backups / "homecare-20261104.db").symlink_to(backups / "homecare-20261103.db")
    (backups / "homecare-20261103.db.files").symlink_to(backups / "homecare-20261102.db.files")
    info = local_chat_system._homecare_files(handler)
    assert info["days_with_content"] == 1 and info["last_backup"] == "20261103" and info["copy_state"] == "unverified"


def test_statistics_rejects_restricted_sessions_and_returns_only_numbers(env):
    path = "/api/ops/statistics"
    status, raw = call(env.server, "GET", path, cookie=env.cookie)
    assert status == 200
    result = json.loads(raw)
    assert set(result) == {"snapshot", "counts", "coop_labels"}
    assert result["coop_labels"]["enrollment"] and result["coop_labels"]["unavailable"]
    assert result["counts"]["chat_posts"] == 0
    assert result["counts"]["stamp_observed"] == 0
    assert result["counts"]["coop_total"] == 0
    assert result["counts"]["open"] == 1
    assert all(v is None or type(v) in (int, float) for v in result["counts"].values())
    assert "合成 花子" not in raw.decode() and "合成記録" not in raw.decode()
    assert call(env.server, "GET", path + "?project=1", cookie=env.cookie)[0] == 400
    env.server.allowed = {1}
    assert call(env.server, "GET", path, cookie=env.cookie)[0] == 403


def test_statistics_period_endpoint_shape_permissions_and_favorites(env):
    path = "/api/ops/statistics.period?start=2026-12-01&end=2026-12-07"
    status, raw = call(env.server, "GET", path, cookie=env.cookie)
    assert status == 200
    result = json.loads(raw)
    assert set(result) == {"selected", "previous", "current", "choices", "favorites", "favorite_actors", "snapshot"}
    for report in (result["selected"], result["previous"], result["current"]):
        assert set(report) == {"start", "end", "sections", "series", "tables", "missing", "series_coverage", "unavailable"}
    assert result["selected"]["start"] == "2026-12-01" and result["selected"]["end"] == "2026-12-07"
    assert result["previous"]["end"] == "2026-11-30"
    assert result["favorites"] == []
    # The snapshot field is the meta object the shared api() helper generation-checks on every screen.
    assert sorted(result["snapshot"]) == ["generated_at", "generation_id"]
    # Only fixed labels, aggregate values and dates: no fixture name or post text reaches the payload.
    text = raw.decode()
    assert "合成 花子" not in text and "合成記録" not in text and "合成の依頼" not in text
    # The comparison mode shifts the whole window.
    status, raw = call(env.server, "GET", path + "&compare=year", cookie=env.cookie)
    assert status == 200
    assert json.loads(raw)["previous"]["start"] == "2025-12-01"
    # A malformed or incomplete query is a plain 400.
    for bad in ("/api/ops/statistics.period", path + "&compare=daily", path.replace("2026-12-01", "2026-13-01"),
                path + "&filter=patient"):
        assert call(env.server, "GET", bad, cookie=env.cookie)[0] == 400
    # The office report stays closed to room-restricted and to unauthenticated tailnet sessions.
    env.server.allowed = {1}
    assert call(env.server, "GET", path, cookie=env.cookie)[0] == 403
    env.server.allowed = None
    assert call(env.server, "GET", path)[0] == 403
    # Favorites are written through the ledger and shared back in the next report.
    status, raw = call(env.server, "POST", "/api/hc/statistics.favorite",
                       {"section": "訪問日別の実績", "favorite": True}, cookie=env.cookie)
    assert status == 200, raw
    status, raw = call(env.server, "GET", path, cookie=env.cookie)
    assert json.loads(raw)["favorites"] == ["訪問日別の実績"]
    status, raw = call(env.server, "POST", "/api/hc/statistics.favorite",
                       {"section": "訪問日別の実績", "favorite": "yes"}, cookie=env.cookie)
    assert status == 400 and json.loads(raw)["error"] == "invalid_fields"
    status, raw = call(env.server, "POST", "/api/hc/statistics.favorite",
                       {"section": "訪問日別の実績", "favorite": False}, cookie=env.cookie)
    assert status == 200
    status, raw = call(env.server, "GET", path, cookie=env.cookie)
    assert json.loads(raw)["favorites"] == []


def test_cooperation_statistics():
    import homecare_catalog
    import homecare_statistics

    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE pharmacy_cooperation_enrollments(status, contracted, patient_explained,
                                                       professions_explained, initial_document_delivered);
        INSERT INTO pharmacy_cooperation_enrollments VALUES('preparing',0,1,0,0),('ended',0,0,0,0);
        CREATE TABLE pharmacy_cooperation_cases(patient_id, status, urgency, settlement_status);
        INSERT INTO pharmacy_cooperation_cases VALUES(1,'accepted','high','unconfirmed'),
            (1,'reported','high','invoiced'),(2,'cancelled','high','unconfirmed');
    """)
    db.execute("PRAGMA query_only=ON")
    counts = homecare_statistics.office_counts(db, homecare_catalog.registry(["pharmacy"]))
    assert (counts["coop_total"], counts["coop_contract"], counts["coop_patient"]) == (2, 1, 0)
    assert (counts["cases_people"], counts["cases_total"], counts["cases_urgent"]) == (2, 3, 1)
    assert (counts["cases_invoiced"], counts["cases_unconfirmed"]) == (1, 0)
    db.close()


def test_cooperation_statistics_missing_tables_are_empty():
    import homecare_catalog
    import homecare_statistics

    db = sqlite3.connect(":memory:")
    assert homecare_statistics.office_counts(db, homecare_catalog.registry(["pharmacy"])) == {}
    db.close()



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


def test_round_marks_eliminates_existence_oracle_and_requires_audit(env):
    import access_log
    # Out-of-scope message_id with NO receipt still returns 403 (no existence oracle)
    env.server.allowed = {2}
    status, raw = round_marks(env)
    assert status == 403 and json.loads(raw) == {"error": "project_not_allowed"}
    # Allowed message_id records round_marks audit entry
    env.server.allowed = {1}
    status, _raw = round_marks(env)
    assert status == 200
    entries = [e for e in access_log.read(env.server.access_log_dir) if e["kind"] == "round_marks"]
    assert len(entries) == 1 and entries[0]["patients"] == [1]
    # Unwritable access log fails closed with 503
    blocker = env.server.access_log_dir / "blocked"
    blocker.write_text("synthetic")
    env.server.access_log_dir = blocker
    status, raw = round_marks(env)
    assert status == 503 and json.loads(raw) == {"error": "access_log_unavailable"}


def test_round_marks_and_closing_reject_blank_queries_and_missing_live_ledger(env):
    assert call(env.server, "GET", f"/api/ops/round.marks?message_ids=&since={T}", cookie=env.cookie)[0] == 400
    assert call(env.server, "GET", f"/api/ops/round.marks?message_ids=100,,&since={T}", cookie=env.cookie)[0] == 400
    assert call(env.server, "GET", f"/api/ops/round.marks?message_ids=100&since={T}&extra=1", cookie=env.cookie)[0] == 400
    assert call(env.server, "GET", "/api/ops/closing.carryover?blank=", cookie=env.cookie)[0] == 400
    assert call(env.server, "GET", "/api/ops/closing.history?date=", cookie=env.cookie)[0] == 400
    env.server.live_ledger = None
    assert round_marks(env)[0] == 404
    assert call(env.server, "GET", "/api/ops/closing.carryover", cookie=env.cookie)[0] == 404
    assert call(env.server, "GET", "/api/ops/closing.history", cookie=env.cookie)[0] == 404


def test_system_status_requires_unrestricted_scope_and_audit(env):
    import access_log
    status, _raw = call(env.server, "GET", "/api/ops/system.status", cookie=env.cookie)
    assert status == 200
    entries = [e for e in access_log.read(env.server.access_log_dir) if e["kind"] == "system_status"]
    assert len(entries) == 1 and entries[0]["outcome"] == "ok"
    env.server.allowed = {1}
    assert call(env.server, "GET", "/api/ops/system.status", cookie=env.cookie)[0] == 403
    env.server.allowed = None
    blocker = env.server.access_log_dir / "blocked"
    blocker.write_text("synthetic")
    env.server.access_log_dir = blocker
    status, raw = call(env.server, "GET", "/api/ops/system.status", cookie=env.cookie)
    assert status == 503 and json.loads(raw) == {"error": "access_log_unavailable"}


def test_stamp_status_enforces_scope_actor_and_audit(env):
    import access_log
    import homecare_sessions
    import homecare_store

    results = env.cmd_int.parent / "cmd_results"
    results.mkdir(exist_ok=True)
    cid = str(uuid.uuid4())
    # Create a non-admin staff member
    db = homecare_store.connect(env.server.homecare, env.server.homecare_registry.modules)
    try:
        db.execute("INSERT INTO staff(name,tailscale_login,admin,active,version,created_at,updated_at) "
                   "VALUES('合成 一般職員','other@example.invalid',0,1,1,0,0)")
        other_id = db.execute("SELECT staff_id FROM staff WHERE tailscale_login='other@example.invalid'").fetchone()[0]
        token = homecare_sessions.issue_enrollment(db, staff_id=other_id)
        other_cookie, other_staff = homecare_sessions.redeem(
            db, token, "other@example.invalid", registry=env.server.homecare_registry)
    finally:
        db.close()
    (results / f"{cid}.json").write_text(json.dumps({
        "stamp_state": "confirmed", "project_id": 1, "actor": f"homecare:{env.staff['staff_id']}"
    }))
    # Non-admin querying another staff member's stamp receipt -> 403 actor_mismatch
    status, raw = call(env.server, "GET", f"/api/hc/stamp-status?id={cid}",
                       cookie=other_cookie, login="other@example.invalid")
    assert status == 403 and json.loads(raw) == {"error": "actor_mismatch"}
    # Admin (and owner) succeeds and writes audit log
    status, raw = call(env.server, "GET", f"/api/hc/stamp-status?id={cid}", cookie=env.cookie)
    assert status == 200 and json.loads(raw) == {"state": "confirmed"}
    entries = [e for e in access_log.read(env.server.access_log_dir) if e["kind"] == "stamp_status"]
    assert len(entries) == 1 and entries[0]["project_id"] == 1
    # Out-of-scope project_id -> 403 project_not_allowed
    env.server.allowed = {2}
    status, raw = call(env.server, "GET", f"/api/hc/stamp-status?id={cid}", cookie=env.cookie)
    assert status == 403 and json.loads(raw) == {"error": "project_not_allowed"}
    env.server.allowed = None
    # Unwritable access log -> 503
    blocker = env.server.access_log_dir / "blocked"
    blocker.write_text("synthetic")
    env.server.access_log_dir = blocker
    status, raw = call(env.server, "GET", f"/api/hc/stamp-status?id={cid}", cookie=env.cookie)
    assert status == 503 and json.loads(raw) == {"error": "access_log_unavailable"}


_VIEWS = sorted(chat.SNAPSHOT_ROUTES | chat.SCOPED_VIEWS)
# The room views left to local_chat_view.read refuse through its own rules.
_READ_VIEWS = {"context", "timeline", "search", "thread", "senders", "attachments", "evidence"}


def _refusal(env, route, query, **kwargs):
    with pytest.raises(ValueError) as refused:
        chat.response(env.snapshot, {1}, route, query, **kwargs)
    return str(refused.value)


@pytest.mark.parametrize(("name", "value", "views"), [
    ("replies_cursor", "x", {"chats"}), ("messages", "100", {"evidence"}), ("badge", "page", {"followups"}),
    ("side", "1", {"context"}), ("days", "2", {"digest"}), ("limit", "5", {"search-all"}),
    ("facility", "1", {"facility-board"}), ("focus", "1", {"patients"}), ("section", "summary", {"panel"}),
    ("since", "1", {"brief", "panel"}), ("id", "a" * 32, {"item"}), ("item", "a" * 32, {"item"}),
    ("kinds", "task", {"followups"}), ("partial_id", "1&q=1", {"patients", "people"}),
    ("page", "1", {"panel"}), ("role", "x", {"panel"}), ("sort", "waiting", {"patients", "people"}),
    ("filter", "waiting", {"patients", "people"}), ("station", "x", {"patients", "people"})])
def test_a_parameter_of_one_view_is_refused_by_every_other(env, name, value, views):
    for route in _VIEWS:
        if route not in views:
            room = "project=1&" if route in chat.ROOM_ROUTES else ""
            assert _refusal(env, route, f"{room}{name}={value}") == "bad_arguments", route


@pytest.mark.parametrize(("name", "value", "views"), [
    ("project", "1", {"patients", "chats"} | chat.ROOM_ROUTES),
    ("message", "100", {"patients", "panel"} | _READ_VIEWS),
    ("q", "x", {"patients", "people", "sections", "drugs", "drug-search", "search-all", "sources"} | _READ_VIEWS),
    ("cursor", "x", {"patients", "people", "chats", "summaries", "followups", "board", "facility-board", "sources"}
     | _READ_VIEWS)])
def test_a_view_refuses_the_shared_parameters_it_does_not_take(env, name, value, views):
    for route in _VIEWS:
        if route not in views:
            room = "project=1&" if route in chat.ROOM_ROUTES else ""
            assert _refusal(env, route, f"{room}{name}={value}") == "bad_arguments", route


def test_refusals_keep_their_order(env):
    # An unknown view is named before its room is checked. A refused room is named before a bad parameter.
    assert _refusal(env, "nonsense", "project=2") == "unknown_view"
    assert _refusal(env, "counts", "project=2&q=x") == "project_not_allowed"
    assert _refusal(env, "sources", "project=2&message=1") == "project_not_allowed"
    assert _refusal(env, "counts", "q=x") == "bad_arguments"
    # An unresolved display scope is named before the parameters of another view.
    assert _refusal(env, "board", "scope=home&kinds=task") == "bad_scope"
    assert _refusal(env, "people", "scope=home&project=1") == "bad_scope"
    assert _refusal(env, "summaries", "q=" + "x" * (chat.local_chat_view.QUERY_LIMIT + 1)) == "bad_query"
    # A room view reads an empty message as none given. The office views refuse even an empty one.
    assert "open_signals" in chat.response(env.snapshot, {1}, "counts", "project=1&message=")
    assert _refusal(env, "digest", "message=") == "bad_arguments"


@pytest.mark.parametrize(("route", "query"), [
    ("digest", "days=0"), ("digest", "days=8"), ("digest", "days=%EF%BC%91"), ("search-all", "q=x&limit=0"),
    ("search-all", "q=x&limit=99999"), ("facility-board", "facility=0"), ("facility-board", "facility=" + "0" * 19 + "1"),
    ("facility-board", f"facility={2**63}"), ("patients", "focus=0"), ("patients", "focus=-1"),
    ("patients", f"focus={2**63}"), ("patients", "focus=1&cursor=x")])
def test_numbers_outside_their_range_are_refused(env, route, query):
    assert _refusal(env, route, query) == "bad_arguments"

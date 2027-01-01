"""Resident-screen human-approval operations: preview, confirm, receipt lookup and the requests read.

Synthetic only — a real ledger and its published snapshot, never any live data."""
from contextlib import contextmanager
import json
import sqlite3
import time
import uuid
from urllib.parse import quote

import pytest

import ledger
import mcs_local_chat as chat
import stamp_contract
import mcs_util
import request_build
from local_chat_ops_testkit import CREATE, HASH1, HASH2, TAILNET, call, preview
from local_chat_ops_testkit import env as env  # noqa: F401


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


def test_request_hit_reads_only_the_selected_request_and_keeps_the_audit(env, tmp_path):
    import access_log
    path = "/api/requests?project=1&request_id="

    def read(suffix):
        status, raw = call(env.server, "GET", path + suffix, cookie=env.cookie)
        return status, json.loads(raw)

    status, result = read("1")
    assert status == 200 and [r["request_id"] for r in result["items"]] == [1]
    assert result["query"]["request_id"] == 1 and result["next_cursor"] is None
    entries = [entry for entry in access_log.read(env.server.access_log_dir) if entry.get("kind") == "requests"]
    assert [(entry["project_id"], entry["patients"]) for entry in entries] == [(1, [1])]
    assert read("2")[1]["items"] == []
    assert read("1&status=done")[1]["items"] == []
    for suffix in ("", "0", "1&request_id=2", "1&project=2", "-1", "1.0", str(2**63)):
        assert read(suffix) == (400, {"error": "bad_request"})
    env.server.allowed = {2}
    assert read("1") == (400, {"error": "project_not_allowed"})
    env.server.allowed = {1}
    blocker = tmp_path / "blocked"
    blocker.write_text("synthetic")
    env.server.access_log_dir = blocker
    assert read("1") == (503, {"error": "access_log_unavailable"})
    assert not list(env.inbox.glob("*.json"))


def test_request_reads_do_not_treat_a_withdrawn_post_as_unchanged(env, tmp_path):
    import contextlib
    with contextlib.closing(ledger.Ledger(str(env.live))) as store, store.db as db:
        db.execute("UPDATE messages SET body_state='deleted',body_text=NULL WHERE message_id=100")
    env.server.snapshot = ledger.publish_snapshot(str(env.live), str(tmp_path / "data" / "snapshots"))
    for path in ("requests?project=1", "requests?project=1&request_id=1", "ops/requests-all"):
        status, raw = call(env.server, "GET", "/api/" + path, cookie=env.cookie)
        assert status == 200
        assert [(r["request_id"], r["source_state"]) for r in json.loads(raw)["items"]] == [(1, "source_missing")]


def _publish_request_rows(env, tmp_path, count):
    store = ledger.Ledger(str(env.live))
    with store.db:
        store.db.execute("DELETE FROM requests")
        for request_id in range(1, count + 1):
            due_date = None if request_id > 100 or count <= 100 and request_id % 7 == 0 else f"2027-01-{request_id % 5 + 1:02d}"
            assignee = "合成 薬剤師" if request_id % 3 == 0 else "別 職員"
            status = "open" if request_id % 5 else "in_progress"
            store.db.execute(
                "INSERT INTO requests(request_id,project_id,source_message_id,source_hash,title,assignee,due_date,"
                "status,revision,created_at,updated_at) VALUES(?,1,100,?,?,?,?,?,1,?,?)",
                (request_id, HASH1, f"合成依頼{request_id}", assignee, due_date, status, 1000 + request_id, 1000 + request_id))
    env.server.snapshot = ledger.publish_snapshot(str(env.live), str(tmp_path / "data" / "snapshots"))
    store.close()


def _expected_request_order(count, *, active=True, mine=False):
    rows = []
    for request_id in range(1, count + 1):
        due_date = None if request_id > 100 or count <= 100 and request_id % 7 == 0 else f"2027-01-{request_id % 5 + 1:02d}"
        status = "open" if request_id % 5 else "in_progress"
        if active and status not in ("open", "in_progress"):
            continue
        if mine and request_id % 3:
            continue
        rows.append((request_id, due_date))
    return [request_id for request_id, _due in sorted(rows, key=lambda row: (row[1] is None, row[1] or "", -row[0]))]


def _request_page(env, query):
    status, raw = call(env.server, "GET", "/api/ops/requests-all?" + query, cookie=env.cookie)
    return status, json.loads(raw)


def _request_ids(env, query, *, limit=100):
    items, cursor, lengths = [], None, []
    for _page in range(20):
        page_query = query + f"&limit={limit}"
        if cursor:
            page_query += "&cursor=" + quote(cursor, safe="")
        status, result = _request_page(env, page_query)
        assert status == 200
        assert result["truncated"] is bool(result["next_cursor"])
        items.extend(result["items"])
        lengths.append(len(result["items"]))
        cursor = result["next_cursor"]
        if not cursor:
            return [row["request_id"] for row in items], lengths
    raise AssertionError("request pages did not finish")


def test_requests_all_pages_follow_the_same_due_date_order_without_gaps(env, tmp_path):
    expected_lengths = {0: [0], 1: [1], 99: [99], 100: [100], 101: [100, 1], 200: [100, 100], 201: [100, 100, 1]}
    for count in (0, 1, 99, 100, 101, 200, 201):
        _publish_request_rows(env, tmp_path, count)
        ids, lengths = _request_ids(env, "status=active")
        assert ids == _expected_request_order(count)
        assert len(ids) == len(set(ids))
        assert lengths == expected_lengths[count]


def test_requests_all_active_pages_exclude_a_cancelled_row(env, tmp_path):
    _publish_request_rows(env, tmp_path, 101)
    store = ledger.Ledger(str(env.live))
    with store.db:
        store.db.execute("UPDATE requests SET status='cancelled' WHERE request_id=1")
    env.server.snapshot = ledger.publish_snapshot(str(env.live), str(tmp_path / "data" / "snapshots"))
    store.close()
    ids, _lengths = _request_ids(env, "status=active")
    assert ids == [request_id for request_id in _expected_request_order(101) if request_id != 1]
    status, cancelled = _request_page(env, "status=cancelled&limit=100")
    assert status == 200 and [row["request_id"] for row in cancelled["items"]] == [1]


def test_requests_all_uniform_assignee_pages_match_the_reported_boundary(env, tmp_path):
    _publish_request_rows(env, tmp_path, 201)
    store = ledger.Ledger(str(env.live))
    with store.db:
        store.db.execute("UPDATE requests SET assignee='合成 薬剤師',due_date='2027-01-10',status='open'")
    env.server.snapshot = ledger.publish_snapshot(str(env.live), str(tmp_path / "data" / "snapshots"))
    store.close()

    status, first = _request_page(env, "status=active&mine=1&limit=100")
    assert status == 200 and first["truncated"] is True
    assert [row["request_id"] for row in first["items"]] == list(range(201, 101, -1))
    status, second = _request_page(env, "status=active&mine=1&limit=100&cursor=" + quote(first["next_cursor"], safe=""))
    assert status == 200 and second["truncated"] is True
    assert [row["request_id"] for row in second["items"]] == list(range(101, 1, -1))
    status, third = _request_page(env, "status=active&mine=1&limit=100&cursor=" + quote(second["next_cursor"], safe=""))
    assert status == 200 and third["truncated"] is False
    assert [row["request_id"] for row in third["items"]] == [1]

    status, wide = _request_page(env, "status=active&mine=1&limit=200")
    assert status == 200 and wide["truncated"] is True
    assert [row["request_id"] for row in wide["items"]] == list(range(201, 1, -1))
    status, last = _request_page(env, "status=active&mine=1&limit=200&cursor=" + quote(wide["next_cursor"], safe=""))
    assert status == 200 and last["truncated"] is False
    assert [row["request_id"] for row in last["items"]] == [1]


def test_requests_all_assignee_filter_pages_without_skipping_mismatched_rows(env, tmp_path):
    _publish_request_rows(env, tmp_path, 201)
    ids, lengths = _request_ids(env, "status=active&mine=1", limit=10)
    assert ids == _expected_request_order(201, mine=True)
    assert len(ids) == len(set(ids)) and lengths[-1] <= 10
    explicit, _lengths = _request_ids(env, "status=active&assignee=" + quote("合成 薬剤師"), limit=10)
    assert explicit == ids


def test_requests_all_pages_keep_one_snapshot_query_per_page(env, tmp_path, monkeypatch):
    _publish_request_rows(env, tmp_path, 201)
    statements = []
    original = chat.ChatHandler._view

    @contextmanager
    def counting_view(handler):
        with original(handler) as view:
            view.db.set_trace_callback(statements.append)
            yield view

    monkeypatch.setattr(chat.ChatHandler, "_view", counting_view)
    # 旧画面が続きの位置を使わず初回だけを読んでも、取得量と順序は同じ。
    status, legacy = _request_page(env, "status=active")
    assert status == 200 and legacy["truncated"]
    assert [row["request_id"] for row in legacy["items"]] == _expected_request_order(201)[:100]
    initial, = [sql for sql in statements if "FROM requests r" in sql]
    assert "LIMIT 101" in initial
    statements.clear()
    _ids, lengths = _request_ids(env, "status=active")
    reads = [sql for sql in statements if "FROM requests r" in sql]
    assert len(reads) == len(lengths) == 3
    assert reads[0] == initial and all("LIMIT 101" in sql for sql in reads)
    assert all("JOIN patients p" in sql and "LEFT JOIN messages m" in sql for sql in reads)

    statements.clear()
    _ids, lengths = _request_ids(env, "status=active&mine=1", limit=10)
    reads = [sql for sql in statements if "FROM requests r" in sql]
    assert len(reads) == len(lengths) == 7


def test_requests_all_continuation_is_bound_to_filters_scope_and_snapshot(env, tmp_path):
    _publish_request_rows(env, tmp_path, 201)
    status, first = _request_page(env, "status=active&limit=100")
    assert status == 200 and first["next_cursor"]
    cursor = quote(first["next_cursor"], safe="")
    for changed in ("status=open&limit=100", "status=active&mine=1&limit=100", "status=active&limit=50"):
        status, result = _request_page(env, changed + "&cursor=" + cursor)
        assert (status, result) == (400, {"error": "cursor_scope_or_generation_changed"})
    for repeated in ("cursor=", "status=open"):
        status, result = _request_page(env, "status=active&limit=100&cursor=" + cursor + "&" + repeated)
        assert (status, result) == (400, {"error": "bad_request"})
    status, mine = _request_page(env, "status=active&mine=1&limit=10")
    assert status == 200 and mine["next_cursor"]
    status, result = _request_page(env, "status=active&assignee=" + quote("合成 薬剤師") +
                                  "&limit=10&cursor=" + quote(mine["next_cursor"], safe=""))
    assert (status, result) == (400, {"error": "cursor_scope_or_generation_changed"})
    for scope in ({1}, set()):
        env.server.allowed = scope
        status, result = _request_page(env, "status=active&limit=100&cursor=" + cursor)
        assert (status, result) == (400, {"error": "cursor_scope_or_generation_changed"})
    assert _request_page(env, "status=active&limit=100") == (200, {"items": [], "truncated": False, "next_cursor": None})
    env.server.allowed = None
    store = ledger.Ledger(str(env.live))
    with store.db:
        store.db.execute("UPDATE requests SET status='cancelled' WHERE request_id=1")
    env.server.snapshot = ledger.publish_snapshot(str(env.live), str(tmp_path / "data" / "snapshots"))
    store.close()
    status, result = _request_page(env, "status=active&limit=100&cursor=" + cursor)
    assert (status, result) == (400, {"error": "cursor_scope_or_generation_changed"})
    for malformed in ("x", quote("AAAA.x", safe="")):
        status, result = _request_page(env, "status=active&limit=100&cursor=" + malformed)
        assert (status, result) == (400, {"error": "bad_request"})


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


def test_projectless_operation_receipts_answer_only_an_office_wide_admin(env):
    import homecare_sessions
    import homecare_store

    path = _stored_receipt(env, "62345678-1234-4234-8234-123456789abc", {
        "outcome": "applied", "error": None, "project_id": None, "backup": "/synthetic/backup/path"})
    # The office-wide admin who may launch a settings change or the daily closing reads its outcome,
    # and the answer never carries the command's content beyond its outcome fields.
    status, raw = call(env.server, "GET", path, cookie=env.cookie)
    assert status == 200 and json.loads(raw)["receipt"]["outcome"] == "applied"
    assert b"synthetic/backup" not in raw
    # A non-admin staff member cannot.
    db = homecare_store.connect(env.server.homecare, env.server.homecare_registry.modules)
    try:
        db.execute("INSERT INTO staff(name,tailscale_login,admin,active,version,created_at,updated_at) "
                   "VALUES('合成 一般職員','other@example.invalid',0,1,1,0,0)")
        other_id = db.execute("SELECT staff_id FROM staff WHERE tailscale_login='other@example.invalid'").fetchone()[0]
        token = homecare_sessions.issue_enrollment(db, staff_id=other_id)
        other_cookie, _staff = homecare_sessions.redeem(
            db, token, "other@example.invalid", registry=env.server.homecare_registry)
    finally:
        db.close()
    status, raw = call(env.server, "GET", path, cookie=other_cookie, login="other@example.invalid")
    assert status == 403 and json.loads(raw)["error"] == "forbidden" and b"synthetic/backup" not in raw
    # A scope-restricted session cannot, even for an admin.
    env.server.allowed = {2}
    status, raw = call(env.server, "GET", path, cookie=env.cookie)
    assert status == 403 and json.loads(raw)["error"] == "forbidden"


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


@pytest.fixture(scope="module")
def _refusal_seed() -> list[bytes]:
    # Keep only the verified bytes. Each case owns its file, including the first.
    return []


@pytest.fixture
def refusal_env(request, tmp_path, _refusal_seed):
    """Only for arguments that must be rejected before any read."""
    from contextlib import closing
    from pathlib import Path
    from types import SimpleNamespace
    from unittest.mock import Mock, patch

    if _refusal_seed:
        image, = _refusal_seed
    else:
        source = request.getfixturevalue("env").snapshot
        assert isinstance(source, str) and source
        image = Path(source).read_bytes()

    target = tmp_path / "refusal" / "data" / "snapshots" / "ledger-snapshot.db"
    target.parent.mkdir(parents=True)
    with target.open("xb") as dest:
        written = dest.write(image)
    assert written == len(image)
    if not _refusal_seed:
        with closing(chat.View(str(target))) as view:
            assert [tuple(row) for row in view.db.execute("PRAGMA quick_check")] == [("ok",)]
        _refusal_seed.append(image)

    # A read that gets caught and translated back to bad_arguments must still fail.
    blocked = Mock(side_effect=AssertionError)
    with (patch.multiple(chat, View=blocked, _generation_meta=blocked),
          patch.multiple(chat.local_chat_view, sections=blocked, drugs=blocked)):
        yield SimpleNamespace(snapshot=str(target))
    blocked.assert_not_called()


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
def test_a_parameter_of_one_view_is_refused_by_every_other(refusal_env, name, value, views):
    for route in _VIEWS:
        if route not in views:
            room = "project=1&" if route in chat.ROOM_ROUTES else ""
            assert _refusal(refusal_env, route, f"{room}{name}={value}") == "bad_arguments", route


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
def test_numbers_outside_their_range_are_refused(refusal_env, route, query):
    assert _refusal(refusal_env, route, query) == "bad_arguments"

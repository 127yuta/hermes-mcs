"""Resident operations on round marks and the daily closing: preview, confirm, history and audit."""
import json
import sqlite3
import time

import pytest

import ledger
import mcs_util
from local_chat_ops_testkit import HASH1, call
from local_chat_ops_testkit import env as env  # noqa: F401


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
    items = [dict(zip(("message_id", "project_id", "patient_name", "posted_at_ts"), (mid, *shown[mid])),
                  organization=None, profession=None, patient_id=None, member_review=None)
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

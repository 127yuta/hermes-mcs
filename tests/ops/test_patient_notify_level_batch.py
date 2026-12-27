"""One reviewed command that changes the notification level of many rooms, or of none. Synthetic ledger only."""
import json
import uuid

import pytest

import ledger
import mcs_requests
from local_chat_ops_testkit import call
from local_chat_ops_testkit import env as env  # noqa: F401
from operation_contract import NOTIFY_LEVEL_BATCH_MAX

PREVIEW, CONFIRM = "/api/ops/notify-level-batch.preview", "/api/ops/notify-level-batch.confirm"


def entry(project, change=0):
    return {"project_id": project, "expected_change_id": change}


def command(*entries, **fields):
    return {"version": 1, "cmd": "ops.patient_notify_level_batch", "command_id": str(uuid.uuid4()),
            "actor": "synthetic-staff", "human_confirmed": True, "project_id": entries[0]["project_id"],
            "entries": list(entries), "level": "digest_only", "reason": "合成の理由", **fields}


@pytest.fixture
def store(tmp_path):
    store = ledger.Ledger(str(tmp_path / "ledger.db"))
    for project in (1, 2, 3):
        store.ensure_patient(project)
    yield store
    store.close()


def levels(store):
    return [tuple(row) for row in store.db.execute(
        "SELECT project_id,level,reason FROM patient_notify_levels ORDER BY change_id")]


def test_a_batch_applies_once_and_its_receipt_names_every_room(store):
    request = command(entry(1), entry(2), review_after_days=14)
    first = mcs_requests.apply_command(store, request)
    assert mcs_requests.apply_command(store, request) == first
    assert first["outcome"] == "applied" and first["count"] == 2
    assert [row["project_id"] for row in first["entries"]] == [1, 2]
    assert levels(store) == [(1, "digest_only", "合成の理由"), (2, "digest_only", "合成の理由")]


@pytest.mark.parametrize(("last", "error"), [(entry(99), "project_not_found"), (entry(3), "notify_level_changed")])
def test_one_refused_room_changes_no_room_and_is_named(store, last, error):
    assert mcs_requests.apply_command(store, command(entry(3), level="reduced"))["outcome"] == "applied"
    before = levels(store)
    result = mcs_requests.apply_command(store, command(entry(1), entry(2), last))
    assert (result["outcome"], result["error"]) == ("rejected", error)
    assert result["entries"] == [{"project_id": last["project_id"], "error": error}]
    assert levels(store) == before


def test_a_failure_while_writing_rolls_back_the_rooms_already_changed(store):
    store.db.execute("CREATE TRIGGER synthetic_failure BEFORE INSERT ON patient_notify_levels "
                     "WHEN NEW.project_id=2 BEGIN SELECT RAISE(ABORT,'synthetic'); END")
    with pytest.raises(Exception, match="synthetic"):
        mcs_requests.apply_command(store, command(entry(1), entry(2)))
    assert levels(store) == []


@pytest.mark.parametrize(("change", "error"), [
    ({"human_confirmed": False}, "human_confirmation_required"), ({"reason": " "}, "bad_reason"),
    ({"entries": []}, "bad_entries"), ({"entries": [entry(1), entry(1)]}, "duplicate_entry"),
    ({"quiet_guard": ""}, "bad_entries"), ({"project_id": 2}, "bad_entries"), ({"level": "silent"}, "bad_notify_level"),
    ({"entries": [entry(n + 1) for n in range(NOTIFY_LEVEL_BATCH_MAX + 1)]}, "bad_entries"),
])
def test_a_command_without_a_person_a_reason_or_exact_rooms_is_refused(store, change, error):
    result = mcs_requests.apply_command(store, command(entry(1), **change))
    assert (result["outcome"], result["error"]) == ("rejected", error)
    assert levels(store) == []


def publish(env, *statements):
    store = ledger.Ledger(str(env.live))
    with store.db:
        for statement in statements:
            store.db.execute(statement)
    env.server.snapshot = ledger.publish_snapshot(str(env.live), str(env.live.parent / "snapshots"))
    store.close()


@pytest.fixture
def rooms(env):  # noqa: F811
    publish(env, "INSERT INTO patients(project_id,patient_name,fetch_state) VALUES(2,'合成 太郎','complete')",
            "INSERT INTO patient_notify_levels(project_id,level,actor,reason,changed_at) VALUES(2,'reduced','x','合成',1)")
    return env


def post(env, path, body, **kw):  # noqa: F811
    status, raw = call(env.server, "POST", path, body, cookie=env.cookie, **kw)
    return status, json.loads(raw)


BODY = {"project_ids": [1, 2], "level": "digest_only", "reason": "合成の理由", "review_after_days": 30}


def test_the_preview_lists_every_room_and_the_confirm_queues_exactly_that(rooms):
    status, preview = post(rooms, PREVIEW, BODY)
    assert status == 200
    assert preview["rooms"] == [{"project_id": 1, "patient_name": "合成 花子", "notify_level": None},
                                {"project_id": 2, "patient_name": "合成 太郎", "notify_level": "reduced"}]
    assert list(rooms.inbox.iterdir()) == []
    reviewed = {"payload": preview["payload"], "payload_hash": preview["payload_hash"]}
    altered = {**reviewed, "payload": {**preview["payload"], "level": "all"}}
    assert post(rooms, CONFIRM, altered)[0] == 400
    assert list(rooms.inbox.iterdir()) == []
    status, answer = post(rooms, CONFIRM, reviewed)
    assert status == 200 and answer["operation"] == "patient_notify_level_batch"
    queued, = rooms.inbox.glob("*.json")
    assert json.loads(queued.read_text())["entries"] == preview["payload"]["entries"]


def test_a_level_changed_after_the_preview_stops_the_whole_batch(rooms):
    _, preview = post(rooms, PREVIEW, BODY)
    publish(rooms, "INSERT INTO patient_notify_levels(project_id,level,actor,reason,changed_at) VALUES(1,'all','x','合成',2)")
    status, answer = post(rooms, CONFIRM, {"payload": preview["payload"], "payload_hash": preview["payload_hash"]})
    assert status >= 400 and answer["error"] == "notify_level_changed"
    assert list(rooms.inbox.glob("*.json")) == []


def test_one_room_outside_the_scope_refuses_the_preview_and_the_confirm(rooms):
    _, preview = post(rooms, PREVIEW, BODY)
    rooms.server.allowed = {1}
    assert post(rooms, PREVIEW, BODY)[0] >= 400
    assert post(rooms, CONFIRM, {"payload": preview["payload"], "payload_hash": preview["payload_hash"]})[0] >= 400
    assert list(rooms.inbox.glob("*.json")) == []


@pytest.mark.parametrize("change", [{"project_ids": []}, {"project_ids": [1, 1]}, {"project_ids": [1, 99]},
                                    {"reason": " "}, {"level": "silent"}, {"project_id": 1},
                                    {"quiet_checks": ["a" * 64]}, {"quiet_checks": [None, None]}])
def test_an_inexact_batch_has_no_preview(rooms, change):
    assert post(rooms, PREVIEW, {**BODY, **change})[0] == 400


def test_without_a_staff_session_nothing_is_previewed(rooms):
    assert call(rooms.server, "POST", PREVIEW, BODY)[0] >= 400


def test_a_quiet_change_never_creates_a_missing_office_database(store, tmp_path):
    receipt = mcs_requests.apply_command(store, command(entry(1), quiet_guard="a" * 64))
    assert receipt["error"] == "quiet_room_changed" and levels(store) == []
    assert not (tmp_path / "homecare.db").exists()

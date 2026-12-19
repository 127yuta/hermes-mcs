"""Feedback preview input validation on staff-notification dismissal (synthetic only).

A list-shaped ``signal_key`` in the preview body must answer 400 bad_request like every other
validation failure, never an uncaught TypeError from the unhashable dict lookup."""
from contextlib import contextmanager
import sqlite3
from types import SimpleNamespace

import pytest

import homecare_catalog
import homecare_store
import local_chat_notifications


@pytest.fixture
def env(tmp_path):
    registry = homecare_catalog.registry(("pharmacy",))
    hc_path = tmp_path / "homecare.db"
    db = homecare_store.connect(hc_path, registry.modules)
    import homecare_records as records
    staff_id = records.create(db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]},
                              actor=None, registry=registry)["staff_id"]
    with db:
        nid = db.execute(
            "INSERT INTO staff_notifications(recipient_staff_id,category,severity,title,os_title,entity_type,"
            "entity_id,project_id,mcs_message_id,dedupe_key,created_at) "
            "VALUES(?,'mcs_urgent','urgent','【緊急MCS】合成','合成','mcs_message',100,1,100,'mcs:1:100',1000)",
            (staff_id,)).lastrowid
    db.close()
    inbox = tmp_path / "cmd"
    inbox.mkdir()
    # The snapshot-side database only needs the artifacts table the signal scan reads.
    view_db = sqlite3.connect(":memory:")
    view_db.row_factory = sqlite3.Row
    view_db.execute(
        "CREATE TABLE artifacts(artifact_id INTEGER PRIMARY KEY, kind TEXT, project_id INTEGER,"
        " message_id INTEGER, content TEXT, model TEXT, meta TEXT, created_at REAL)")
    server = SimpleNamespace(tailnet_host="synthetic-ts.example", command_inbox=inbox, homecare=hc_path,
                             homecare_registry=registry, allowed=None, access_log_dir=tmp_path)
    yield SimpleNamespace(server=server, staff_id=staff_id, notification_id=nid, view_db=view_db)
    view_db.close()


def preview(env, body):
    handler = SimpleNamespace(server=env.server, user={"staff_id": env.staff_id}, device_policy=None,
                              login="synthetic@example.invalid")
    sent, errors, answers = [], [], []
    handler._send = lambda *args: sent.append(args)
    handler._error = lambda status, code: errors.append((status, code))
    handler._json = lambda status, data, **kw: answers.append((status, data))
    handler._csrf_ok = lambda *a, **kw: True
    handler._audit = lambda *a, **kw: True

    @contextmanager
    def view():
        yield SimpleNamespace(db=env.view_db)

    handler._view = view
    local_chat_notifications.feedback_preview(handler, body)
    return sent, errors, answers


def _dismiss_body(env, signal_key):
    return {"notification_id": env.notification_id, "operation": "dismiss", "signal_key": signal_key,
            "reason_code": "false_positive", "reason": "合成の却下理由"}


def test_a_list_signal_key_is_a_bad_request_not_a_type_error(env):
    sent, errors, answers = preview(env, _dismiss_body(env, ["synthetic-key"]))
    assert errors == [(400, "bad_request")]
    assert not answers


def test_other_non_string_signal_keys_are_bad_requests(env):
    for bad in (123, {"key": "x"}, ["a"], None):
        if bad is None:
            continue  # missing key is the signal_not_open path, covered below
        sent, errors, answers = preview(env, _dismiss_body(env, bad))
        assert errors == [(400, "bad_request")], bad


def test_a_string_signal_key_without_an_open_signal_is_signal_not_open(env):
    sent, errors, answers = preview(env, _dismiss_body(env, "synthetic-key"))
    assert errors == [(400, "signal_not_open")]

"""Regression tests for the care-board ops review fixes. Synthetic data only."""
import json
import os
from contextlib import closing, contextmanager
from email.message import Message
from io import BytesIO
import shutil
import sqlite3
import signal
import threading
import time
from types import SimpleNamespace
from urllib.parse import quote

import pytest

import homecare_catalog
import homecare_mcs_import
import homecare_store
import ledger
import local_chat_files
import local_chat_homecare
import local_chat_previews
import local_chat_requests
import mcs_local_chat as chat
import tailnet_client

REGISTRY = homecare_catalog.registry(["pharmacy"])


# ---------- fix 1: a short write never publishes a truncated resident CSRF key ----------


def test_a_short_write_never_publishes_a_truncated_csrf_key(tmp_path, monkeypatch):
    folder = tmp_path / "data"
    folder.mkdir(mode=0o700)
    sock = folder / "local-chat.sock"
    key = folder / "local-chat.sock.csrf"
    real_write = os.write

    def short_write(fd, data):
        # A interrupted device write: fewer bytes than requested, no error.
        return real_write(fd, data[: len(data) - 1])

    monkeypatch.setattr(chat.os, "write", short_write)
    secret, fell_back = chat._load_resident_csrf_key(sock, "workspace")
    assert fell_back is True and isinstance(secret, str) and secret
    # The truncated write was never linked into place, and no temporary name remains.
    assert not key.exists()
    assert not [p.name for p in folder.iterdir() if p.name.endswith(".tmp")]
    # The next launch is not stuck with the partial key either: it retries the publish.
    monkeypatch.setattr(chat.os, "write", real_write)
    shared, fell_back = chat._load_resident_csrf_key(sock, "workspace")
    assert fell_back is False and key.exists() and key.stat().st_size == chat.CSRF_KEY_BYTES
    assert chat._load_resident_csrf_key(sock, "workspace") == (shared, False)


# ---------- fix 2: import failure counters advance only on a decided ingest outcome ----------


def _server_units(snapshot):
    """A ChatServer shell with only the attributes the failure accounting reads."""
    server = chat.ChatServer.__new__(chat.ChatServer)
    server._status_lock = threading.Lock()
    server._import_failures = 0
    server._import_failing_since = None
    server._http_5xx = 0
    server._handler_errors = 0
    server._service_errors = 0
    server.snapshot = snapshot
    # The service loop's idle-exit check reads these on every pass.
    server.tailnet_host = None
    server._on_idle_exit = None
    server._idle_exit_triggered = False
    return server


def _published_file(tmp_path):
    path = tmp_path / "ledger-snapshot.db"
    path.write_bytes(b"synthetic")
    return path


def test_import_failures_count_only_decided_outcomes(tmp_path):
    server = _server_units(str(_published_file(tmp_path)))
    server.record_import_outcome(False, now=1000.0)
    server.record_import_outcome(False, now=1010.0)
    assert server._import_failures == 2
    assert server._import_failing_since == 1000.0
    server.record_import_outcome(True, now=1020.0)
    assert server._import_failures == 0 and server._import_failing_since is None
    server.record_import_outcome(False, now=1030.0)
    assert server._import_failures == 1 and server._import_failing_since == 1030.0


def test_first_day_import_failure_is_not_counted(tmp_path):
    # Before the first publication there is nothing to import: a missing snapshot
    # with no publish marker is the first day, not a failure streak.
    server = _server_units(str(tmp_path / "snapshots" / "ledger-snapshot.db"))
    server.record_import_outcome(False, now=1000.0)
    server.record_import_outcome(False, now=1010.0)
    assert server._import_failures == 0 and server._import_failing_since is None


def test_status_snapshot_never_counts_a_failure(tmp_path):
    server = _server_units(str(_published_file(tmp_path)))
    server.started_at = 500.0
    server.https_gateway = None
    server.https_identity = None
    server.read_only = False
    server.build = None
    server.csrf_key_fallback = False
    server.patient_import = SimpleNamespace(state={"state": "unavailable"})
    for tick in range(5):
        snap = server.status_snapshot(now=1000.0 + tick)
        assert snap["patient_import"]["state"] == "unavailable"
    # A status write decides nothing: reading the unavailable state never counted it again.
    assert server._import_failures == 0 and server._import_failing_since is None
    server.record_import_outcome(False, now=1000.0)
    snap = server.status_snapshot(now=1001.0)
    assert snap["patient_import"]["consecutive_failures"] == 1
    assert snap["patient_import"]["failing_since"] == 1000.0


def test_a_failed_service_pass_is_counted_and_does_not_stop_later_passes(tmp_path, monkeypatch):
    server = _server_units(str(_published_file(tmp_path)))
    calls = []
    monkeypatch.setattr(chat.hc, "background_sync", lambda _server: calls.append("sync"))

    class FailingImport:
        state = {"state": "unavailable"}

        def refresh(self):
            calls.append("refresh")
            raise sqlite3.OperationalError("database is locked")

    server.patient_import = FailingImport()
    server.write_status = lambda force=False: False
    for _ in range(2):
        server.run_service_pass()
    assert calls == ["refresh", "sync", "refresh", "sync"]
    assert server._service_errors == 2


def test_a_blocked_service_pass_does_not_block_the_service_thread_or_shutdown(tmp_path, monkeypatch):
    server = _server_units(str(_published_file(tmp_path)))
    server._service_stop = threading.Event()
    server._service_thread_lock = threading.Lock()
    server._service_thread = None
    monkeypatch.setattr(chat, "SERVICE_TICK_SECONDS", 0.01)
    started, release = threading.Event(), threading.Event()

    def blocked_pass():
        started.set()
        release.wait(5)

    server.run_service_pass = blocked_pass
    before = time.monotonic()
    thread = server.start_service_thread()
    assert started.wait(2), "the service pass never started"
    assert time.monotonic() - before < 1, "starting the service thread itself waited for the pass"
    server.stop_service_thread(timeout=0.02)
    assert thread.is_alive(), "a database operation still inside the pass is not killed by shutdown"
    release.set()
    thread.join(2)
    assert not thread.is_alive()


def test_an_unexpected_service_pass_failure_does_not_kill_the_service_thread(tmp_path, monkeypatch):
    server = _server_units(str(_published_file(tmp_path)))
    server._service_stop = threading.Event()
    server._service_thread_lock = threading.Lock()
    server._service_thread = None
    monkeypatch.setattr(chat, "SERVICE_TICK_SECONDS", 0.01)
    calls, recovered = 0, threading.Event()

    def unstable_pass():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("synthetic service failure")
        recovered.set()

    server.run_service_pass = unstable_pass
    thread = server.start_service_thread()
    assert recovered.wait(2), "one unexpected pass failure killed the service thread"
    server.stop_service_thread()
    assert not thread.is_alive()
    assert server._service_errors == 1


def test_request_import_retries_are_throttled_after_a_published_import_failure(tmp_path):
    server = SimpleNamespace(snapshot=tmp_path / "snapshots" / "ledger-snapshot.db", allowed=None,
                             homecare=tmp_path / "homecare.db", homecare_registry=REGISTRY, read_only=False,
                             record_import_outcome=lambda _ok: None)
    watcher = local_chat_homecare.PatientImport(server)
    watcher.request_failed = True
    watcher.request_retry_at = time.monotonic() + 60
    with pytest.raises(sqlite3.OperationalError, match="patient_import_unavailable"):
        watcher.refresh(on_request=True)


# ---------- fixes 2+9 integration: PatientImport over published generations ----------


def _import_env(tmp_path):
    homecare_path = tmp_path / "homecare.db"
    db = homecare_store.connect(homecare_path, REGISTRY.modules)
    db.close()
    source = tmp_path / "ledger.db"
    destination = tmp_path / "snapshots"
    outcomes = []
    server = SimpleNamespace(snapshot=destination / "ledger-snapshot.db", allowed=None,
                             homecare=homecare_path, homecare_registry=REGISTRY, read_only=False,
                             record_import_outcome=lambda ok: outcomes.append(ok))
    watcher = local_chat_homecare.PatientImport(server)

    def tick():
        watcher.next_check = 0
        watcher.refresh()

    def publish():
        ledger.publish_snapshot(str(source), str(destination))

    return SimpleNamespace(server=server, watcher=watcher, tick=tick, publish=publish,
                           source=source, destination=destination, outcomes=outcomes,
                           homecare_path=homecare_path)


def _seed_charts(store):
    with store.db:
        store.db.execute("INSERT INTO patients(project_id,karte_id,project_type,patient_name)"
                         " VALUES(1,1,'medical','合成 新規')")


def _imported_patients(homecare_path):
    with closing(homecare_store.connect(homecare_path, REGISTRY.modules)) as db:
        return db.execute("SELECT count(*) FROM patients").fetchone()[0]


def test_patient_import_records_outcomes_only_on_an_attempt(tmp_path):
    env = _import_env(tmp_path)
    # No snapshot yet: the attempt fails and is recorded once per decided outcome.
    env.tick()
    assert env.watcher.state["state"] == "unavailable"
    assert env.outcomes == [False]
    with closing(ledger.Ledger(str(env.source))) as store:
        _seed_charts(store)
        env.publish()
    env.tick()
    assert env.watcher.state["state"] == "ready" and env.watcher.state["created"] == 1
    assert env.outcomes == [False, True]
    # The unchanged generation is not imported again: no attempt means no counted outcome,
    # however often the hourly loop or a heartbeat asks.
    env.tick()
    env.tick()
    assert env.outcomes == [False, True]


def test_a_background_import_failure_does_not_throttle_the_next_request_import(tmp_path, monkeypatch):
    env = _import_env(tmp_path)
    with closing(ledger.Ledger(str(env.source))) as store:
        _seed_charts(store)
        env.publish()

    def fail_once(db, rows, **kw):
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as patcher:
        patcher.setattr(homecare_mcs_import, "sync", fail_once)
        env.tick()
    assert env.watcher.state["state"] == "unavailable"
    assert env.outcomes == [False]
    assert env.watcher.request_failed is False
    # The next interactive read retries the import itself instead of repeating the background failure.
    env.watcher.refresh(on_request=True)
    assert env.watcher.state["state"] == "ready"
    assert env.outcomes == [False, True]


def test_import_rolls_back_when_a_publication_overtakes_it(tmp_path, monkeypatch):
    env = _import_env(tmp_path)
    with closing(ledger.Ledger(str(env.source))) as store:
        _seed_charts(store)
        env.publish()
    snapshot = env.destination / "ledger-snapshot.db"
    assert snapshot.exists()
    real_sync = homecare_mcs_import.sync

    def overtaken_sync(db, rows, **kw):
        # A newer publication atomically replaces the snapshot while this import is inside
        # its write transaction: the same content under a new inode is a new generation.
        replaced = env.destination / "overtaking-copy.db"
        shutil.copyfile(snapshot, replaced)
        os.replace(replaced, snapshot)
        return real_sync(db, rows, **kw)

    with monkeypatch.context() as patcher:
        patcher.setattr(homecare_mcs_import, "sync", overtaken_sync)
        env.tick()
    assert env.watcher.state["state"] == "unavailable"
    assert env.outcomes == [False]
    # The generation check sits inside the same write transaction: the registration that a
    # newer publication overtook was rolled back, not committed.
    assert _imported_patients(env.homecare_path) == 0
    # The retry after the failure imports the current generation normally.
    env.tick()
    assert env.watcher.state["state"] == "ready" and env.watcher.state["created"] == 1
    assert env.outcomes == [False, True]
    assert _imported_patients(env.homecare_path) == 1


# ---------- fix 3: conflicting duplicate Content-Length is a 400 before dispatch ----------


def _bare_handler():
    obj = chat.ChatHandler.__new__(chat.ChatHandler)
    obj.headers = Message()
    obj.command = "GET"
    sent = []
    obj._send = lambda *args: sent.append(args)
    return obj, sent


def test_conflicting_content_lengths_are_rejected_before_dispatch():
    for values in (("5", "6"), ("5, 6",), ("5", "05", "7")):
        obj, sent = _bare_handler()
        for value in values:
            obj.headers.add_header("Content-Length", value)
        assert obj._route() is None
        assert sent and sent[0][0] == 400
        obj, sent = _bare_handler()
        for value in values:
            obj.headers.add_header("Content-Length", value)
        assert obj._route(write=True) is None
        assert sent and sent[0][0] == 400


def test_agreeing_content_lengths_do_not_conflict():
    # One decimal framing, however it is written: duplicates agree, leading zeros
    # agree, and a digit string past the int conversion limit is not an error either.
    huge = "9" * 5000
    for values in (("5",), ("5", "5"), ("5, 5",), ("5", "05"), (huge,), (huge, huge)):
        obj, _sent = _bare_handler()
        for value in values:
            obj.headers.add_header("Content-Length", value)
        assert obj._conflicting_content_length() is False
    obj, _sent = _bare_handler()
    obj.headers.add_header("Content-Length", huge)
    obj.headers.add_header("Content-Length", "8" * 5000)
    assert obj._conflicting_content_length() is True


# ---------- fix 4: a 304 carries no Content-Length ----------


def _send_capture():
    obj = chat.ChatHandler.__new__(chat.ChatHandler)
    obj.server = SimpleNamespace()
    obj.command = "GET"
    obj.wfile = BytesIO()
    headers = []
    obj.send_response = lambda status: headers.append(("_status", status))
    obj.send_header = lambda name, value: headers.append((name, value))
    obj.end_headers = lambda: None
    return obj, headers


def test_not_modified_responses_carry_no_content_length():
    obj, headers = _send_capture()
    obj._send(304, b"")
    assert ("_status", 304) in headers
    assert not any(name.lower() == "content-length" for name, _ in headers)
    obj, headers = _send_capture()
    obj._send(200, b"data")
    assert ("Content-Length", "4") in headers


def test_streamed_responses_carry_their_length_and_close_the_body():
    class Stream:
        length = 7

        def __init__(self):
            self.parts = [b"abc", b"de", b"fg"]
            self.closed = False

        def read(self, _size):
            return self.parts.pop(0) if self.parts else b""

        def close(self):
            self.closed = True

    obj, headers = _send_capture()
    body = Stream()
    obj._send(200, body, "application/pdf")
    assert ("Content-Length", "7") in headers
    assert obj.wfile.getvalue() == b"abcdefg"
    assert body.closed is True


# ---------- fix 5: SIGTERM is translated outside the signal frame ----------


def test_sigterm_callback_runs_outside_the_signal_frame():
    observed, done = [], threading.Event()

    def callback():
        observed.append(threading.current_thread())
        done.set()

    previous = signal.getsignal(signal.SIGTERM)
    with chat._install_sigterm(callback):
        os.kill(os.getpid(), signal.SIGTERM)
        assert done.wait(10), "the SIGTERM translation never ran"
    # The handler itself only writes one pipe byte; the callback runs in the translator.
    assert observed and all(worker is not threading.main_thread() for worker in observed)
    assert signal.getsignal(signal.SIGTERM) is previous


def test_sigterm_inside_event_wait_completes_the_stop():
    # The deadlock this fixes: the stop event's own condition lock is held inside
    # Event.wait when the signal lands, so setting the event in the signal frame
    # never returned. Now the main thread waits while the translator sets it.
    stop = threading.Event()
    observed = []

    def callback():
        observed.append(threading.current_thread())
        stop.set()

    with chat._install_sigterm(callback):
        killer = threading.Thread(target=lambda: os.kill(os.getpid(), signal.SIGTERM), daemon=True)
        killer.start()
        assert stop.wait(10), "the stop event was never set — the shutdown deadlocked"
        killer.join(5)
    assert observed and all(worker is not threading.main_thread() for worker in observed)


def test_sigterm_translation_survives_a_failing_callback():
    done = threading.Event()
    calls = []

    def callback():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("synthetic translation failure")
        done.set()

    with chat._install_sigterm(callback):
        os.kill(os.getpid(), signal.SIGTERM)
        deadline = time.monotonic() + 10
        while not calls and time.monotonic() < deadline:
            time.sleep(0.01)
        assert len(calls) == 1 and not done.is_set()
        # A raised translation does not kill the reader: the next signal still stops the service.
        os.kill(os.getpid(), signal.SIGTERM)
        assert done.wait(10)


# ---------- fix 6: an over-long query field list is a 400, not a handler error ----------


def _requests_handler(db):
    obj = chat.ChatHandler.__new__(chat.ChatHandler)
    obj.server = SimpleNamespace(tailnet_host="unit.test.ts.net", allowed=None)
    obj.user = {"staff_id": 1, "name": "合成 担当"}
    obj._view = lambda: _view_cm(db)
    obj._audit = lambda *args, **kw: True
    sent, jsoned, errors = [], [], []
    obj._send = lambda *args, **kw: sent.append(args)
    obj._json = lambda code, payload: jsoned.append((code, payload))
    obj._error = lambda code, text: errors.append((code, text))
    return obj, sent, jsoned, errors


@contextmanager
def _view_cm(db):
    yield SimpleNamespace(db=db, meta={"generation_id": "synthetic"})


def test_read_all_rejects_excess_query_fields_with_bad_request(tmp_path):
    store = ledger.Ledger(str(tmp_path / "ledger.db"))
    try:
        obj, _sent, _jsoned, errors = _requests_handler(store.db)
        # Eleven repetitions of an otherwise valid field are one over the parse ceiling:
        # a 400 answer, not a ValueError escaping the handler.
        local_chat_requests.read_all(obj, "&".join(["limit=1"] * 11))
        assert errors == [(400, "bad_request")]
    finally:
        store.close()


# ---------- fix 7: the assignee-filtered list stops reading at the page limit ----------


def test_read_all_stops_at_the_limit_without_materializing_the_scope(tmp_path):
    store = ledger.Ledger(str(tmp_path / "ledger.db"))
    try:
        with store.db:
            store.db.execute("INSERT INTO patients(project_id,patient_name) VALUES(1,'合成 患者')")
            for rid in range(1, 4):
                store.db.execute(
                    "INSERT INTO requests(project_id,source_message_id,source_hash,title,assignee,due_date,"
                    "status,revision,created_at,updated_at) VALUES(1,1,'h',?,?,?,'open',1,100,100)",
                    (f"合成依頼{rid}", "合成 担当", f"2026-01-0{rid}"))
            # Sorts after every matching row (latest due date). Its title cannot decode as
            # UTF-8, so materializing it at all fails the whole read — as a fetchall() did.
            store.db.execute(
                "INSERT INTO requests(project_id,source_message_id,source_hash,title,assignee,due_date,"
                "status,revision,created_at,updated_at) VALUES(1,1,'h',CAST(x'fffe' AS TEXT),NULL,"
                "'2026-12-31','open',1,100,100)")
        obj, _sent, jsoned, errors = _requests_handler(store.db)
        local_chat_requests.read_all(obj, "assignee=" + quote("合成 担当") + "&limit=2")
        assert not errors, errors
        assert jsoned and jsoned[0][0] == 200
        payload = jsoned[0][1]
        assert len(payload["items"]) == 2 and payload["truncated"] is True
        assert [item["title"] for item in payload["items"]] == ["合成依頼1", "合成依頼2"]
    finally:
        store.close()


def test_read_all_records_the_filters_it_applied_not_the_query_text(tmp_path):
    store = ledger.Ledger(str(tmp_path / "ledger.db"))
    try:
        obj, _sent, jsoned, errors = _requests_handler(store.db)
        ranges = []
        obj._audit = lambda *args, **kw: ranges.append(kw["channel"]) or True
        for query in ("status=&status=done", "mine=&mine=1", "assignee=%20", "mine=1&assignee=sato",
                      "status=active&assignee=sato"):
            local_chat_requests.read_all(obj, query)
        assert not errors and len(jsoned) == 5
        assert ranges == ["scope=all", "scope=all", "scope=all", "scope=all;mine", "scope=all;status=active;assignee"]
    finally:
        store.close()


# ---------- fix 8: only a downloaded attachment is served ----------


def _attachment_handler(db, root):
    obj = chat.ChatHandler.__new__(chat.ChatHandler)
    obj.server = SimpleNamespace(tailnet_host="unit.test.ts.net", allowed=None)
    obj.user = {"staff_id": 1, "name": "合成 担当"}
    obj._view = lambda: _view_cm(db)
    audits = []
    obj._audit = lambda *args, **kw: audits.append((args, kw)) or True
    obj.audits = audits
    sent, jsoned, errors = [], [], []

    def capture_send(*args, **kw):
        status, data, *rest = args
        if hasattr(data, "read"):
            chunks = []
            while chunk := data.read(4):
                chunks.append(chunk)
            data = b"".join(chunks)
        sent.append((status, data, *rest))

    obj._send = capture_send
    obj._json = lambda code, payload: jsoned.append((code, payload))
    obj._error = lambda code, text: errors.append((code, text))
    return obj, sent, jsoned, errors


def _seed_attachment(store, root, state, *, message_deleted=False):
    data = b"%PDF-1.4 synthetic attachment bytes"
    import hashlib
    digest = hashlib.sha256(data).hexdigest()
    kept = root / "7"
    kept.write_bytes(data)
    with store.db:
        store.db.execute("INSERT INTO patients(project_id,patient_name) VALUES(1,'合成 患者')")
        store.db.execute(
            "INSERT INTO messages(message_id,project_id,sender_name,body_html,body_text,body_state,"
            "content_hash,first_seen,updated_seen) VALUES(1,1,'合成','','',?, 'h',100,100)",
            ("deleted" if message_deleted else "full",))
        store.db.execute(
            "INSERT INTO attachments(attachment_id,message_id,file_id,name,url,local_path,bytes,sha256,state)"
            " VALUES(7,1,'f','synthetic.pdf','',?,?,?,?)",
            (str(kept), len(data), digest, state))
    return kept


def test_a_pruned_attachment_is_not_served_even_while_its_file_remains(tmp_path, monkeypatch):
    monkeypatch.setattr(local_chat_files, "ATTACH_DIR", str(tmp_path))
    store = ledger.Ledger(str(tmp_path / "ledger.db"))
    try:
        # Prune marked the row pruned but the unlink failed: the file is still there,
        # byte- and hash-intact. Retention must still win over the leftover file.
        _seed_attachment(store, tmp_path, "pruned")
        obj, sent, _jsoned, errors = _attachment_handler(store.db, tmp_path)
        local_chat_files.mcs_attachment(obj, "id=7")
        assert errors == [(404, "not_found")] and not sent
    finally:
        store.close()


def test_a_downloaded_attachment_is_still_served(tmp_path, monkeypatch):
    monkeypatch.setattr(local_chat_files, "ATTACH_DIR", str(tmp_path))
    store = ledger.Ledger(str(tmp_path / "ledger.db"))
    try:
        _seed_attachment(store, tmp_path, "downloaded")
        obj, sent, _jsoned, errors = _attachment_handler(store.db, tmp_path)
        local_chat_files.mcs_attachment(obj, "id=7")
        assert not errors
        assert sent and sent[0][0] == 200 and sent[0][1].startswith(b"%PDF-")
        assert sent[0][2] == "application/pdf"
    finally:
        store.close()


def test_an_out_of_scope_attachment_has_the_same_not_found_answer_as_a_missing_one(tmp_path, monkeypatch):
    monkeypatch.setattr(local_chat_files, "ATTACH_DIR", str(tmp_path))
    store = ledger.Ledger(str(tmp_path / "ledger.db"))
    try:
        _seed_attachment(store, tmp_path, "downloaded")
        obj, sent, _jsoned, errors = _attachment_handler(store.db, tmp_path)
        obj.server.allowed = {2}
        local_chat_files.mcs_attachment(obj, "id=7")
        local_chat_files.mcs_attachment(obj, "id=8")
        assert errors == [(404, "not_found"), (404, "not_found")]
        assert not sent
        denial = [kw for _args, kw in obj.audits if kw.get("outcome") == "project_not_allowed"]
        assert len(denial) == 1 and denial[0]["patients"] == [1]
    finally:
        store.close()


def test_an_attachment_of_a_room_whose_permission_was_revoked_is_not_served(tmp_path, monkeypatch):
    monkeypatch.setattr(local_chat_files, "ATTACH_DIR", str(tmp_path))
    store = ledger.Ledger(str(tmp_path / "ledger.db"))
    try:
        _seed_attachment(store, tmp_path, "downloaded")
        for field, value in (("fetch_state", "forbidden"), ("fetch_state", "complete"), ("fetch_reason", "access_revoked")):
            with store.db:
                store.db.execute("UPDATE patients SET fetch_state=NULL, fetch_reason=NULL WHERE project_id=1")
                store.db.execute(f"UPDATE patients SET {field}=? WHERE project_id=1", (value,))
            obj, sent, _jsoned, errors = _attachment_handler(store.db, tmp_path)
            local_chat_files.mcs_attachment(obj, "id=7")
            if field == "fetch_reason" or value == "forbidden":
                assert errors == [(404, "not_found")], (field, value, errors)
                assert not sent
            else:
                assert not errors and sent, (field, value, errors)
    finally:
        store.close()


def test_an_attachment_outside_the_payload_directory_or_without_integrity_is_not_served(tmp_path, monkeypatch):
    monkeypatch.setattr(local_chat_files, "ATTACH_DIR", str(tmp_path))
    store = ledger.Ledger(str(tmp_path / "ledger.db"))
    try:
        kept = _seed_attachment(store, tmp_path, "downloaded")
        wrong = tmp_path / "elsewhere"
        wrong.write_bytes(kept.read_bytes())
        for field, value in (("local_path", str(wrong)), ("sha256", None), ("sha256", ""), ("bytes", None)):
            with store.db:
                store.db.execute("UPDATE attachments SET local_path=?, bytes=?, sha256=? WHERE attachment_id=7",
                                 (str(kept), len(kept.read_bytes()), __import__("hashlib").sha256(kept.read_bytes()).hexdigest()))
                store.db.execute(f"UPDATE attachments SET {field}=? WHERE attachment_id=7", (value,))
            obj, sent, _jsoned, errors = _attachment_handler(store.db, tmp_path)
            local_chat_files.mcs_attachment(obj, "id=7")
            assert errors == [(404, "attachment_unavailable")], (field, value, errors)
            assert not sent
    finally:
        store.close()


# ---------- inline previews: only images, only to the reader of a recorded page ----------

PNG = b"\x89PNG\r\n\x1a\n" + b"synthetic image bytes"


def _store_file(store, kept, data, name):
    import hashlib
    kept.write_bytes(data)
    with store.db:
        store.db.execute("UPDATE attachments SET name=?, bytes=?, sha256=? WHERE attachment_id=7",
                         (name, len(data), hashlib.sha256(data).hexdigest()))


def _seed_image(store, root, data=PNG, name="synthetic.png"):
    """Replace the seeded PDF of attachment 7 by ``data`` under ``name``."""
    kept = _seed_attachment(store, root, "downloaded")
    _store_file(store, kept, data, name)
    return kept


def _preview_handler(db, root, *, resident):
    obj, sent, jsoned, errors = _attachment_handler(db, root)
    obj.server = SimpleNamespace(tailnet_host="unit.test.ts.net" if resident else None, allowed=None,
                                 read_only=False, preview_grants=local_chat_previews.PreviewGrants())
    obj.login = "synthetic@example.test"
    if not resident:
        obj.user = None

    def send(status, data=b"", *rest):
        if hasattr(data, "read"):
            data = b"".join(iter(lambda: data.read(4), b""))
        sent.append((status, data, *rest))

    obj._send = send
    return obj, sent, jsoned, errors


def test_a_normal_launch_previews_a_stored_image_and_nothing_else(tmp_path, monkeypatch):
    monkeypatch.setattr(local_chat_files, "ATTACH_DIR", str(tmp_path))
    store = ledger.Ledger(str(tmp_path / "ledger.db"))
    try:
        _seed_image(store, tmp_path)
        obj, sent, _jsoned, errors = _preview_handler(store.db, tmp_path, resident=False)
        local_chat_files.mcs_attachment_preview(obj, "id=7&project=1")
        assert not errors and sent[0][0] == 200 and sent[0][1] == PNG and sent[0][2] == "image/png"
        assert ("Cache-Control", "no-store") in sent[0][3]
        assert not obj.audits, "a normal launch keeps no access log"
        # The original route stays closed outside the resident mode.
        local_chat_files.mcs_attachment(obj, "id=7")
        assert sent[-1][0] == 404
        for query in ("id=7", "id=7&project=1&message=1", "id=x&project=1", "id=7&project=1&project=1"):
            errors.clear()
            local_chat_files.mcs_attachment_preview(obj, query)
            assert errors == [(400, "bad_request")], query
        for query, allowed in (("id=7&project=2", None), ("id=8&project=1", None), ("id=7&project=1", {2})):
            errors.clear()
            obj.server.allowed = allowed
            local_chat_files.mcs_attachment_preview(obj, query)
            assert errors == [(404, "not_found")], query
        assert len(sent) == 2 and not obj.audits
    finally:
        store.close()


def test_a_preview_is_never_a_pdf_an_oversized_image_or_a_pruned_file(tmp_path, monkeypatch):
    monkeypatch.setattr(local_chat_files, "ATTACH_DIR", str(tmp_path))
    store = ledger.Ledger(str(tmp_path / "ledger.db"))
    try:
        kept = _seed_image(store, tmp_path, b"%PDF-1.4 synthetic", "disguised.png")
        obj, sent, _jsoned, errors = _preview_handler(store.db, tmp_path, resident=False)
        local_chat_files.mcs_attachment_preview(obj, "id=7&project=1")
        assert errors == [(415, "unsupported_media_type")] and not sent
        errors.clear()
        monkeypatch.setattr(local_chat_previews, "MAX_PREVIEW_BYTES", len(PNG) - 1)
        _store_file(store, kept, PNG, "synthetic.png")
        local_chat_files.mcs_attachment_preview(obj, "id=7&project=1")
        assert errors == [(413, "file_too_large")] and not sent
        errors.clear()
        monkeypatch.setattr(local_chat_previews, "MAX_PREVIEW_BYTES", len(PNG))
        with store.db:
            store.db.execute("UPDATE attachments SET state='pruned' WHERE attachment_id=7")
        local_chat_files.mcs_attachment_preview(obj, "id=7&project=1")
        assert errors == [(404, "not_found")] and not sent
    finally:
        store.close()


def test_a_resident_preview_needs_the_grant_of_a_recorded_page(tmp_path, monkeypatch):
    monkeypatch.setattr(local_chat_files, "ATTACH_DIR", str(tmp_path))
    store = ledger.Ledger(str(tmp_path / "ledger.db"))
    try:
        _seed_image(store, tmp_path)
        obj, sent, _jsoned, errors = _preview_handler(store.db, tmp_path, resident=True)
        page = {"items": [{"project_id": 1, "attachment_files": [
            {"attachment_id": 7, "name": "synthetic.png", "state": "downloaded", "bytes": len(PNG)},
            {"attachment_id": 8, "name": "synthetic.pdf", "state": "downloaded", "bytes": 9},
            {"attachment_id": 9, "name": "pending.png", "state": "pending", "bytes": None},
            {"attachment_id": 10, "name": "large.JPG", "state": "downloaded",
             "bytes": local_chat_previews.MAX_PREVIEW_BYTES + 1}]}]}
        local_chat_previews.offer_previews(obj, "timeline", "project=1", page)
        files = page["items"][0]["attachment_files"]
        assert [("preview" in file) for file in files] == [True, False, False, False]
        assert [(args, kw["patients"], kw["outcome"]) for args, kw in obj.audits] == [
            (("view", "mcs_attachment_list"), [1], "ok")], "one record for the page, whatever it shows"
        route, query = files[0]["preview"].split("?")
        assert route == "api/mcs-attachment-preview"
        local_chat_files.mcs_attachment_preview(obj, query)
        assert not errors and sent[0][0] == 200 and sent[0][1] == PNG
        assert len(obj.audits) == 1, "the images of a recorded page are not recorded one by one"
        # Without the grant, with another attachment, as another staff member or on a read-only server: nothing.
        reader, other = obj.user, dict(obj.user, staff_id=2)
        for asked, user, read_only in (("id=7&project=1", reader, False), (query.replace("id=7", "id=8"), reader, False),
                                       (query + "x", reader, False), (query, other, False), (query, reader, True)):
            sent.clear()
            errors.clear()
            obj.user, obj.server.read_only = user, read_only
            local_chat_files.mcs_attachment_preview(obj, asked)
            assert errors == [(404, "not_found")] and not sent, (asked, user, read_only)
        errors.clear()
        obj.user, obj.server.read_only = None, False
        local_chat_files.mcs_attachment_preview(obj, query)
        assert sent == [(403, b"")] and not errors
    finally:
        store.close()


def test_a_page_that_cannot_be_recorded_offers_no_preview(tmp_path):
    store = ledger.Ledger(str(tmp_path / "ledger.db"))
    try:
        def page():
            return {"items": [{"project_id": 1, "attachment_files": [
                {"attachment_id": 7, "name": "synthetic.png", "state": "downloaded", "bytes": 9}]}],
                    "replies": [{"project_id": 2, "attachment_files": [
                        {"attachment_id": 11, "name": "synthetic.webp", "state": "downloaded", "bytes": 9}]}]}
        obj, _sent, _jsoned, _errors = _preview_handler(store.db, tmp_path, resident=True)
        obj._audit = lambda *args, **kw: False
        failed = page()
        local_chat_previews.offer_previews(obj, "chats", "", failed)
        assert failed == page()
        for change in ({"user": None}, {"read_only": True}):
            obj, _sent, _jsoned, _errors = _preview_handler(store.db, tmp_path, resident=True)
            obj.user = change.get("user", obj.user)
            obj.server.read_only = change.get("read_only", False)
            unoffered = page()
            local_chat_previews.offer_previews(obj, "chats", "", unoffered)
            assert unoffered == page() and not obj.audits
        obj, _sent, _jsoned, _errors = _preview_handler(store.db, tmp_path, resident=True)
        both = page()
        local_chat_previews.offer_previews(obj, "chats", "", both)
        # Every patient's column is a cross-patient screen: its record keeps the range and the count, no room.
        record = obj.audits[0][1]
        assert len(obj.audits) == 1 and "patients" not in record
        assert (record["project_id"], record["shown"], record["channel"]) == (None, 2, "scope=all")
        assert "grant=" in both["items"][0]["attachment_files"][0]["preview"]
        assert "grant=" in both["replies"][0]["attachment_files"][0]["preview"]
        # The same screen with an image in one room only still names no room.
        obj, _sent, _jsoned, _errors = _preview_handler(store.db, tmp_path, resident=True)
        one = {"items": page()["items"]}
        local_chat_previews.offer_previews(obj, "chats", "", one)
        record = obj.audits[0][1]
        assert "grant=" in one["items"][0]["attachment_files"][0]["preview"] and "patients" not in record
        assert (record["project_id"], record["shown"], record["channel"]) == (None, 1, "scope=all")
        # One patient's page names its room, and a searched page says so without the search term.
        obj, _sent, _jsoned, _errors = _preview_handler(store.db, tmp_path, resident=True)
        local_chat_previews.offer_previews(obj, "senders", "project=1&q=x", {"items": page()["items"]})
        record = obj.audits[0][1]
        assert (record["project_id"], record["patients"], record["query"]) == (1, [1], True)
        # A normal launch has no staff member and no access log: the loopback page gets plain links.
        obj, _sent, _jsoned, _errors = _preview_handler(store.db, tmp_path, resident=False)
        local_page = page()
        local_chat_previews.offer_previews(obj, "chats", "", local_page)
        assert local_page["items"][0]["attachment_files"][0]["preview"] == "api/mcs-attachment-preview?id=7&project=1"
        assert not obj.audits
        # One post's attachment list names its room in the query.
        listed = {"items": [{"attachment_id": 7, "name": "synthetic.gif", "state": "downloaded", "bytes": 9}]}
        local_chat_previews.offer_previews(obj, "attachments", "project=3&message=1", listed)
        assert listed["items"][0]["preview"] == "api/mcs-attachment-preview?id=7&project=3"
        # A search by sender name is a page of posts too; a read that shows no posts is left alone.
        named, context = page(), page()
        local_chat_previews.offer_previews(obj, "senders", "project=1&q=x", named)
        local_chat_previews.offer_previews(obj, "context", "project=1", context)
        assert "preview" in named["items"][0]["attachment_files"][0] and context == page()
    finally:
        store.close()


def test_a_patient_chart_offers_the_previews_of_its_own_posts(tmp_path):
    store = ledger.Ledger(str(tmp_path / "ledger.db"))
    try:
        def page():
            return {"items": [{"project_id": 1, "attachment_files": [
                {"attachment_id": 7, "name": "synthetic.png", "state": "downloaded", "bytes": 9}]}]}
        obj, _sent, _jsoned, _errors = _preview_handler(store.db, tmp_path, resident=True)
        chart = {"patient": {"patient_id": 5}, "mcs": {"project_id": 1}, "timeline": page()}
        local_chat_previews.offer_sheet_previews(obj, "sheet-timeline", "patient=5&project=1", chart)
        assert "grant=" in chart["timeline"]["items"][0]["attachment_files"][0]["preview"]
        # One patient's chart names its room, as the chart's own read does.
        assert [(args, kw["project_id"], kw["patients"]) for args, kw in obj.audits] == [
            (("view", "mcs_attachment_list"), 1, [1])]
        listed = {"patient_id": 5, "data": {"project_id": 1, "items": [
            {"attachment_id": 7, "name": "synthetic.jpeg", "state": "downloaded", "bytes": 9}]}}
        local_chat_previews.offer_sheet_previews(obj, "sheet-post", "patient=5&project=1&message=2&part=attachments", listed)
        assert listed["data"]["items"][0]["preview"].startswith("api/mcs-attachment-preview?id=7&project=1&grant=")
        # A chart whose room could not be verified carries no page, and no other chart read is touched.
        for route, query, answer in (("sheet-timeline", "patient=5", {"patient": {}, "mcs": {"project_id": None}}),
                                     ("sheet-post", "patient=5&project=1&message=2&part=evidence", {"data": page()}),
                                     ("sheet", "patient=5", {"timeline": page()})):
            before = json.dumps(answer, sort_keys=True)
            local_chat_previews.offer_sheet_previews(obj, route, query, answer)
            assert json.dumps(answer, sort_keys=True) == before, route
        assert len(obj.audits) == 2
        obj._audit = lambda *args, **kw: False
        unrecorded = {"timeline": page()}
        local_chat_previews.offer_sheet_previews(obj, "sheet-timeline", "patient=5&project=1", unrecorded)
        assert unrecorded == {"timeline": page()}
    finally:
        store.close()


def test_a_preview_grant_ends_on_its_own_and_the_oldest_gives_way():
    now = [0.0]
    grants = local_chat_previews.PreviewGrants(clock=lambda: now[0])
    token = grants.issue((1, "a"), [7])
    assert grants.allows(token, (1, "a"), 7)
    assert not grants.allows(token, (1, "a"), 8) and not grants.allows(token, (2, "a"), 7)
    assert not grants.allows("", (1, "a"), 7)
    now[0] = local_chat_previews.PREVIEW_GRANT_SECONDS
    assert not grants.allows(token, (1, "a"), 7)
    first = grants.issue((1, "a"), [7])
    for _ in range(local_chat_previews.PREVIEW_GRANTS):
        last = grants.issue((1, "a"), [7])
    assert not grants.allows(first, (1, "a"), 7) and grants.allows(last, (1, "a"), 7)


# ---------- fix 10: a malformed BackendState is unconfirmed, never a TypeError ----------


def test_malformed_backend_state_is_unconfirmed(monkeypatch):
    host = "mac.example.ts.net"
    for broken in (["Running"], {"state": "Running"}, 7, None):
        monkeypatch.setattr(tailnet_client, "run",
                            lambda *a, **k: SimpleNamespace(returncode=0, stdout=json.dumps({"BackendState": broken})))
        with pytest.raises(tailnet_client.Unconfirmed):
            tailnet_client.current_device(["tailscale"], host)
    monkeypatch.setattr(tailnet_client, "run",
                        lambda *a, **k: SimpleNamespace(returncode=0, stdout=json.dumps({"BackendState": "Starting"})))
    with pytest.raises(tailnet_client.Unconfirmed):
        tailnet_client.current_device(["tailscale"], host)

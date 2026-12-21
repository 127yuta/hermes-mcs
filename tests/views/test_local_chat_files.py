"""Patient-file routes: resident-only upload and serve, CSRF shape, view recording."""
import io
import json
import os
from email.message import Message
from types import SimpleNamespace

import pytest

import homecare_catalog
import homecare_files
import homecare_links
import homecare_records
import homecare_store
import local_chat_files
import local_chat_homecare as hc
import mcs_local_chat as chat

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def ledger(tmp_path):
    db = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    actor = homecare_records.create(db, "staff", {"name": "合成 職員"}, actor=None, registry=REGISTRY)["staff_id"]
    patient = homecare_records.create(db, "patient", {"name": "合成 花子", "phone": "000"},
                                      actor=actor, registry=REGISTRY)["patient_id"]
    db.close()
    return tmp_path / "homecare.db", actor, patient


def _jpeg():
    out = bytearray(b"\xff\xd8")
    out += b"\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    payload = b"secret comment"
    out += b"\xff\xfe" + (len(payload) + 2).to_bytes(2, "big") + payload
    sos = b"\x01\x01\x00\x00\x3f\x00"
    out += b"\xff\xda" + (len(sos) + 2).to_bytes(2, "big") + sos
    out += b"\x11\x22\xff\xd9"
    return bytes(out)


def _handler(ledger_path, staff_id, *, tailnet=True, user=True, csrf="token", body=b"", ctype="application/octet-stream",
             allowed=None):
    obj = chat.ChatHandler.__new__(chat.ChatHandler)
    obj.server = SimpleNamespace(tailnet_host="unit.test.ts.net" if tailnet else None,
                                 csrf=csrf, homecare=str(ledger_path), homecare_registry=REGISTRY, allowed=allowed)
    obj.user = {"staff_id": staff_id} if user else None
    obj.rfile = io.BytesIO(body)
    obj.headers = Message()
    obj.headers["Content-Length"] = str(len(body))
    obj.headers["Content-Type"] = ctype
    obj.headers["Cookie"] = f"{hc.SESSION_COOKIE}=synthetic-browser"
    obj.headers["X-MCS-CSRF"] = hc.browser_csrf("token", "synthetic-browser", obj.user) or "invalid"
    sent, jsoned, errors = [], [], []
    obj._send = lambda *args, **kw: sent.append(args)
    obj._json = lambda code, payload: jsoned.append((code, payload))
    obj._error = lambda code, text: errors.append((code, text))
    return obj, sent, jsoned, errors


def test_upload_stores_the_file_and_strips_metadata(ledger):
    path, actor, patient = ledger
    query = f"patient={patient}&kind=directions&title=%E7%8E%84%E9%96%A2&taken_on="
    obj, sent, jsoned, errors = _handler(path, actor, body=_jpeg())
    local_chat_files.upload(obj, query)
    assert jsoned and jsoned[0][0] == 200 and jsoned[0][1]["ok"] is True
    db = homecare_store.connect(path, REGISTRY.modules)
    rows = homecare_files.of_patient(db, patient)
    assert len(rows) == 1 and rows[0]["kind"] == "directions" and rows[0]["title"] == "玄関"
    stored = (homecare_files.root_for(db) / rows[0]["sha256"]).read_bytes()
    assert b"secret comment" not in stored
    db.close()


def test_upload_keeps_fields_in_body_and_uses_authenticated_staff(ledger):
    path, actor, patient = ledger
    fields = {"patient_id": patient, "kind": "directions", "title": "玄関・入口&出口", "taken_on": "2026-02-18"}
    wire = json.dumps(fields, ensure_ascii=False).encode() + b"\n" + _jpeg()
    obj, sent, jsoned, errors = _handler(path, actor, body=wire)
    local_chat_files.upload(obj, "")
    assert jsoned[0][0] == 200 and not sent and not errors
    db = homecare_store.connect(path, REGISTRY.modules)
    try:
        row, = homecare_files.of_patient(db, patient)
        assert {key: row[key] for key in fields} == fields and row["added_by"] == actor
        assert b"secret comment" not in (homecare_files.root_for(db) / row["sha256"]).read_bytes()
    finally:
        db.close()
    for opts, status in (({"user": False}, 403), ({"tailnet": False}, 404), ({"csrf": "wrong"}, 403)):
        obj, sent, _, _ = _handler(path, actor, body=wire, **opts)
        local_chat_files.upload(obj, "")
        assert sent[0][0] == status and obj.rfile.tell() == 0


def test_upload_is_refused_for_a_patient_outside_the_launch_scope(ledger):
    """#1206: a restricted launch adds files only to the patients of its own rooms."""
    path, actor, patient = ledger
    fields = {"patient_id": patient, "kind": "document", "title": "合成", "taken_on": ""}
    wire = json.dumps(fields).encode() + b"\n" + _jpeg()
    obj, sent, jsoned, errors = _handler(path, actor, body=wire, allowed={11})
    local_chat_files.upload(obj, "")
    assert jsoned and jsoned[0][0] == 400 and jsoned[0][1]["error"] == "project_not_allowed"
    db = homecare_store.connect(path, REGISTRY.modules)
    try:
        assert not homecare_files.of_patient(db, patient)
        homecare_links.link(db, patient, 11, actor=actor)
    finally:
        db.close()
    obj, sent, jsoned, errors = _handler(path, actor, body=wire, allowed={11})
    local_chat_files.upload(obj, "")
    assert jsoned[0][0] == 200 and not sent and not errors


def test_upload_rejects_incomplete_files_and_ambiguous_headers(ledger):
    path, actor, patient = ledger
    for value, expected in (("²", 411), ("9" * 5000, 413)):
        obj, sent, _, _ = _handler(path, actor, body=b"{}")
        obj.headers.replace_header("Content-Length", value)
        local_chat_files.upload(obj, "")
        assert sent == [(expected,)] and obj.rfile.tell() == 0
    fields = {"patient_id": patient, "kind": "document", "title": "合成", "taken_on": ""}
    text = json.dumps(fields).encode()
    for header in [b"[]", b"\xff", json.dumps({**fields, "actor": actor}).encode(),
                   text[:-1] + b', "patient_id": 2}', json.dumps({**fields, "patient_id": True}).encode(),
                   b" " * local_chat_files.MAX_FILE_HEADER + text, b"[" * 1020]:
        obj, _, jsoned, errors = _handler(path, actor, body=header + b"\n" + _jpeg())
        local_chat_files.upload(obj, "")
        assert errors == [(400, "bad_request")] and not jsoned
    wire = text + b"\n%PDF-test"
    obj, _, jsoned, errors = _handler(path, actor, body=wire)
    obj.headers.replace_header("Content-Length", str(len(wire) + 4))
    local_chat_files.upload(obj, "")
    assert errors == [(400, "bad_request")] and not jsoned
    obj, sent, _, _ = _handler(path, actor, body=wire)
    obj.headers.replace_header("Content-Length", str(len(text) + 2 + local_chat_files.MAX_UPLOAD))
    local_chat_files.upload(obj, "")
    assert sent[0][0] == 413
    db = homecare_store.connect(path, REGISTRY.modules)
    try:
        assert not homecare_files.of_patient(db, patient)
    finally:
        db.close()


def test_upload_requires_resident_session_and_csrf(ledger):
    path, actor, patient = ledger
    query = f"patient={patient}&kind=other&title=x&taken_on="
    obj, sent, jsoned, _ = _handler(path, actor, tailnet=False, body=_jpeg())
    local_chat_files.upload(obj, query)
    assert sent[0][0] == 404  # a normal launch has no such route
    obj, sent, jsoned, _ = _handler(path, actor, user=False, body=_jpeg())
    local_chat_files.upload(obj, query)
    assert sent[0][0] == 403
    obj, sent, jsoned, _ = _handler(path, actor, body=_jpeg(), ctype="multipart/form-data")
    local_chat_files.upload(obj, query)
    assert sent[0][0] == 403  # a safelisted content type never carries the write
    for reason in ("different_browser", "different_role", "repeated", "content_type"):
        obj, sent, jsoned, _ = _handler(path, actor, body=_jpeg())
        if reason == "different_browser":
            obj.headers.replace_header("Cookie", f"{hc.SESSION_COOKIE}=new-browser")
        elif reason == "different_role":
            obj.user["admin"] = True
        elif reason == "repeated":
            obj.headers["X-MCS-CSRF"] = obj.headers["X-MCS-CSRF"]
        else:
            obj.headers["Content-Type"] = obj.headers["Content-Type"]
        local_chat_files.upload(obj, query)
        assert sent == [(403,)] and not jsoned and obj.rfile.tell() == 0, reason


def test_upload_rejects_oversize_and_bad_format(ledger):
    path, actor, patient = ledger
    query = f"patient={patient}&kind=other&title=x&taken_on="
    obj, sent, jsoned, _ = _handler(path, actor, body=b"x" * (homecare_files.MAX_SIZE + 1))
    local_chat_files.upload(obj, query)
    assert sent[0][0] == 413
    obj, sent, jsoned, _ = _handler(path, actor, body=b"not an image")
    local_chat_files.upload(obj, query)
    assert jsoned[0][0] == 400 and jsoned[0][1]["error"] == "bad_format"


def test_upload_answers_empty_bodies_and_extra_fields_with_400(ledger):
    path, actor, patient = ledger
    obj, sent, jsoned, errors = _handler(path, actor, body=b"")
    local_chat_files.upload(obj, f"patient={patient}&kind=other&title=x&taken_on=")
    assert errors == [(400, "bad_request")] and not sent and not jsoned
    obj, sent, jsoned, errors = _handler(path, actor, body=_jpeg())
    local_chat_files.upload(obj, f"patient={patient}&kind=other&title=x&taken_on=&a=1&b=2")
    assert errors == [(400, "bad_request")] and not jsoned


def test_verified_attachment_stream_stops_at_the_verified_length(tmp_path):
    path = tmp_path / "attachment"
    path.write_bytes(b"123456")
    fd = os.open(path, os.O_RDONLY)
    body = local_chat_files._AttachmentBody(fd, 4)
    assert body.read(10) == b"1234" and body.read(10) == b""
    body.close()


def test_hidden_and_missing_file_ids_have_the_same_http_response(ledger):
    path, actor, patient = ledger
    db = homecare_store.connect(path, REGISTRY.modules)
    try:
        file_id = homecare_files.add(db, {"patient_id": patient, "kind": "document", "title": "合成"},
                                     _jpeg(), actor=actor)["file_id"]
    finally:
        db.close()
    for method, route in (("GET", "file"), ("POST", "file.withdraw")):
        answers = []
        for target in (file_id, file_id + 1):
            obj, _, jsoned, _ = _handler(path, actor, allowed={11})
            obj.server.snapshot = path.parent / "unused"
            obj.server.route_settings = None
            hc.handle(obj, method, route, query=f"id={target}", body={"id": target, "actor": actor})
            answers.append(jsoned[0])
        assert answers[0] == answers[1]
        assert answers[0][0] == 400 and answers[0][1]["error"] == "not_found"


def test_a_short_stream_closes_the_connection_instead_of_desynchronizing_it():
    obj = chat.ChatHandler.__new__(chat.ChatHandler)
    obj._reusable = True
    obj.command = "GET"
    obj.headers = Message()
    obj.headers["Content-Length"] = "0"
    obj.close_connection = False
    obj.send_response = lambda status: None
    obj.send_header = lambda name, value: None
    obj.end_headers = lambda: None
    obj.wfile = io.BytesIO()
    stream = io.BytesIO(b"abc")
    stream.length = 5
    obj._send(200, stream)
    assert obj.wfile.getvalue() == b"abc" and obj.close_connection is True


def test_served_pdf_is_sandboxed_and_other_responses_are_not():
    def headers_for(mime):
        obj = chat.ChatHandler.__new__(chat.ChatHandler)
        sent = []
        obj.send_response = lambda status: None
        obj.send_header = lambda name, value: sent.append((name, value))
        obj.end_headers = lambda: None
        obj.wfile = io.BytesIO()
        obj._send(200, b"%PDF-synthetic", mime, (("Content-Disposition", 'inline; filename="file.pdf"'),))
        return dict(sent)

    pdf = headers_for("application/pdf")
    assert pdf["Content-Security-Policy"].endswith("; sandbox")
    assert pdf["Content-Disposition"].startswith("inline")
    assert "sandbox" not in headers_for("image/jpeg")["Content-Security-Policy"]

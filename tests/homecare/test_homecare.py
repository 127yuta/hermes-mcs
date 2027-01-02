"""Synthetic home-care API, browser sessions, MCS access auditing and protected writes."""
from contextlib import closing
from email.message import Message
from io import BytesIO
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest

import homecare_api
import homecare_contacts
import homecare_facilities as facilities
import homecare_links as links
import homecare_meetings as meetings
import homecare_records as records
import homecare_store
import homecare_visits as visits
import homecare_write_requests
import pharmacy_prescriptions as prescriptions
import local_chat_homecare as hc
import mcs_local_chat as chat

from homecare_testkit import REGISTRY, first_staff, patient, staff
from homecare_visit_testkit import rx_catalog as rx_catalog, visit_values
from rx_testkit import line as rx_line


def test_bulk_link_audit_subject_reads_the_ui_project_key():
    import local_chat_homecare as hc
    body = {"rows": [{"patient": 1, "project": 11}, {"patient": 2, "project": "12"}]}
    assert hc.mcs_subject("POST", "link.bulk", None, body, None) == (None, [11, 12])


def test_suggestion_access_logs_each_room_once_and_stops_if_recording_fails(db, tmp_path):
    from access_log import AccessLogError
    result = {"items": [{"evidence": data} for data in ({"project_id": 11}, [], {"project_id": "11"}, {"project_id": 12})]}
    assert hc.mcs_subject("GET", "suggestions", None, None, result) == (None, [11, 12])
    assert hc.mcs_subject("GET", "suggestions", None, None, {"items": []}) is None
    actor = first_staff(db)["staff_id"]
    pid = patient(db, actor)["patient_id"]
    links.link(db, pid, 11, actor=actor)
    read = hc.room_posts_reader(db, tmp_path / "missing-snapshot.db", {11}, record_access=lambda project: False)
    with pytest.raises(AccessLogError):
        read(pid, "2026-01-08", "2026-01-09")


def test_mcs_context_audit_subject_reads_the_returned_project_keys():
    import local_chat_homecare as hc
    result = {"projects": {"11": {"kind": "patient_room"}, 12: {"kind": "facility_group"}, "bad": {}}}
    assert hc.mcs_subject("GET", "mcs-context", None, None, result) == (None, [11, 12])


def test_unlinked_cooperation_events_audit_subject_reads_the_scoped_project_keys():
    import local_chat_homecare as hc
    result = {"items": [{"project_id": 11}, {"project_id": "12"}, {"project_id": 11}]}
    assert hc.mcs_subject("GET", "pharmacy/cooperation/events/unlinked", None, None, result) == (None, [11, 12])


def test_bulk_link_audit_records_every_row_room_not_the_top_level_project(server, tmp_path, monkeypatch):
    import access_log

    server.tailnet_host = TAILNET
    server.access_log_dir = tmp_path
    cookie, me = enroll_session(server)
    db = homecare_store.connect(server.homecare, REGISTRY.modules)
    one = patient(db, me["staff_id"])
    two = patient(db, me["staff_id"], name="合成 太郎", kana="ゴウセイ タロウ")
    db.close()
    monkeypatch.setattr(hc, "mcs_patients", lambda snapshot, allowed: [
        {"project_id": 11, "patient_name": "合成 花子"}, {"project_id": 12, "patient_name": "合成 太郎"}])
    server.allowed = {11, 12}
    body = {"project": 1, "reason": "導入時の確認", "rows": [
        {"patient": one["patient_id"], "project": 11}, {"patient": two["patient_id"], "project": 12}]}
    status, data = resident_request(server, "POST", "/api/hc/link.bulk", body, cookie=cookie)
    assert status == 200, data
    entries = list(access_log.read(tmp_path))
    assert [(entry["kind"], entry["patients"], entry["outcome"]) for entry in entries] == [
        ("homecare.link.bulk", [11, 12], "submit")]


def test_bulk_link_storage_error_keeps_only_audited_rows_and_allows_a_fresh_choice(server, tmp_path, monkeypatch):
    server.tailnet_host = TAILNET
    server.access_log_dir = tmp_path
    cookie, me = enroll_session(server)
    rooms = [{"project_id": 10 + i, "patient_name": f"合成 事例{i}"} for i in (1, 2, 3)]
    server.allowed = {room["project_id"] for room in rooms}
    monkeypatch.setattr(hc, "mcs_patients", lambda snapshot, allowed: rooms)
    with closing(homecare_store.connect(server.homecare, REGISTRY.modules)) as db:
        first, second, third = [patient(db, me["staff_id"], name=room["patient_name"])["patient_id"] for room in rooms]

    def choices():
        status, raw = resident_request(server, "GET", "/api/hc/link-candidates", cookie=cookie)
        assert status == 200
        return [{"patient": row["patient_id"], "project": row["candidates"][0]["project_id"],
                 "expected_room": row["candidates"][0]["revision"], "expected_history": row["expected_history"],
                 "expected_patient_version": row["expected_patient_version"]} for row in json.loads(raw)["patients"]]

    def check_saved(expected):
        with closing(homecare_store.connect_readonly(server.homecare)) as db:
            assert links.current(db) == expected
            audits = db.execute("SELECT entity_id, actor_staff_id, after_json FROM audit_events "
                                "WHERE kind='patient.link_mcs' ORDER BY rowid")
            assert [(pid, actor, json.loads(data)["project_id"]) for pid, actor, data in audits] == [
                (pid, me["staff_id"], project) for pid, project in expected.items()]

    rows = choices()
    assert [(row["patient"], row["project"]) for row in rows] == [(first, 11), (second, 12), (third, 13)]
    attempted = []
    audit = links.audit

    def fail_second(db, actor, kind, entity_id, before, after):
        if kind == "patient.link_mcs":
            attempted.append(entity_id)
            if entity_id == second:
                assert links.history(db, second)[0]["project_id"] == 12  # inserted, not yet committed
                raise sqlite3.OperationalError("synthetic disk I/O error")
        audit(db, actor, kind, entity_id, before, after)

    with monkeypatch.context() as failure:
        failure.setattr(links, "audit", fail_second)
        status, raw = resident_request(server, "POST", "/api/hc/link.bulk", {"rows": rows}, cookie=cookie)
    assert status == 503 and json.loads(raw) == {"error": "storage_unavailable"}
    assert attempted == [first, second]
    check_saved({first: 11})
    with closing(homecare_store.connect_readonly(server.homecare)) as db:
        assert links.history(db, second) == links.history(db, third) == []

    remaining = choices()
    assert [row["patient"] for row in remaining] == [second, third]
    status, raw = resident_request(server, "POST", "/api/hc/link.bulk", {"rows": [remaining[1]]}, cookie=cookie)
    assert status == 200 and json.loads(raw)["linked"] == 1
    check_saved({first: 11, third: 13})


def test_api_scopes_links_and_returns_browser_safe_errors(db):
    me = first_staff(db)
    row = patient(db, me["staff_id"])
    scope = lambda: [{"project_id": 11, "patient_name": "合成 花子"}]  # noqa: E731
    for project, allowed in ((99, {11}), (12, None)):  # outside the launch scope; not in the snapshot
        with pytest.raises(ValueError, match="project_not_allowed"):
            homecare_api.write(db, "link", {"patient": row["patient_id"], "project": project, "actor": me["staff_id"]},
                               registry=REGISTRY, allowed=allowed, mcs_patients=scope)
    homecare_api.write(db, "link", {"patient": row["patient_id"], "project": 11, "actor": me["staff_id"]},
                       registry=REGISTRY, allowed={11}, mcs_patients=scope)
    homecare_api.write(db, "team.assign", {"patient": row["patient_id"], "staff": me["staff_id"],
                                           "role": "pharmacy.primary_pharmacist", "assignments": [],
                                           "actor": me["staff_id"]},
                       registry=REGISTRY, allowed={11}, mcs_patients=scope)
    assert homecare_api.read(db, "linked", {"project": "11"}, registry=REGISTRY,
                             mcs_patients=scope)["patient"]["patient_id"] == row["patient_id"]
    with pytest.raises(ValueError, match="project_not_allowed"):
        homecare_api.read(db, "linked", {"project": "11"}, registry=REGISTRY, mcs_patients=lambda: [])
    read = homecare_api.read(db, "patient", {"patient": str(row["patient_id"])}, registry=REGISTRY, mcs_patients=scope)
    assert read["mcs"] == {"project_id": 11, "patient_name": "合成 花子", "kind": "patient_room"} and read["candidates"] == []
    assert [member["role"] for member in read["team"]] == ["pharmacy.primary_pharmacist"]
    outside = homecare_api.read(db, "patient", {"patient": str(row["patient_id"])}, registry=REGISTRY,
                                mcs_patients=lambda: [])
    assert outside["mcs"] == {"project_id": 11, "patient_name": None, "kind": "patient_room"}
    assert homecare_api.read(db, "patients", {"q": "ハナコ"}, registry=REGISTRY,
                             mcs_patients=scope)["items"][0]["project_id"] == 11
    meta = homecare_api.read(db, "meta", {}, registry=REGISTRY, mcs_patients=scope)
    assert meta == {**REGISTRY.describe(), "facility_kinds": dict(facilities.FACILITY_KINDS),
                    "write_level": "clinical_confirm",
                    "contact_skip_reasons": dict(homecare_contacts.SKIP_REASONS),
                    "meeting_reasons": dict(meetings.REASONS), "meeting_attendance": dict(meetings.ATTENDANCE),
                    "specified_labels": dict(facilities.SPECIFIED_LABELS),
                    "night_nursing_labels": dict(facilities.NIGHT_NURSING_LABELS),
                    "specified_kinds": list(facilities.SPECIFIED_KINDS),
                    "request_key_ops": sorted(homecare_write_requests.OPS)}
    assert homecare_api.error_body(records.InvalidFields(["phone"])) == {"error": "invalid_fields", "fields": ["phone"]}
    assert homecare_api.error_body(ValueError("/private/path")) == {"error": "bad_request"}
    # A key the form does not know is reported as the whole input, so request text is never echoed.
    with pytest.raises(records.InvalidFields) as error:
        records.create(db, "patient", {"name": "合成", "phone": "000-0000-0000", "合成の秘密": 1}, actor=me["staff_id"], registry=REGISTRY)
    assert error.value.fields == ["values"]
    assert not db.in_transaction  # each read is one snapshot that ends with the read
    for bad in ("0", "-1", "1.5", True, None):
        with pytest.raises(ValueError, match="bad_request"):
            homecare_api.read(db, "patient", {"patient": bad}, registry=REGISTRY, mcs_patients=scope)


def post(server, body, headers=None, op="staff.create"):
    obj = chat.ChatHandler.__new__(chat.ChatHandler)
    obj.server = server
    obj.path = "/synthetic-capability/api/hc/" + op
    obj.headers = Message()
    data = body if isinstance(body, bytes) else json.dumps(body).encode()
    for name, value in (headers if headers is not None else without(None, length=len(data))):
        obj.headers[name] = value
    obj.rfile = BytesIO(data)
    results = []
    obj._send = lambda *args: results.append(args)
    obj.do_POST()
    return results[0]


@pytest.fixture
def server(tmp_path):
    path = tmp_path / "homecare.db"
    homecare_store.connect(path, REGISTRY.modules).close()
    return SimpleNamespace(server_port=8765, token="synthetic-capability", csrf="synthetic-csrf", snapshot="unused",
                           allowed={1}, homecare=path, homecare_registry=REGISTRY, route_settings=None,
                           tailnet_host=None, cmd_int=None, denials=chat.DenialRecords(), mark_activity=lambda: None)


BODY = {"values": {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]}, "actor": None}


def without(name, replacement=None, length=None):
    rows = [("Host", "127.0.0.1:8765"), ("Origin", "http://127.0.0.1:8765"), ("Sec-Fetch-Site", "same-origin"),
            ("Content-Type", "application/json"), ("Content-Length", str(length or len(json.dumps(BODY).encode()))),
            ("X-MCS-CSRF", "synthetic-csrf")]
    return [(key, replacement if key == name else value) for key, value in rows
            if key != name or replacement is not None]


@pytest.mark.parametrize("headers, status", [
    (without("Origin"), 403), (without("Origin", "null"), 403), (without("Origin", "http://evil.invalid"), 403),
    (without("Sec-Fetch-Site", "same-site"), 403), (without("Sec-Fetch-Site", "none"), 403),
    (without("X-MCS-CSRF"), 403), (without("X-MCS-CSRF", "guess"), 403),
    (without("Content-Type", "text/plain"), 403), (without("Content-Length"), 411),
    (without("Content-Length", "²"), 411), (without("Content-Length", "9" * 5000), 413),
    (without("Content-Length", str(len(json.dumps(BODY).encode()) + 1)), 400)])
def test_writes_need_same_origin_csrf_json_and_length(server, headers, status):
    assert post(server, BODY, headers)[0] == status
    assert homecare_store.connect(server.homecare, REGISTRY.modules).execute(
        "SELECT count(*) FROM staff").fetchone()[0] == 0


def test_only_prescription_entry_accepts_a_full_sixty_line_body(server, rx_catalog):
    db = homecare_store.connect(server.homecare, REGISTRY.modules)
    try:
        actor = first_staff(db)["staff_id"]
        pid = patient(db, actor)["patient_id"]
        links.link(db, pid, 1, actor=actor)
    finally:
        db.close()
    line = rx_line("合成" * 30, usage="仮" * 50, days=14, per_day=1, comment="仮" * 200)
    values = {"patient_id": pid, "issued_on": "2026-12-01", "lines": [line] * 60}
    payload = json.dumps({"actor": actor, "values": values}, ensure_ascii=False).encode()
    assert chat.MAX_BODY < len(payload) < chat.MAX_PRESCRIPTION_BODY
    retired = "pharmacy/usage.preview"
    free_text = json.dumps({"dose": "1回1錠", "usage": "1日3回"}).encode()
    assert post(server, free_text, without("X-MCS-CSRF", length=len(free_text)), op=retired)[0] == 403
    assert post(server, free_text, op=retired)[0] == 400
    assert post(server, payload, op=retired)[0] == 413
    assert post(server, payload, op="pharmacy/usage-preset.preview")[0] == 413
    assert post(server, payload, op="staff.create")[0] == 413
    create = "pharmacy/prescription.create"
    assert post(server, payload, without("X-MCS-CSRF", length=len(payload)), op=create)[0] == 403
    status, data, _ = post(server, payload, op=create)
    assert status == 200
    saved = json.loads(data)["record"]
    assert len(saved["lines"]) == 60 and saved["lines"][-1]["comment"] == line["comment"]
    update = "pharmacy/prescription.update"
    change = {"actor": actor, "id": saved["prescription_id"], "expected_version": saved["version"],
              "values": {"lines": values["lines"], "prep_groups": [], "mixes": []}}
    status, data, _ = post(server, json.dumps(change, ensure_ascii=False).encode(), op=update)
    assert status == 200 and json.loads(data)["record"]["lines"] == saved["lines"]
    preview = "pharmacy/prescription.preview"
    status, data, _ = post(server, payload.ljust(chat.MAX_PRESCRIPTION_BODY), op=preview)
    assert status == 200 and json.loads(data)["lines"] == saved["lines"]
    for op in (create, update, preview):
        assert post(server, b"x" * (chat.MAX_PRESCRIPTION_BODY + 1), op=op)[0] == 413


def test_write_route_saves_and_maps_errors(server):
    status, data, _mime = post(server, BODY)
    assert status == 200 and json.loads(data)["record"]["name"] == "合成 薬剤師"
    status, data, _mime = post(server, {"values": {"name": "", "qualifications": ["core.clerk"]}, "actor": 1})
    assert status == 400 and json.loads(data) == {"error": "invalid_fields", "fields": ["name"]}
    assert post(server, b"{not json")[0] == 400
    assert post(server, b"x" * (chat.MAX_BODY + 1), without("Content-Length", str(chat.MAX_BODY + 1)))[0] == 413

    db = homecare_store.connect(server.homecare, REGISTRY.modules)
    row = patient(db, 1)
    links.link(db, row["patient_id"], 1, actor=1)
    db.close()
    for bad_time in (False, "10:00\n", "１０:００"):
        status, data, _mime = post(server, {"actor": 1, "values": visit_values(row["patient_id"], start_time=bad_time)},
                                   op="visit.create")
        assert status == 400 and json.loads(data) == {"error": "invalid_fields", "fields": ["start_time"]}
    status, data, _mime = post(server, {"actor": 1, "values": visit_values(row["patient_id"], start_time="")},
                               op="visit.create")
    assert status == 200 and json.loads(data)["record"]["start_time"] is None
    status, data, _mime = post(server, {"actor": 1, "values": visit_values(row["patient_id"], start_time="10:00")},
                               op="visit.create")
    assert status == 200 and json.loads(data)["record"]["start_time"] == "10:00"


def test_write_without_homecare_database_is_refused(server):
    server.homecare = None
    status, data, _mime = post(server, BODY)
    assert status == 400 and json.loads(data) == {"error": "bad_request"}


TAILNET = "synthetic-mac.example-tail.ts.net"


def enroll_session(server, login="nurse@example.invalid", name="合成 薬剤師"):
    """A redeemed staff session created straight in the ledger; returns ``(cookie_token, staff)``."""
    import homecare_sessions
    db = homecare_store.connect(server.homecare, REGISTRY.modules)
    try:
        row = db.execute("SELECT staff_id FROM staff WHERE tailscale_login=?", (login,)).fetchone()
        if row is None:
            token = homecare_sessions.issue_enrollment(db, first_admin=True)
            session, staff = homecare_sessions.redeem(db, token, login, registry=REGISTRY, name=name)
        else:
            token = homecare_sessions.issue_enrollment(db, staff_id=row[0])
            session, staff = homecare_sessions.redeem(db, token, login, registry=REGISTRY)
    finally:
        db.close()
    return session, staff


def resident_request(server, method, path, body=None, login="nurse@example.invalid", headers=None, serve_peer=True,
                     cookie=None, response_headers=None):
    obj = chat.ChatHandler.__new__(chat.ChatHandler)
    obj.server, obj.path, obj.headers, obj.serve_peer = server, path, Message(), serve_peer
    data = b"" if body is None else json.dumps(body).encode()
    rows = headers if headers is not None else [
        ("Host", TAILNET), ("Origin", "https://" + TAILNET), ("Sec-Fetch-Site", "same-origin"),
        ("Content-Type", "application/json"), ("Content-Length", str(len(data)))]
    if headers is None and cookie and method == "POST":
        code, raw = resident_request(server, "GET", "/api/session", login=login, cookie=cookie, serve_peer=serve_peer)
        if code == 200 and (csrf := json.loads(raw).get("csrf")):
            rows.append(("X-MCS-CSRF", csrf))
    if cookie is not None:
        rows = rows + [("Cookie", f"{hc.SESSION_COOKIE}={cookie}")]
    for name, value in rows + ([(chat.IDENTITY, login)] if login else []):
        obj.headers[name] = value
    obj.rfile = BytesIO(data)
    results = []
    obj._send = lambda *args: results.append(args)
    obj.wfile = BytesIO()
    obj.send_response = lambda status: results.append((status,))
    obj.send_header = lambda *a: None
    obj.end_headers = lambda: None
    obj.do_POST() if method == "POST" else obj.do_GET()
    if response_headers is not None and results and len(results[0]) >= 4:
        response_headers.update(results[0][3])
    if results and len(results[0]) == 1:
        return results[0][0], obj.wfile.getvalue()
    return results[0][0], (results[0][1:] or (b"",))[0]


def test_resident_pages_are_bound_to_one_browser_and_server_launch(server):
    server.tailnet_host = TAILNET
    first, me = enroll_session(server)
    second, other = enroll_session(server)
    assert first != second and me["staff_id"] == other["staff_id"]

    def page(cookie):
        status, raw = resident_request(server, "GET", "/api/session", cookie=cookie)
        assert status == 200 and cookie.encode() not in raw
        info = json.loads(raw)
        assert info["staff_admin"] is True
        return info["csrf"]

    old = page(first)
    assert old == page(first) and old != page(second) and old != server.csrf
    common = [("Host", TAILNET), ("Origin", "https://" + TAILNET),
              ("Content-Type", "application/json"), ("Content-Length", "2")]

    def refused(method, path, cookie, *tokens):
        headers = common + [("X-MCS-CSRF", value) for value in tokens]
        response = {}
        status, raw = resident_request(server, method, path, {}, headers=headers, cookie=cookie, response_headers=response)
        assert status == 403 and json.loads(raw) == {"error": "screen_changed"}
        assert response["X-MCS-Session"] == "refresh"

    signout = "/api/hc/session.signout"
    refused("GET", "/api/generation", second, old)
    refused("POST", signout, second, old)
    refused("POST", signout, first, old, old)
    refused("POST", signout, first, server.csrf)
    assert resident_request(server, "POST", signout, {}, headers=common, cookie=first)[0] == 403
    server.csrf = "new-synthetic-launch"
    refused("POST", signout, first, old)
    assert page(first) != old
    assert resident_request(server, "POST", signout, {}, cookie=first)[0] == 200
    assert resident_request(server, "GET", "/", cookie=first)[0] == 403
    assert page(second) and json.loads(resident_request(server, "GET", "/api/session", cookie=first)[1]) == {
        "resident": True, "authenticated": False}


def test_a_restart_keeps_the_page_tokens(server, tmp_path):
    """The first save after a service restart or an update is accepted. An unsafe key file is never used."""
    import hashlib
    import os
    import local_chat_assets

    folder = tmp_path / "data"
    folder.mkdir(mode=0o700)
    sock = folder / "local-chat.sock"
    first = chat.resident_csrf_key(sock, "workspace")
    key = folder / "local-chat.sock.csrf"
    assert key.stat().st_mode & 0o777 == 0o600 and key.stat().st_size == 32
    assert first == chat.resident_csrf_key(sock, "workspace") and len(first) == 64
    assert chat.resident_csrf_key(sock, "another-workspace") != first   # separated per host and identity
    assert not [p.name for p in folder.iterdir() if p.name.endswith(".tmp")]
    # The page tokens derived from it survive a restart, and a write passes.
    server.tailnet_host = TAILNET
    cookie, _staff = enroll_session(server)
    server.csrf = first
    before = json.loads(resident_request(server, "GET", "/api/session", cookie=cookie)[1])["csrf"]
    server.csrf = chat.resident_csrf_key(sock, "workspace")
    assert json.loads(resident_request(server, "GET", "/api/session", cookie=cookie)[1])["csrf"] == before
    # Never use a key that another user or process could read, replace or redirect: one key per launch.
    for unsafe in ("mode", "symlink", "size"):
        key.unlink()
        if unsafe == "symlink":
            (folder / "elsewhere").write_bytes(os.urandom(32))
            (folder / "elsewhere").chmod(0o600)
            key.symlink_to(folder / "elsewhere")
        else:
            key.write_bytes(os.urandom(32 if unsafe == "mode" else 31))
            key.chmod(0o644 if unsafe == "mode" else 0o600)
        kept = key.read_bytes()
        once, twice = chat.resident_csrf_key(sock, "workspace"), chat.resident_csrf_key(sock, "workspace")
        assert once != twice and key.read_bytes() == kept
    key.unlink()
    folder.chmod(0o500)
    try:
        assert chat.resident_csrf_key(sock, "workspace") != chat.resident_csrf_key(sock, "workspace")
    finally:
        folder.chmod(0o700)
    # The open page learns the build of the screen it runs, only after signing in.
    workspace = local_chat_assets.resident_page()["workspace.js"][0]
    server.build = hashlib.sha256(workspace).hexdigest()[:16]
    assert json.loads(resident_request(server, "GET", "/api/session", cookie=cookie)[1])["build"] == server.build
    assert "build" not in json.loads(resident_request(server, "GET", "/api/session")[1])


def test_enrollment_sets_a_host_bound_session_cookie_and_older_cookies_still_sign_in(server):
    server.tailnet_host = TAILNET
    import homecare_sessions
    db = homecare_store.connect(server.homecare, REGISTRY.modules)
    token = homecare_sessions.issue_enrollment(db, first_admin=True)
    db.close()
    sent = []
    handler = SimpleNamespace(server=server, login="nurse@example.invalid", _send=lambda *args: sent.append(args),
                              _error=lambda *args: sent.append(args), _denied=lambda *args: None)
    hc.enroll(handler, {"token": token, "name": "合成 薬剤師"})
    (status, payload, mime, headers), = sent
    assert status == 200 and mime == "application/json" and json.loads(payload)["ok"] is True
    (name, cookie), = headers
    session = cookie.split(";")[0].partition("=")[2]
    # __Host- binds the cookie to this exact host over HTTPS: a sibling tailnet host cannot plant one.
    assert name == "Set-Cookie" and cookie == f"__Host-mcs_staff_session={session}; HttpOnly; Secure; SameSite=Strict; Path=/"
    assert json.loads(resident_request(server, "GET", "/api/session", cookie=session)[1])["user"]["name"] == "合成 薬剤師"
    # A session issued under the earlier name keeps working, and a planted earlier name never wins over the bound one.
    legacy = [("Host", TAILNET), ("Cookie", f"{hc.LEGACY_SESSION_COOKIE}={session}")]
    assert json.loads(resident_request(server, "GET", "/api/session", headers=legacy)[1])["user"]["name"] == "合成 薬剤師"
    assert hc.session_cookie(f"{hc.LEGACY_SESSION_COOKIE}=planted; {hc.SESSION_COOKIE}=bound") == "bound"
    assert hc.session_cookie(f"{hc.SESSION_COOKIE}=first; {hc.SESSION_COOKIE}=second") == "first"
    assert hc.session_cookie("") is None and hc.session_cookie("other=1") is None


def test_the_sender_adds_answer_specific_headers_to_the_fixed_ones():
    obj = chat.ChatHandler.__new__(chat.ChatHandler)
    sent = []
    obj.send_response, obj.send_header, obj.end_headers = sent.append, lambda *row: sent.append(row), lambda: None
    obj.wfile = BytesIO()
    chat.ChatHandler._send(obj, 200, b"{}", "application/json", (("Set-Cookie", "synthetic=1"),))
    assert ("Set-Cookie", "synthetic=1") in sent and ("Cache-Control", "no-store") in sent
    assert any(row[0] == "Content-Security-Policy" for row in sent[1:])


def test_private_viewer_requires_both_identities_and_denies_every_record_write(server, tmp_path):
    """A staff session can open the snapshot but cannot change a record or queue an operation."""
    server.tailnet_host, server.access_log_dir = TAILNET, tmp_path
    server.read_only, server.viewer_login = True, "nurse@example.invalid"
    assert resident_request(server, "GET", "/", login=None)[0] == 403
    assert resident_request(server, "GET", "/", serve_peer=False)[0] == 403
    assert resident_request(server, "GET", "/") == (403, chat.ENROLL_PAGE)
    assert resident_request(server, "GET", "/api/session", login="other@example.invalid")[0] == 403
    assert resident_request(server, "GET", "/enroll", login="other@example.invalid")[0] == 403
    assert resident_request(server, "GET", "/api/patients")[0] == 403
    for asset in ("/app.js", "/workspace.js", "/workspace.css", "/mcs-reactions.png"):
        assert resident_request(server, "GET", asset)[0] == 403
    cookie, _staff = enroll_session(server)
    status, page = resident_request(server, "GET", "/", cookie=cookie)
    assert status == 200
    for asset in ("workspace.js", "workspace.css"):
        assert asset.encode() in page
        assert resident_request(server, "GET", "/" + asset, cookie=cookie)[0] == 200
        assert resident_request(server, "GET", "/" + asset, login="other@example.invalid", cookie=cookie)[0] == 403
    assert resident_request(server, "GET", "/", login="other@example.invalid", cookie=cookie)[0] == 403
    status, data = resident_request(server, "GET", "/api/session", cookie=cookie)
    session = json.loads(data)
    assert status == 200 and session["resident"] is True and session["read_only"] is True
    assert session["personal_viewer"] is True
    assert session["homecare"] is False and session["stamps"] is False and session["routes"] is False
    for endpoint in ["hc/file", "hc/staff", "hc/patients", "ops/system.status", "ops/receipt", "requests", "people"]:
        assert resident_request(server, "GET", "/api/" + endpoint, cookie=cookie)[0] == 403
    for endpoint in [*chat.REQUEST_OPS, "api/hc/staff.create", "api/hc/visit.create", "api/hc/stamp",
                  "api/hc/file.upload", "api/hc/session.revoke_staff", "api/hc/future", "api/patients"]:
        assert resident_request(server, "POST", "/" + endpoint, BODY, cookie=cookie)[0] == 403
    assert resident_request(server, "POST", "/api/hc/session.signout", {}, cookie=cookie)[0] == 200
    assert resident_request(server, "GET", "/", cookie=cookie)[0] == 403


def test_resident_bundles_revalidate_with_an_etag_only_after_the_sign_in_check(server):
    """An unchanged bundle costs a 304, but each load still passes the session check."""
    server.tailnet_host = TAILNET
    cookie, _ = enroll_session(server)
    for asset, encoding in (("/workspace.js", "gzip"), ("/workspace.css", "identity")):
        sent = {}
        rows = [("Host", TAILNET), ("Accept-Encoding", encoding)]
        status, body = resident_request(server, "GET", asset, headers=rows, cookie=cookie, response_headers=sent)
        etag = sent["ETag"]
        assert status == 200 and body and sent["Cache-Control"] == "private, no-cache"
        repeat = {}
        assert resident_request(server, "GET", asset, headers=rows + [("If-None-Match", etag)], cookie=cookie,
                                response_headers=repeat) == (304, b"")
        assert repeat["ETag"] == etag and "Content-Encoding" not in repeat
        assert resident_request(server, "GET", asset, headers=rows + [("If-None-Match", '"other"')],
                                cookie=cookie)[0] == 200
        # Without a session the tag reveals nothing: the refusal comes first.
        assert resident_request(server, "GET", asset, headers=rows + [("If-None-Match", etag)])[0] == 403
    page = {}
    assert resident_request(server, "GET", "/", headers=[("Host", TAILNET)], cookie=cookie, response_headers=page)[0] == 200
    # A signed-out screen must never come back from the browser cache.
    assert "ETag" not in page and "Cache-Control" not in page


def test_resident_browser_can_reenroll_and_only_session_loss_signals_a_screen_lock(server):
    server.tailnet_host = TAILNET
    browser = [("Host", TAILNET), ("Accept", "text/html,application/xhtml+xml")]
    assert resident_request(server, "GET", "/", headers=browser) == (403, chat.ENROLL_PAGE)
    assert resident_request(server, "GET", "/", headers=browser, login=None) == (403, b"")
    assert resident_request(server, "GET", "/", headers=browser, serve_peer=False) == (403, b"")
    assert resident_request(server, "GET", "/") == (403, chat.UNREGISTERED)
    for method, path in (("GET", "/api/generation"), ("GET", "/api/patients"), ("POST", "/api/hc/patient.update")):
        headers = {}
        assert resident_request(server, method, path, cookie="expired", response_headers=headers) == (403, chat.UNREGISTERED)
        assert headers["X-MCS-Session"] == "required"
    cookie, _ = enroll_session(server)
    headers = {}
    assert resident_request(server, "POST", "/api/hc/patient.update", {}, headers=[("Host", TAILNET)],
                            cookie=cookie, response_headers=headers)[0] == 403
    assert "X-MCS-Session" not in headers


def test_resident_mode_knows_each_request_by_its_tailscale_login(server):
    server.tailnet_host = TAILNET
    assert resident_request(server, "GET", "/", login=None)[0] == 403  # no login: serve did not identify anyone
    assert resident_request(server, "GET", "/", serve_peer=False)[0] == 403  # direct Unix-socket client, not serve
    # A Tailscale login alone — even a staff member's — never opens anything without a session cookie.
    assert resident_request(server, "GET", "/")[1] == chat.UNREGISTERED
    assert resident_request(server, "GET", "/api/patients")[1] == chat.UNREGISTERED
    for path in ("/api/hc/staff", "/api/hc/patients", "/api/hc/days?from=2026-11-24", "/app.js",
                 "/workspace.js", "/workspace.css", "/mcs-reactions.png"):
        assert resident_request(server, "GET", path)[0] == 403
    # Pre-authentication the session answer carries neither CSRF nor any record.
    status, data = resident_request(server, "GET", "/api/session")
    assert status == 200 and json.loads(data) == {"authenticated": False, "resident": True}
    # The enrollment page is the one unauthenticated surface besides the redemption itself.
    assert resident_request(server, "GET", "/enroll")[0] == 200
    # Redemption through the HTTP path sets the cookie and registers the first administrator.
    import homecare_sessions
    db = homecare_store.connect(server.homecare, REGISTRY.modules)
    token = homecare_sessions.issue_enrollment(db, first_admin=True)
    db.close()
    assert resident_request(server, "POST", "/api/hc/enroll", {"token": "wrong"}, )[0] == 403
    status, data = resident_request(server, "POST", "/api/hc/enroll", {"token": token, "name": "合成 薬剤師"})
    assert status == 200 and json.loads(data)["ok"] is True
    db = homecare_store.connect(server.homecare, REGISTRY.modules)
    first = db.execute("SELECT staff_id, tailscale_login, admin FROM staff").fetchone()
    sessions = db.execute("SELECT session_hash FROM staff_sessions").fetchall()
    db.close()
    assert first["tailscale_login"] == "nurse@example.invalid" and first["admin"] == 1 and len(sessions) == 1
    # A live session authenticates exactly its registered login, case-insensitively compared by Tailscale already.
    import homecare_sessions as hs
    db = homecare_store.connect(server.homecare, REGISTRY.modules)
    cookie = hs.create_session(db, first["staff_id"], "nurse@example.invalid")
    db.commit()
    db.close()
    session = json.loads(resident_request(server, "GET", "/api/session", cookie=cookie)[1])
    assert session["user"] == {"staff_id": first["staff_id"], "name": "合成 薬剤師"}
    # The right login with no cookie, or the cookie under another login, is refused alike.
    assert resident_request(server, "GET", "/")[1] == chat.UNREGISTERED
    assert resident_request(server, "GET", "/", login="stranger@example.invalid", cookie=cookie)[1] == chat.UNREGISTERED
    assert resident_request(server, "POST", "/api/hc/staff.create", BODY,
                            login="stranger@example.invalid", cookie=cookie)[0] == 403
    # A body naming someone else is refused before any write (#452).
    values = {"name": "合成 花子", "phone": "000-0000-0000"}
    assert resident_request(server, "POST", "/api/hc/patient.create", {"values": values, "actor": 12345},
                            cookie=cookie) == (403, b'{"error": "actor_mismatch"}')
    db = homecare_store.connect(server.homecare, REGISTRY.modules)
    assert db.execute("SELECT COUNT(*) FROM patients").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM audit_events WHERE kind='patient.create'").fetchone()[0] == 0
    db.close()
    # Without an actor, the authenticated staff member is filled in.
    status, data = resident_request(server, "POST", "/api/hc/patient.create", {"values": values}, cookie=cookie)
    assert status == 200, data
    db = homecare_store.connect(server.homecare, REGISTRY.modules)
    assert db.execute("SELECT actor_staff_id FROM audit_events WHERE kind='patient.create'").fetchone()[0] == first["staff_id"]
    db.close()


@pytest.mark.parametrize("headers, path, status", [
    ([("Host", "evil.invalid")], "/", 403),
    ([("Host", TAILNET), ("Host", TAILNET)], "/", 403),
    ([("Host", TAILNET), ("Origin", "http://127.0.0.1:8765")], "/", 403),
    ([("Host", TAILNET), (chat.IDENTITY, "nurse@example.invalid")], "/", 403),  # two logins on one request
    ([("Host", TAILNET)], "/synthetic-capability/", 403),  # no capability URL here; nothing for a non-staff login
    ([("Host", "127.0.0.1:8765")], "/", 403)])
def test_resident_mode_checks_host_origin_and_one_login(server, headers, path, status):
    server.tailnet_host = TAILNET
    assert resident_request(server, "GET", path, headers=headers)[0] == status


@pytest.mark.parametrize("kwargs", [{"homecare": None}, {"socket": None}, {"host": "mac.local"},
                                    {"access_log_dir": None}])
def test_resident_mode_needs_a_ledger_a_private_socket_a_tailnet_name_and_an_access_log(tmp_path, kwargs):
    with pytest.raises(ValueError, match="resident mode"):
        chat.ChatServer("unused", None, 0, homecare=kwargs.get("homecare", tmp_path / "homecare.db"),
                        tailnet_host=kwargs.get("host", TAILNET), access_log_dir=kwargs.get("access_log_dir", tmp_path),
                        socket_path=kwargs.get("socket", tmp_path / "local-chat.sock"))


def test_resident_mcs_reads_are_recorded_before_they_are_answered(server, tmp_path, monkeypatch):
    import access_log

    answers = {"patients": {"items": [{"project_id": 1}, {"project_id": 7}]}, "timeline": {"items": []},
               "drugs": {"items": []}}

    def response(snapshot, allowed, route, query, homecare_path=None, patient_ids=None, launch_scope=None,
                 homecare_registry=None):
        if "project=2" in query:
            raise ValueError("project_not_allowed")
        return answers[route]

    monkeypatch.setattr(chat, "response", response)
    server.access_log_dir = tmp_path
    # On this computer only (capability URL) nobody is identified, so nothing is recorded.
    local = [("Host", "127.0.0.1:8765")]
    assert resident_request(server, "GET", "/synthetic-capability/api/patients", login=None, headers=local)[0] == 200
    assert list(access_log.read(tmp_path)) == []
    server.tailnet_host = TAILNET
    cookie, _staff = enroll_session(server)
    assert resident_request(server, "GET", "/api/patients?q=%E5%90%88%E6%88%90", login="Nurse@Example.invalid",
                            cookie=cookie)[0] == 200
    assert resident_request(server, "GET", "/api/patients?filter=waiting", cookie=cookie)[0] == 200
    assert resident_request(server, "GET", "/api/timeline?project=1", cookie=cookie)[0] == 200
    assert resident_request(server, "GET", "/api/timeline?project=2", cookie=cookie) == (
        400, b'{"error": "project_not_allowed"}')
    assert resident_request(server, "GET", "/api/drugs?q=x", cookie=cookie)[0] == 200  # the catalogue holds no patient record
    assert resident_request(server, "GET", "/api/hc/patients", cookie=cookie)[0] == 200  # ledger reads are not MCS reads
    seen = [{key: entry[key] for key in ("via", "actor", "op", "kind", "project_id", "patients", "outcome", "query",
                                       "channel", "patients_more")}
            for entry in access_log.read(tmp_path)]
    who = {"via": "local_chat", "actor": "tailscale:nurse@example.invalid", "op": "view", "channel": None,
           "patients_more": 0}
    assert seen == [
        {**who, "kind": "patients", "project_id": None, "patients": [1, 7], "outcome": "ok", "query": True},
        {**who, "kind": "patients", "project_id": None, "patients": [], "outcome": "ok", "query": False,
         "channel": "scope=all;filter=waiting", "patients_more": 2},
        {**who, "kind": "timeline", "project_id": 1, "patients": [1], "outcome": "ok", "query": False},
        {**who, "kind": "timeline", "project_id": 2, "patients": [2], "outcome": "project_not_allowed", "query": False}]
    assert "合成" not in "".join(path.read_text() for path in (tmp_path / "access_log").glob("*.jsonl"))
    assert access_log.verify(tmp_path)["ok"] is True
    # A read that cannot be recorded is withheld; the refusal of another room still answers as a refusal.
    (tmp_path / "access_log").chmod(0o755)
    assert resident_request(server, "GET", "/api/timeline?project=1", cookie=cookie) == (
        503, b'{"error": "access_log_unavailable"}')
    assert resident_request(server, "GET", "/api/timeline?project=2", cookie=cookie)[0] == 400
    assert access_log.failure(tmp_path) is not None


def test_resident_homecare_mcs_references_are_recorded_before_answers(server, tmp_path, monkeypatch):
    import access_log

    server.tailnet_host = TAILNET
    server.access_log_dir = tmp_path
    cookie, me = enroll_session(server)
    db = homecare_store.connect(server.homecare, REGISTRY.modules)
    target = patient(db, me["staff_id"])
    db.close()
    monkeypatch.setattr(hc, "mcs_patients",
                        lambda snapshot, allowed: [{"project_id": 1, "patient_name": "合成 花子"}])

    status, data = resident_request(server, "GET", f"/api/hc/patient?patient={target['patient_id']}", cookie=cookie)
    assert status == 200 and json.loads(data)["candidates"] == [{"project_id": 1, "patient_name": "合成 花子"}]
    status, data = resident_request(server, "POST", "/api/hc/link",
                                    {"patient": target["patient_id"], "project": 1, "reason": "合成確認"}, cookie=cookie)
    assert status == 200, data
    for path in (f"/api/hc/sheet?patient={target['patient_id']}", "/api/hc/linked?project=1"):
        status, data = resident_request(server, "GET", path, cookie=cookie)
        assert status == 200, data

    entries = list(access_log.read(tmp_path))
    seen = [(entry["op"], entry["kind"], entry["project_id"], entry["patients"], entry["outcome"]) for entry in entries]
    assert seen == [("view", "homecare.patient", 1, [1], "ok"),
                    ("command", "homecare.link", 1, [1], "submit"),
                    ("view", "homecare.sheet", 1, [1], "ok"),
                    ("view", "homecare.linked", 1, [1], "ok")]
    assert access_log.verify(tmp_path)["ok"] is True

    (tmp_path / "access_log").chmod(0o755)
    status, data = resident_request(server, "GET", f"/api/hc/sheet?patient={target['patient_id']}", cookie=cookie)
    assert status == 503 and json.loads(data)["error"] == "access_log_unavailable"


def test_resident_scope_reads_are_recorded_and_belong_to_the_signed_in_member(server, tmp_path, monkeypatch):
    import access_log

    server.tailnet_host = TAILNET
    server.access_log_dir = tmp_path
    # Both rooms are inside the viewing scope, so only the session can keep the other member's room out of "mine".
    server.allowed = {11, 12}
    cookie, me = enroll_session(server)
    db = homecare_store.connect(server.homecare, REGISTRY.modules)
    other = staff(db, me["staff_id"], name="合成 別の薬剤師", codes=("pharmacy.pharmacist",))
    mine, theirs = patient(db, me["staff_id"]), patient(db, me["staff_id"], name="合成 太郎", kana="ゴウセイ タロウ")
    for row, member, project in ((mine, me, 11), (theirs, other, 12)):
        links.link(db, row["patient_id"], project, actor=me["staff_id"], reason="合成確認")
        db.execute("INSERT INTO care_team(patient_id,staff_id,role,started_at,started_by) VALUES(?,?,?,0,?)",
                   (row["patient_id"], member["staff_id"], "pharmacy.primary_pharmacist", me["staff_id"]))
    db.commit()
    db.close()
    monkeypatch.setattr(hc, "mcs_patients", lambda snapshot, allowed: [{"project_id": 11}, {"project_id": 12}])

    # The page cannot read another member's patients by naming them: the session decides whose "mine" it is.
    for query in ("scope=mine", f"scope=mine&actor={other['staff_id']}"):
        status, data = resident_request(server, "GET", "/api/hc/scope?" + query, cookie=cookie)
        assert status == 200 and json.loads(data)["projects"] == [11], data
    seen = [(entry["op"], entry["kind"], entry["channel"], entry["patients"], entry["patients_more"], entry["outcome"])
            for entry in access_log.read(tmp_path)]
    assert seen == [("view", "homecare.scope", "scope=mine", [], 1, "ok")] * 2

    (tmp_path / "access_log").chmod(0o755)
    status, data = resident_request(server, "GET", "/api/hc/scope?scope=mine", cookie=cookie)
    assert status == 503 and json.loads(data)["error"] == "access_log_unavailable"


def test_homecare_access_audit_uses_the_ledger_id_parser_and_covers_out_of_scope_links(server, tmp_path, monkeypatch):
    import access_log

    server.tailnet_host = TAILNET
    server.access_log_dir = tmp_path
    cookie, me = enroll_session(server)
    db = homecare_store.connect(server.homecare, REGISTRY.modules)
    target = patient(db, me["staff_id"])
    links.link(db, target["patient_id"], 1, actor=me["staff_id"], reason="合成確認")
    links.unlink(db, target["patient_id"], 1, actor=me["staff_id"], reason="合成修正")
    links.link(db, target["patient_id"], 2, actor=me["staff_id"], reason="合成確認")
    db.close()
    monkeypatch.setattr(hc, "mcs_patients", lambda snapshot, allowed: [])
    # A launch limited to other rooms names neither the linked room nor its id (care-board-channel-scope).
    status, data = resident_request(server, "GET", f"/api/hc/patient?patient={target['patient_id']}", cookie=cookie)
    answer = json.loads(data)
    assert status == 200 and answer["mcs"] == {"project_id": None, "patient_name": None,
                                               "kind": "patient_room", "out_of_scope": True}
    # Nor does its link history or the access record: an id the answer withholds is not recorded either.
    assert answer["history"] and all(set(entry) == {"link_id"} for entry in answer["history"])
    assert list(access_log.read(tmp_path)) == []
    seen = 0
    # In an unrestricted launch the linked room has left the current snapshot scope: no name is returned, but its id is.
    server.allowed = None
    status, data = resident_request(server, "GET", f"/api/hc/patient?patient={target['patient_id']}", cookie=cookie)
    assert status == 200 and json.loads(data)["mcs"] == {"project_id": 2, "patient_name": None, "kind": "patient_room"}
    entries = list(access_log.read(tmp_path))[seen:]
    assert [(entry["kind"], entry["project_id"], entry["patients"]) for entry in entries] == [
        ("homecare.patient", None, [1, 2])]

    status, data = resident_request(server, "GET", "/api/hc/patients", cookie=cookie)
    assert status == 200
    entries = list(access_log.read(tmp_path))[seen:]
    assert [(entry["kind"], entry["patients"], entry["patients_more"]) for entry in entries] == [
        ("homecare.patient", [1, 2], 0), ("homecare.patients", [], 1)]

    (tmp_path / "access_log").chmod(0o755)
    status, data = resident_request(server, "GET", "/api/hc/patients", cookie=cookie)
    assert status == 503 and json.loads(data)["error"] == "access_log_unavailable"
    (tmp_path / "access_log").chmod(0o700)

    # A past link is still MCS linkage even when no current link or candidate remains.
    db = homecare_store.connect(server.homecare, REGISTRY.modules)
    links.unlink(db, target["patient_id"], 2, actor=me["staff_id"], reason="合成修正")
    db.close()
    status, data = resident_request(server, "GET", f"/api/hc/patient?patient={target['patient_id']}", cookie=cookie)
    assert status == 200 and json.loads(data)["mcs"] == {"project_id": None, "patient_name": None, "kind": None}
    entries = list(access_log.read(tmp_path))
    assert [(entry["kind"], entry["project_id"], entry["patients"]) for entry in entries[-2:]] == [
        ("homecare.patients", None, []), ("homecare.patient", None, [1, 2])]


def test_homecare_link_audit_uses_the_ledger_id_parser_and_never_marks_rejection_success(server, tmp_path, monkeypatch):
    import access_log

    server.tailnet_host = TAILNET
    server.access_log_dir = tmp_path
    cookie, me = enroll_session(server)
    db = homecare_store.connect(server.homecare, REGISTRY.modules)
    target = patient(db, me["staff_id"])
    db.close()
    monkeypatch.setattr(hc, "mcs_patients",
                        lambda snapshot, allowed: [{"project_id": 1, "patient_name": "合成 花子"}])
    status, data = resident_request(server, "POST", "/api/hc/link",
                                    {"patient": target["patient_id"], "project": "1", "reason": "合成確認"}, cookie=cookie)
    assert status == 200, data
    entries = list(access_log.read(tmp_path))
    assert [(entry["kind"], entry["project_id"], entry["outcome"]) for entry in entries] == [
        ("homecare.link", 1, "submit")]
    status, data = resident_request(server, "POST", "/api/hc/unlink",
                                    {"patient": target["patient_id"], "project": "1", "reason": "合成修正"}, cookie=cookie)
    assert status == 200 and json.loads(data) == {"ok": True}
    entries = list(access_log.read(tmp_path))
    assert [(entry["kind"], entry["project_id"], entry["outcome"]) for entry in entries] == [
        ("homecare.link", 1, "submit"), ("homecare.unlink", 1, "submit")]

    db = homecare_store.connect(server.homecare, REGISTRY.modules)
    links.link(db, target["patient_id"], 1, actor=me["staff_id"], reason="合成確認")
    db.close()
    (tmp_path / "access_log").chmod(0o755)
    status, data = resident_request(server, "POST", "/api/hc/unlink",
                                    {"patient": target["patient_id"], "project": "1", "reason": "合成修正"}, cookie=cookie)
    assert status == 503 and json.loads(data)["error"] == "access_log_unavailable"
    db = homecare_store.connect(server.homecare, REGISTRY.modules)
    assert links.projects_of(db, target["patient_id"]) == [1]
    db.close()
    (tmp_path / "access_log").chmod(0o700)

    # A room outside the snapshot is rejected; the access record remains a submission,
    # never a successful application.
    db = homecare_store.connect(server.homecare, REGISTRY.modules)
    second = patient(db, me["staff_id"], name="合成 次郎")
    db.close()
    server.allowed = None
    status, data = resident_request(server, "POST", "/api/hc/link",
                                    {"patient": second["patient_id"], "project": 2, "reason": "合成確認"}, cookie=cookie)
    assert status == 400 and json.loads(data)["error"] == "project_not_allowed"
    entries = list(access_log.read(tmp_path))
    assert [(entry["project_id"], entry["outcome"]) for entry in entries] == [
        (1, "submit"), (1, "submit"), (2, "submit"), (2, "rejected")]


def test_register_script_is_served_and_never_builds_html():
    for asset in ("visit_map.js", "visit_route.js", "pharmacy_routes.js", "map_settings.js", "visit_map.css"):
        assert chat.FILES[asset][0] == asset
        contents = (chat.ASSETS / asset).read_text()
        assert not any(token in contents for token in ("innerHTML", "fetch(", "localStorage", "sessionStorage",
                                                        "http://", "https://", "sendBeacon", "XMLHttpRequest")), asset
    map_script = (chat.ASSETS / "visit_map.js").read_text()
    assert "© OpenStreetMap contributors" in map_script and "Open Database License" in map_script
    core_scripts = (
        "homecare_registry.js", "app_runtime.js", "homecare.js", "link_intake.js", "patient_tags.js",
        "patient_sheet.js", "patient_coverages.js", "patient_register.js", "resident_session.js", "schedule.js",
        "editor_drafts.js", "record_forms.js", "clinical.js", "patient_profile.js", "visit_memos.js",
        "visit_audio.js", "visit_transcript.js", "series.js", "absences.js", "coordination.js",
        "organizations.js", "relationships.js", "patient_files.js", "patient_workflows.js", "contact_topics.js",
        "contacts.js", "received_documents.js", "communications.js", "state_actions.js", "month_calendar.js",
        "visit_companions.js", "patient_visits.js", "visit_run.js", "facility_residents.js", "facility_sheet.js",
        "facilities.js", "round_planner.js", "office_screens.js", "staff.js", "urgent.js", "suggestions.js",
        "schedule_checks.js", "office_status.js", "office_calendar.js", "document_adaptations.js",
        "monthly_outputs.js", "recipient_output.js", "statistics.js", "meetings.js",
    )
    for name in core_scripts:
        assert chat.FILES[name][0] == name
    js = "".join((chat.ASSETS / name).read_text() for name in core_scripts)
    assert "innerHTML" not in js and "localStorage" not in js and "sessionStorage" not in js
    # the staff session is an HttpOnly cookie: it must ride same-origin requests (and only those)
    kit = (chat.ASSETS / "ui_kit.js").read_text()
    assert '"X-MCS-CSRF"' in kit and 'credentials: "same-origin"' in kit and 'credentials: "omit"' not in kit + js
    assert "csrfPost(" in js
    # Binary uploads also use the shared protected POST. Only that helper may issue a request.
    assert "fetch(" not in js and 'const upload = op === "file.upload"' in js and "{binary: upload}" in js
    assert kit.count("fetch(") == 1 and "fetch(workspaceRequest(route)" in kit
    assert '"application/octet-stream" : "application/json", "X-MCS-CSRF": csrf' in kit
    assert 'referrerPolicy: "no-referrer"' in kit and 'redirect: "error"' in kit
    assert "pharmacist" not in js, "the core screen must read occupation codes from api/hc/meta"
    pharmacy_scripts = ("patient_evidence_search.js", "pharmacy_parts.js", "pharmacy_flow.js", "pharmacy_lines.js", "pharmacy_drugs.js", "pharmacy_usage_presets.js", "pharmacy_directions.js", "pharmacy_rp_table.js", "pharmacy_schedule_fields.js", "pharmacy_infusion_fields.js", "pharmacy_preparation_fields.js", "pharmacy_prep.js", "pharmacy_defaults.js", "pharmacy_scan.js", "pharmacy_read_matches.js", "pharmacy_read_review.js", "pharmacy_read_focus.js", "pharmacy_registration.js", "pharmacy_editor.js", "pharmacy_receipts.js", "pharmacy_outcomes.js", "pharmacy_inquiries.js", "pharmacy_residuals.js", "pharmacy_matching.js", "pharmacy_history.js", "pharmacy_drug_timeline.js", "pharmacy_insurance.js", "pharmacy_requirements.js", "pharmacy_brief_digest.js", "pharmacy_discharge.js", "pharmacy_problems.js", "pharmacy_symptoms.js", "pharmacy_previsit.js", "pharmacy_visit_run.js", "pharmacy_visit_choices.js", "pharmacy_record_checklist.js", "pharmacy_chart_copy.js", "pharmacy_report_outputs.js", "pharmacy_conversation.js", "pharmacy_records.js", "pharmacy_documents.js", "pharmacy_report_set.js", "pharmacy_plans.js", "pharmacy_reports.js", "pharmacy_cooperation.js", "pharmacy.js", "pharmacy_dispensing.js", "pharmacy_care_reviews.js", "pharmacy_visit_tasks.js",
                        "pharmacy_interventions.js", "pharmacy_life.js", "pharmacy_visit_effort.js",
                        "pharmacy_onsite_checks.js", "pharmacy_visit_handoff.js", "pharmacy_home_observations.js",
                        "pharmacy_life_timeline.js", "pharmacy_wishes.js", "pharmacy_rounds.js",
                        "pharmacy_problem_candidates.js", "pharmacy_goals.js", "pharmacy_change_impact.js",
                        "pharmacy_change_worklist.js", "pharmacy_change_reasons.js", "pharmacy_state.js",
                        "pharmacy_hearing_organize.js", "pharmacy_reuse.js", "pharmacy_hearings.js")
    for name in pharmacy_scripts:
        assert chat.FILES[name][0] == name and name in (chat.ASSETS / "index.html").read_text()
        module_js = (chat.ASSETS / name).read_text()
        assert not any(token in module_js for token in ("innerHTML", "fetch(", "sessionStorage", "localStorage")), name


def test_prescriptions_keep_electronic_lines_in_order_and_require_the_master_code(db, rx_catalog):
    me = first_staff(db)
    row = patient(db, me["staff_id"])
    tablet = rx_line("合成錠A", days=14, single="1", usage="１日１回朝食後　服用", code="1011000400000000")
    powder = rx_line("合成散B", days=7, unit="g", drug_code="9999999F1020", code_system="yj")
    values = {"patient_id": row["patient_id"], "issued_on": "2026-11-20", "institution": "合成クリニック",
              "lines": [tablet, powder | {"rp_no": 2}]}
    for change, field in (({"drug_name": ""}, "drug_name"), ({"drug_code": "1"}, "drug_code"),
                          ({"drug_code": None}, "drug_code"), ({"days": 0}, "days"),
                          ({"code_system": "yj\n", "drug_code": "9999999F1020"}, "code_system"),
                          ({"code_system": "yj", "drug_code": "9999999F1020\n"}, "drug_code"),
                          ({"code_system": " yj", "drug_code": "9999999F1020"}, "code_system"),
                          ({"code_system": "yj", "drug_code": "A" * 20 + "\n"}, "drug_code"),
                          ({"started_on": "2026-02-31"}, "started_on")):
        with pytest.raises(records.InvalidFields) as error:
            prescriptions.create(db, values | {"lines": [tablet | change]}, actor=me["staff_id"])
        assert error.value.fields == ["lines.1." + field]
    with pytest.raises(records.InvalidFields) as error:
        prescriptions.create(db, values | {"lines": []}, actor=me["staff_id"])
    assert error.value.fields == ["lines"]
    legacy = {"lines": [{"drug_name": "合成散B", "dose": "1g", "usage": "朝食後", "days": 7}]}
    with pytest.raises(records.InvalidFields) as error:
        prescriptions.create(db, values | legacy, actor=me["staff_id"])
    assert {"lines.1.direction", "lines.1.dosage"} <= set(error.value.fields)
    created = prescriptions.create(db, values, actor=me["staff_id"])
    assert [line["drug_name"] for line in created["lines"]] == ["合成錠A", "合成散B"]
    assert created["lines"][0]["started_on"] is None and created["lines"][0]["ended_on"] is None
    assert created["lines"][0]["direction"] == tablet["direction"] and created["lines"][0]["dose"] == "1錠"
    assert created["lines"][1]["dosage"] == powder["dosage"]
    period = prescriptions.create(db, values | {"issued_on": "2026-11-21", "lines": [
        tablet | {"started_on": "2026-11-21", "ended_on": "2026-12-04"}]}, actor=me["staff_id"])
    assert period["lines"][0]["started_on"] == "2026-11-21" and period["lines"][0]["ended_on"] == "2026-12-04"
    with pytest.raises(records.InvalidFields) as error:
        prescriptions.create(db, values | {"lines": [tablet | {"started_on": "2026-12-04",
                                                               "ended_on": "2026-11-21"}]}, actor=me["staff_id"])
    assert error.value.fields == ["lines.1.ended_on", "lines.1.started_on"]
    with pytest.raises(ValueError, match="^stale_client$"):
        prescriptions.update(db, created["prescription_id"], legacy, expected_version=1, actor=me["staff_id"])
    updated = prescriptions.update(db, created["prescription_id"],
                                   {"lines": [powder], "prep_groups": [], "mixes": []},
                                   expected_version=1, actor=me["staff_id"])
    assert updated["version"] == 2 and [line["drug_name"] for line in updated["lines"]] == ["合成散B"]
    assert [item["prescription_id"] for item in prescriptions.for_patient(db, row["patient_id"])] == [
        period["prescription_id"], created["prescription_id"]]


def test_an_existing_ledger_moves_to_resident_mode_after_its_administrator_adds_a_login(server):
    db = homecare_store.connect(server.homecare, REGISTRY.modules)
    me = first_staff(db)  # registered in ordinary mode, with no Tailscale login yet
    server.tailnet_host = TAILNET
    # Switched too soon: nobody is staff by login, and the register is not empty, so nothing answers.
    assert resident_request(server, "GET", "/", login="admin@example.invalid") == (403, chat.UNREGISTERED)
    assert resident_request(server, "POST", "/api/hc/staff.create", BODY, login="admin@example.invalid")[0] == 403
    # Recovery: back in ordinary mode the administrator adds their own login, then resident mode admits them.
    db.close()
    server.tailnet_host = None
    status, data, _mime = post(server, {"id": me["staff_id"], "expected_version": 1, "actor": me["staff_id"],
                                        "values": {"tailscale_login": "admin@example.invalid"}}, op="staff.update")
    assert status == 200 and json.loads(data)["record"]["tailscale_login"] == "admin@example.invalid"
    server.tailnet_host = TAILNET
    # Even with the login registered, the header alone opens nothing: an enrollment is issued for
    # the staff member and redeemed into a session, and only that session authenticates.
    assert resident_request(server, "GET", "/", login="admin@example.invalid") == (403, chat.UNREGISTERED)
    import homecare_sessions
    db = homecare_store.connect(server.homecare, REGISTRY.modules)
    ticket = homecare_sessions.issue_enrollment(db, staff_id=me["staff_id"])
    db.close()
    status, data = resident_request(server, "POST", "/api/hc/enroll", {"token": ticket}, login="admin@example.invalid")
    assert status == 200, data
    db = homecare_store.connect(server.homecare, REGISTRY.modules)
    cookie = homecare_sessions.create_session(db, me["staff_id"], "admin@example.invalid")
    db.commit()
    db.close()
    session = json.loads(resident_request(server, "GET", "/api/session", login="admin@example.invalid", cookie=cookie)[1])
    assert session["user"] == {"staff_id": me["staff_id"], "name": me["name"]}


def _stamp_snapshot(path):
    """A minimal published snapshot: one full post of patient 1, observed without any own stamp."""
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE snapshot_meta (singleton INTEGER PRIMARY KEY, generation_id TEXT, generated_at REAL)")
    db.execute("INSERT INTO snapshot_meta VALUES (1, 'published-1', 1700000000.0)")
    db.execute("CREATE TABLE messages (message_id INTEGER PRIMARY KEY, project_id INTEGER, "
               "content_hash TEXT, body_state TEXT, body_text TEXT, posted_at_ts REAL)")
    db.execute("CREATE TABLE patients (project_id INTEGER PRIMARY KEY, is_archived INTEGER, "
               "patient_name TEXT, project_type TEXT)")
    db.execute("CREATE TABLE message_metadata (message_id INTEGER, source TEXT, content TEXT, "
               "checked_at REAL, last_error TEXT)")
    db.execute("CREATE TABLE followup_items (item_id TEXT, project_id INTEGER, message_id INTEGER, kind TEXT, closed_at REAL)")
    db.execute("CREATE TABLE artifacts (artifact_id INTEGER PRIMARY KEY, project_id INTEGER, message_id INTEGER, kind TEXT, "
               "content TEXT, meta TEXT, created_at REAL)")
    db.execute("INSERT INTO messages VALUES (100, 1, ?, 'full', '合成投稿100', 1700000000.0)", ("ab" * 32,))
    db.execute("INSERT INTO messages VALUES (101, 1, ?, 'full', '合成投稿101', 1700000000.0)", ("cd" * 32,))
    db.execute("INSERT INTO patients VALUES (1, 0, '合成 花子', 'patient')")
    db.execute("INSERT INTO followup_items VALUES ('item-100', 1, 100, 'mention', NULL)")
    db.execute("INSERT INTO followup_items VALUES ('item-101', 1, 101, 'mention', NULL)")
    observed = json.dumps({"reactions": {"value": [{"type": "viewed", "count": 2, "self_reacted": False}],
                                         "observed_at": 1700000000.0}})
    db.execute("INSERT INTO message_metadata VALUES (100, 'capture', ?, 1700000000.0, NULL)", (observed,))
    db.execute("INSERT INTO message_metadata VALUES (101, 'capture', ?, 1700000000.0, NULL)", (observed,))
    db.commit()
    db.close()


def test_resident_stamp_endpoint_queues_only_server_verified_operations(server, tmp_path, monkeypatch):
    import mcs_util
    snapshot = tmp_path / "ledger-snapshot.db"
    _stamp_snapshot(snapshot)
    intake = tmp_path / "cmd_int"
    intake.mkdir()
    server.snapshot = snapshot
    server.cmd_int = intake
    server.allowed = None
    server.access_log_dir = tmp_path
    server.tailnet_host = TAILNET
    cookie, staff = enroll_session(server)
    cfg = {"mcs_account_user_id": 77, "stamps": {"enabled": True, "operators": [f"homecare:{staff['staff_id']}"]}}
    conf = tmp_path / "config.json"
    conf.write_text(json.dumps(cfg))
    monkeypatch.setattr(mcs_util, "CONF_PATH", conf)
    body = {"project_id": 1, "message_id": 100, "op": "add", "reaction_type": "accepted", "reason": "確認しました",
            "generation_id": "published-1"}
    # No session, bad CSRF, or an operator outside stamps.operators never queues anything.
    assert resident_request(server, "POST", "/api/hc/stamp", body)[0] == 403
    bad_csrf = [("Host", TAILNET), ("Origin", "https://" + TAILNET), ("Sec-Fetch-Site", "same-origin"),
                ("Content-Type", "application/json"), ("Content-Length", str(len(json.dumps(body).encode()))),
                ("X-MCS-CSRF", "wrong")]
    assert resident_request(server, "POST", "/api/hc/stamp", body, cookie=cookie, headers=bad_csrf)[0] == 403
    cfg["stamps"]["operators"] = ["homecare:999"]
    conf.write_text(json.dumps(cfg))
    assert resident_request(server, "POST", "/api/hc/stamp", body, cookie=cookie)[0] == 403
    cfg["stamps"]["operators"] = [f"homecare:{staff['staff_id']}"]
    conf.write_text(json.dumps(cfg))
    # Extra browser-supplied fields — the actor above all — are refused, never trusted.
    assert resident_request(server, "POST", "/api/hc/stamp", {**body, "actor": "homecare:1"},
                            cookie=cookie)[0] == 400
    assert resident_request(server, "POST", "/api/hc/stamp", {**body, "project_id": 2}, cookie=cookie)[0] == 400
    assert resident_request(server, "POST", "/api/hc/stamp", {**body, "reason": "  "}, cookie=cookie)[0] == 400
    for invalid in ({"reaction_type": []}, {"reaction_type": {}}, {"reaction_type": None},
                    {"op": "cancel", "reaction_type": "accepted"}, {"op": "cancel", "reaction_type": None}):
        status, data = resident_request(server, "POST", "/api/hc/stamp", {**body, **invalid}, cookie=cookie)
        assert status == 400 and json.loads(data)["error"] == "bad_request"
    for oversized in ({**body, "project_id": 2**63}, {**body, "message_id": 2**63}):
        assert resident_request(server, "POST", "/api/hc/stamp", oversized, cookie=cookie)[0] == 400
    # A page from before generation checks, or a different generation, cannot approve the current post.
    legacy = {k: v for k, v in body.items() if k != "generation_id"}
    for stale in (legacy, {**body, "generation_id": "published-0"}, {**body, "generation_id": None},
                  {**body, "generation_id": 1}):
        status, data = resident_request(server, "POST", "/api/hc/stamp", stale, cookie=cookie)
        assert status == 400 and json.loads(data)["error"] == "stamp_snapshot_changed"
    assert list(intake.iterdir()) == []
    # A valid operation queues exactly one validated local command in the explicit intake.
    status, data = resident_request(server, "POST", "/api/hc/stamp", body, cookie=cookie)
    assert status == 200, data
    answer = json.loads(data)
    assert answer["outcome"] == "queued"  # never "sent" — the wire result is the ledger's receipt
    published = list(intake.iterdir())
    assert len(published) == 1
    req = json.loads(published[0].read_text())
    assert req["cmd"] == "ops.mcs_reaction_local" and req["actor"] == f"homecare:{staff['staff_id']}"
    assert req["mcs_user_id"] == 77 and req["source_hash"] == "ab" * 32
    assert "generation_id" not in req
    assert req["expected_own"] == {"type": None, "observed_at": 1700000000.0}
    assert req["reaction_type"] == "accepted" and req["reason"] == "確認しました"
    assert published[0].name == req["command_id"] + ".json"
    import access_log
    entries = [entry for entry in access_log.read(tmp_path) if entry.get("op") == "stamp"]
    assert len(entries) == 1 and entries[0]["outcome"] == "submit"
    # A cancel against no observed own stamp never reaches the intake.
    cancel = {"project_id": 1, "message_id": 100, "op": "cancel", "reason": "取消", "generation_id": "published-1"}
    status, data = resident_request(server, "POST", "/api/hc/stamp", cancel, cookie=cookie)
    assert status == 400 and json.loads(data)["error"] == "stamp_own_changed"
    # An unwritable intake answers unavailable rather than pretending.
    server.cmd_int = tmp_path / "missing"
    status, data = resident_request(server, "POST", "/api/hc/stamp", body, cookie=cookie)
    assert status == 503 and json.loads(data) == {"error": "stamp_unavailable"}
    server.cmd_int = intake
    import notify_spool
    publish_file = notify_spool.publish_file
    monkeypatch.setattr(notify_spool, "publish_file",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("synthetic")))
    status, data = resident_request(server, "POST", "/api/hc/stamp", body, cookie=cookie)
    uncertain = json.loads(data)
    assert status == 503 and uncertain["outcome"] == "unknown" and "error" not in uncertain
    assert uncertain["command_id"] != answer["command_id"]
    monkeypatch.setattr(notify_spool, "publish_file", publish_file)
    entries = [entry for entry in access_log.read(tmp_path) if entry.get("op") == "stamp"]
    assert [entry["outcome"] for entry in entries[-2:]] == ["submit", "enqueue_failed"]
    # An operation whose submission cannot be recorded is never published.
    before = set(intake.iterdir())
    monkeypatch.setattr(access_log, "record", lambda *a, **k: (_ for _ in ()).throw(OSError("synthetic")))
    status, data = resident_request(server, "POST", "/api/hc/stamp", body, cookie=cookie)
    assert status == 503 and json.loads(data)["error"] == "access_log_unavailable"
    assert set(intake.iterdir()) == before


def test_resident_stamp_batch_endpoint_queues_server_verified_entries(server, tmp_path, monkeypatch):
    import mcs_util
    snapshot = tmp_path / "ledger-snapshot.db"
    _stamp_snapshot(snapshot)
    intake = tmp_path / "cmd_int"
    intake.mkdir()
    server.snapshot = snapshot
    server.cmd_int = intake
    server.allowed = None
    server.access_log_dir = tmp_path
    server.tailnet_host = TAILNET
    cookie, staff = enroll_session(server)
    actor = f"homecare:{staff['staff_id']}"
    cfg = {"mcs_account_user_id": 77, "stamps": {"enabled": True, "operators": [actor]}}
    conf = tmp_path / "config.json"
    conf.write_text(json.dumps(cfg))
    monkeypatch.setattr(mcs_util, "CONF_PATH", conf)
    body = {"items": [{"project_id": 1, "message_id": 100}, {"project_id": 1, "message_id": 101}],
            "reason": "巡回で確認しました", "generation_id": "published-1"}
    assert resident_request(server, "POST", "/api/hc/stamp-batch", body)[0] == 403
    assert resident_request(server, "POST", "/api/hc/stamp-batch", {**body, "actor": staff["staff_id"]},
                            cookie=cookie)[0] == 400
    assert resident_request(server, "POST", "/api/hc/stamp-batch",
                            {**body, "items": body["items"] * 11}, cookie=cookie)[0] == 400
    assert resident_request(server, "POST", "/api/hc/stamp-batch",
                            {**body, "items": [body["items"][0], body["items"][0]]}, cookie=cookie)[0] == 400
    guard_db = sqlite3.connect(snapshot)
    guard_db.execute("INSERT INTO followup_items VALUES ('item-100-urgent', 1, 100, 'urgent', NULL)")
    guard_db.commit()
    forbidden, forbidden_body = resident_request(server, "POST", "/api/hc/stamp-batch", body, cookie=cookie)
    assert (forbidden, json.loads(forbidden_body)["error"]) == (400, "batch_forbidden_kind")
    guard_db.execute("DELETE FROM followup_items WHERE item_id='item-100-urgent'")
    guard_db.commit()
    guard_db.close()
    assert resident_request(server, "POST", "/api/hc/stamp-batch", {**body, "generation_id": "published-0"},
                            cookie=cookie)[0] == 400
    assert list(intake.iterdir()) == []
    status, data = resident_request(server, "POST", "/api/hc/stamp-batch", body, cookie=cookie)
    assert status == 200, data
    answer = json.loads(data)
    assert answer["outcome"] == "queued" and len(answer["entries"]) == 2
    published = list(intake.iterdir())
    assert len(published) == 1 and published[0].name == answer["command_id"] + ".json"
    req = json.loads(published[0].read_text())
    assert req["cmd"] == "ops.mcs_reaction_local_batch" and req["actor"] == actor
    assert "project_id" not in req and req["mcs_user_id"] == 77
    assert req["op"] == "add" and req["reaction_type"] == "accepted"
    assert [entry["message_id"] for entry in req["entries"]] == [100, 101]
    assert [entry["entry_command_id"] for entry in req["entries"]] == [
        entry["entry_command_id"] for entry in answer["entries"]]
    assert req["entries"][0]["source_hash"] == "ab" * 32
    assert req["entries"][1]["source_hash"] == "cd" * 32
    assert all(entry["expected_own"] == {"type": None, "observed_at": 1700000000.0}
               for entry in req["entries"])
    import access_log
    entries = [entry for entry in access_log.read(tmp_path) if entry.get("op") == "stamp"]
    assert len(entries) == 1 and entries[0]["outcome"] == "submit"


def test_resident_stamp_batch_cancel_and_status_read_only_published_receipts(server, tmp_path):
    import uuid
    server.tailnet_host = TAILNET
    server.access_log_dir = tmp_path
    intake = tmp_path / "cmd_int"
    intake.mkdir()
    results = tmp_path / "cmd_results"
    results.mkdir()
    server.cmd_int = intake
    cookie, staff = enroll_session(server)
    batch_id = str(uuid.uuid4())
    status, data = resident_request(server, "POST", "/api/hc/stamp-batch-cancel",
                                    {"batch_command_id": batch_id, "reason": "送信を止めます"}, cookie=cookie)
    assert status == 200, data
    cancel_answer = json.loads(data)
    assert cancel_answer["outcome"] == "queued" and cancel_answer["batch_command_id"] == batch_id
    published = list(intake.iterdir())
    assert len(published) == 1
    cancel = json.loads(published[0].read_text())
    assert cancel["cmd"] == "ops.mcs_reaction_local_batch_cancel"
    assert cancel["actor"] == f"homecare:{staff['staff_id']}"
    assert resident_request(server, "POST", "/api/hc/stamp-batch-cancel",
                            {"batch_command_id": batch_id, "reason": ""}, cookie=cookie)[0] == 400

    status, data = resident_request(server, "GET", f"/api/hc/stamp-batch-status?id={batch_id}", cookie=cookie)
    assert status == 200 and json.loads(data) == {"state": "queued", "entries": []}
    first, second = str(uuid.uuid4()), str(uuid.uuid4())
    (results / (batch_id + ".json")).write_text(json.dumps({
        "outcome": "applied", "actor": f"homecare:{staff['staff_id']}",
        "cmd": "ops.mcs_reaction_local_batch",
        "entries": [{"entry_command_id": first, "project_id": 1, "message_id": 100},
                    {"entry_command_id": second, "project_id": 1, "message_id": 101}]}))
    (results / (first + ".json")).write_text(json.dumps({"stamp_state": "confirmed"}))
    (results / (second + ".json")).write_text(json.dumps(
        {"outcome": "applied", "stamp_state": "rejected", "stamp_error": "stamp_target_changed"}))
    status, data = resident_request(server, "GET", f"/api/hc/stamp-batch-status?id={batch_id}", cookie=cookie)
    answer = json.loads(data)
    assert status == 200 and answer["state"] == "partial"
    assert [(entry["message_id"], entry["state"]) for entry in answer["entries"]] == [
        (100, "confirmed"), (101, "rejected")]
    assert answer["entries"][1]["error"] == "stamp_target_changed"
    (results / (second + ".json")).write_text(json.dumps({"stamp_state": "confirmed"}))
    status, data = resident_request(server, "GET", f"/api/hc/stamp-batch-status?id={batch_id}", cookie=cookie)
    assert json.loads(data)["state"] == "confirmed"
    assert resident_request(server, "GET", "/api/hc/stamp-batch-status?id=../secret", cookie=cookie)[0] == 400
    assert resident_request(server, "GET", f"/api/hc/stamp-batch-status?id={batch_id}", cookie=None)[0] == 403


def test_resident_stamp_after_rename_error_keeps_one_checkable_command(server, tmp_path, monkeypatch):
    import mcs_util
    import safe_io

    server.snapshot = tmp_path / "snapshot.db"
    _stamp_snapshot(server.snapshot)
    server.cmd_int = tmp_path / "cmd_int"
    server.cmd_int.mkdir()
    server.tailnet_host = TAILNET
    server.access_log_dir = tmp_path
    cookie, staff = enroll_session(server)
    actor = f"homecare:{staff['staff_id']}"
    cfg = {"mcs_account_user_id": 77, "stamps": {"enabled": True, "operators": [actor]}}
    conf = tmp_path / "config.json"
    conf.write_text(json.dumps(cfg))
    monkeypatch.setattr(mcs_util, "CONF_PATH", conf)
    results = tmp_path / "cmd_results"
    results.mkdir()
    sync = safe_io.fsync_dir

    def take_then_fail(path, **kwargs):
        if Path(path) != server.cmd_int:
            return sync(path, **kwargs)
        # The consumer can take the command before the producer learns that syncing failed.
        command, = server.cmd_int.glob("*.json")
        command.rename(tmp_path / "consumed.json")
        raise OSError("synthetic directory sync failure")

    monkeypatch.setattr(safe_io, "fsync_dir", take_then_fail)
    body = {"project_id": 1, "message_id": 100, "op": "add", "reaction_type": "accepted",
            "reason": "合成の確認", "generation_id": "published-1"}
    status, data = resident_request(server, "POST", "/api/hc/stamp", body, cookie=cookie)
    command = json.loads((tmp_path / "consumed.json").read_text())
    cid = command["command_id"]
    assert status == 503 and json.loads(data) == {"outcome": "unknown", "command_id": cid}
    assert command["actor"] == actor and not list(server.cmd_int.iterdir())
    (results / f"{cid}.json").write_text(json.dumps({"actor": actor, "project_id": 1, "stamp_state": "confirmed"}))
    status, data = resident_request(server, "GET", f"/api/hc/stamp-status?id={cid}", cookie=cookie)
    assert status == 200 and json.loads(data) == {"state": "confirmed"}


def test_resident_stamp_cancel_binds_to_displayed_post_and_own_stamp(tmp_path):
    import local_chat_stamps
    snapshot = tmp_path / "ledger-snapshot.db"
    _stamp_snapshot(snapshot)
    handler = SimpleNamespace(server=SimpleNamespace(allowed={1}), user={"staff_id": 1})
    cancel = {"project_id": 1, "message_id": 100, "op": "cancel", "reason": "取消", "generation_id": "published-1"}
    db = sqlite3.connect(snapshot)
    db.row_factory = sqlite3.Row
    try:
        for version, kind in enumerate(("viewed", "accepted"), 1):
            value = [{"type": kind, "count": 1, "self_reacted": True}]
            metadata = {"reactions": {"value": value, "observed_at": 1700000000.0 + version}}
            db.execute("UPDATE message_metadata SET content=?", (json.dumps(metadata),))
            db.execute("UPDATE snapshot_meta SET generation_id=?", (f"published-{version}",))
            if version == 2:
                db.execute("UPDATE messages SET content_hash=?", ("cd" * 32,))
                assert local_chat_stamps._command(handler, db, cancel, 77) == (None, "stamp_snapshot_changed")
            current = {**cancel, "generation_id": f"published-{version}"}
            req, error = local_chat_stamps._command(handler, db, current, 77)
            assert error is None and req["expected_own"]["type"] == kind
        db.execute("DELETE FROM snapshot_meta")
        assert local_chat_stamps._command(handler, db, cancel, 77) == (None, "snapshot_unavailable")
    finally:
        db.close()


@pytest.mark.parametrize("raw, reason, code, error", [
    ('{"provider_settings":{}}', "config_unreadable", 503, "config_unreadable"),
    ("{", "config_unreadable", 503, "config_unreadable"),
    ("[]", "config_unreadable", 503, "config_unreadable"),
    ("", "config_unreadable", 503, "config_unreadable"),
    ("{}", "sending_disabled", 403, "stamp_not_allowed"),
    (None, "sending_disabled", 403, "stamp_not_allowed"),
])
def test_resident_stamp_reports_unreadable_provider_settings(server, tmp_path, monkeypatch, raw, reason, code, error):
    """Unreadable settings leave the session intact and cause a 503 before admission."""
    import mcs_util
    snapshot = tmp_path / "ledger-snapshot.db"
    _stamp_snapshot(snapshot)
    intake = tmp_path / "cmd_int"
    intake.mkdir()
    server.snapshot = snapshot
    server.cmd_int = intake
    server.access_log_dir = tmp_path
    server.tailnet_host = TAILNET
    cookie, _ = enroll_session(server)
    conf = tmp_path / "config.json"
    monkeypatch.setattr(mcs_util, "CONF_PATH", conf)
    if raw is not None:
        conf.write_text(raw)
    status, data = resident_request(server, "GET", "/api/session", cookie=cookie)
    assert status == 200 and json.loads(data)["stamps"] == reason
    body = {"project_id": 1, "message_id": 100, "op": "add", "reaction_type": "accepted", "reason": "確認しました",
            "generation_id": "published-1"}
    status, data = resident_request(server, "POST", "/api/hc/stamp", body, cookie=cookie)
    assert status == code and json.loads(data)["error"] == error
    assert list(intake.iterdir()) == []


def test_resident_stamp_status_reads_only_the_published_receipt(server, tmp_path):
    import uuid
    server.tailnet_host = TAILNET
    server.access_log_dir = tmp_path
    intake = tmp_path / "cmd_int"
    intake.mkdir()
    results = tmp_path / "cmd_results"
    results.mkdir()
    server.cmd_int = intake
    cookie, _staff = enroll_session(server)
    command_id = str(uuid.uuid4())
    # nothing published yet: the operation still waits for its drain
    status, data = resident_request(server, "GET", f"/api/hc/stamp-status?id={command_id}", cookie=cookie)
    assert status == 200 and json.loads(data)["state"] == "queued"
    # A published path that cannot be read is not evidence the operation is still waiting.
    result = results / (command_id + ".json")
    result.mkdir()
    status, data = resident_request(server, "GET", f"/api/hc/stamp-status?id={command_id}", cookie=cookie)
    assert status == 200 and json.loads(data) == {"state": "unknown"}
    result.rmdir()
    for malformed in (b"[]", b"\xff", b"[" * 2000 + b"]" * 2000):
        result.write_bytes(malformed)
        status, data = resident_request(server, "GET", f"/api/hc/stamp-status?id={command_id}", cookie=cookie)
        assert status == 200 and json.loads(data) == {"state": "unknown"}
    for outcome, expected in (("confirmed", "confirmed"), ("rejected", "rejected"), ("unknown", "unknown"),
                              ("queued", "queued")):
        (results / (command_id + ".json")).write_text(json.dumps({"stamp_state": outcome, "error": "x"}))
        status, data = resident_request(server, "GET", f"/api/hc/stamp-status?id={command_id}", cookie=cookie)
        assert json.loads(data)["state"] == expected
    (results / (command_id + ".json")).write_text(json.dumps(
        {"outcome": "rejected", "error": "stamp_not_allowed"}))
    status, data = resident_request(server, "GET", f"/api/hc/stamp-status?id={command_id}", cookie=cookie)
    assert json.loads(data) == {"state": "rejected", "error": "stamp_not_allowed"}
    (results / (command_id + ".json")).write_text(json.dumps(
        {"outcome": "applied", "stamp_state": "rejected", "stamp_error": "stamp_own_changed"}))
    status, data = resident_request(server, "GET", f"/api/hc/stamp-status?id={command_id}", cookie=cookie)
    assert json.loads(data) == {"state": "rejected", "error": "stamp_own_changed"}
    # a malformed id never reaches the filesystem, and there is no path traversal
    assert resident_request(server, "GET", "/api/hc/stamp-status?id=../secret", cookie=cookie)[0] == 400
    assert resident_request(server, "GET", f"/api/hc/stamp-status?id={command_id}", cookie=None)[0] == 403


def test_resident_startup_can_enroll_before_the_first_snapshot(tmp_path, monkeypatch):
    """The resident server may start for enrollment while every MCS read still fails closed."""
    created = {}

    class FakeServer:
        def __init__(self, snapshot, allowed, *args, **kwargs):
            created["snapshot"] = snapshot
            created["kwargs"] = kwargs
            self.tailnet_host = kwargs.get("tailnet_host")
            self.url = "https://example.invalid/"
            self.socket_path = kwargs.get("socket_path")
            self.https_identity = kwargs.get("https_identity")

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def serve_forever(self):
            pass

    monkeypatch.setattr(chat, "ChatServer", FakeServer)
    missing = tmp_path / "missing-snapshot.db"
    socket_path = tmp_path / "local-chat.sock"
    chat.main([
        "--snapshot", str(missing), "--all-patients",
        "--homecare-db", str(tmp_path / "homecare.db"),
        "--socket", str(socket_path), "--tailnet-host", "mac-mini.example-tailnet.ts.net",
        "--access-log-dir", str(tmp_path)])
    assert created["snapshot"] == missing
    assert created["kwargs"]["tailnet_host"] == "mac-mini.example-tailnet.ts.net"


def test_unpublished_snapshot_reads_fail_closed_as_unavailable(tmp_path):
    """A present but unpublished snapshot is a 503, not a request-shape error."""
    unpublished = tmp_path / "unpublished.db"
    sqlite3.connect(unpublished).close()
    handler = chat.ChatHandler.__new__(chat.ChatHandler)
    handler.server = SimpleNamespace(snapshot=unpublished, allowed=None, homecare=None)
    sent = []
    handler._send = lambda *args: sent.append(args)
    handler._mcs("patients", "")
    assert sent[0][0] == 503
    assert sent[0][1] == b'{"error": "snapshot_unavailable"}'


def test_output_route_returns_csv_bytes_with_a_download_header(server):
    db = homecare_store.connect(server.homecare, REGISTRY.modules)
    me = first_staff(db)
    row = patient(db, me["staff_id"])
    visits.create(db, REGISTRY, {"patient_id": row["patient_id"], "kind": "pharmacy.home_visit",
                                 "visit_date": "2026-06-15"}, actor=me["staff_id"])
    db.close()
    status, data, mime, headers = post(server, {"actor": me["staff_id"], "report": "daily-visits", "format": "csv",
                                                "scope": {"date": "2026-06-15"}}, op="output")
    assert status == 200 and mime.startswith("text/csv") and data.startswith(b"\xef\xbb\xbf")
    assert any(name == "Content-Disposition" and "daily-visits-2026-06-15.csv" in value for name, value in headers)


def test_staff_security_marks_only_the_screen_that_asks(server):
    server.tailnet_host = TAILNET
    first, me = enroll_session(server)
    second, _other = enroll_session(server)

    def sessions(cookie):
        status, raw = resident_request(server, "GET", f"/api/hc/staff-security?staff_id={me['staff_id']}", cookie=cookie)
        assert status == 200 and cookie.encode() not in raw
        return json.loads(raw)["sessions"]

    seen_first, seen_second = sessions(first), sessions(second)
    assert len(seen_first) == 2 and [row["current"] for row in seen_first].count(True) == 1
    assert {row["session_id"] for row in seen_first if row["current"]} != {
        row["session_id"] for row in seen_second if row["current"]}
    status, _raw = resident_request(server, "GET", f"/api/hc/staff-security?staff_id={me['staff_id']}&current=1",
                                    cookie=first)
    assert status == 400, "the page cannot name another session as its own"

"""お薬手帳のコードの写真を受ける経路（#1429 の G5）。読み取り器は合成の結果を返すスタブで、写真は使わない。"""
from __future__ import annotations

from contextlib import closing
import io
from email.message import Message
import sqlite3
import subprocess
from types import SimpleNamespace

import pytest

import homecare_catalog
import homecare_links
import homecare_records
import homecare_settings
import homecare_store
import local_chat_homecare as hc
import local_chat_pharmacy_read as route
import local_chat_qr
import mcs_local_chat as chat
import pharmacy_read_session as read_session
import pharmacy_rx_products as products
from techo_testkit import encode, example, split

REGISTRY = homecare_catalog.registry(["pharmacy"])
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 60
ITEM = {"name": "合成薬A錠５ｍｇ", "unit": "錠", "form_code": "1", "generic_name": "合成成分A", "generic": False}


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    db = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    admin = homecare_records.create(db, "staff", {"name": "合成 職員"}, actor=None, registry=REGISTRY)["staff_id"]
    patient = homecare_records.create(db, "patient", {"name": "合成 花子", "kana": "ゴウセイ ハナコ",
                                                      "birth_date": "1955-01-01", "phone": "0"},
                                      actor=admin, registry=REGISTRY)["patient_id"]
    outside = homecare_records.create(db, "patient", {"name": "合成 外", "phone": "0"},
                                      actor=admin, registry=REGISTRY)["patient_id"]
    homecare_links.link(db, patient, 11, actor=admin)
    homecare_links.link(db, outside, 12, actor=admin)
    with homecare_store.transaction(db):
        homecare_settings.update_tx(db, REGISTRY, admin, [
            {"key": read_session.SETTING_ENABLED, "value": True, "expected_version": 0},
            {"key": read_session.SETTING_CODE, "value": "1349000001", "expected_version": 0}],
            reason="合成の理由", admin=True, resident=True)
    db.close()
    monkeypatch.setattr(read_session, "STORE", read_session.Store())
    monkeypatch.setattr(products, "_lookup", lambda codes: {code: ITEM for code in codes if code == "690000001"})
    monkeypatch.setattr(read_session, "_candidate_lookup", lambda codes, names: {})
    return tmp_path / "homecare.db", admin, patient, outside


def reader(monkeypatch, *results):
    """読み取り器のスタブ。呼ばれた写真の数を数える。"""
    calls = []

    def extract(image):
        calls.append(len(image))
        result = results[len(calls) - 1]
        if isinstance(result, Exception):
            raise result
        return [local_chat_qr.Symbol(raw, None) for raw in result], 0
    monkeypatch.setattr(local_chat_qr, "extract", extract)
    return calls


def handler(ledger_path, staff_id, *, patient=None, scan_id=None, body=JPEG, tailnet=True, user=True, csrf=True,
            allowed=None):
    obj = chat.ChatHandler.__new__(chat.ChatHandler)
    obj.server = SimpleNamespace(tailnet_host="unit.test.ts.net" if tailnet else None, csrf="token",
                                 homecare=str(ledger_path), homecare_registry=REGISTRY, allowed=allowed,
                                 snapshot=ledger_path.parent / "unused", route_settings=None)
    obj.user = {"staff_id": staff_id} if user else None
    obj.rfile = io.BytesIO(body)
    obj.headers = Message()
    obj.headers["Content-Length"] = str(len(body))
    obj.headers["Content-Type"] = "application/octet-stream"
    obj.headers["Cookie"] = f"{hc.SESSION_COOKIE}=synthetic-browser"
    obj.headers["X-MCS-CSRF"] = (hc.browser_csrf("token", "synthetic-browser", obj.user) if csrf else None) or "invalid"
    if patient is not None:
        obj.headers["X-MCS-Patient"] = str(patient)
    if scan_id is not None:
        obj.headers["X-MCS-Scan"] = scan_id
    sent, answers = [], []
    obj._send = lambda *args, **kw: sent.append(args)
    obj._json = lambda code, payload, headers=(), **kw: answers.append((code, payload))
    obj._error = lambda code, text: answers.append((code, {"error": text}))
    return obj, sent, answers


def test_two_photos_of_a_split_code_give_a_draft(ledger, monkeypatch):
    path, staff, patient, _ = ledger
    first, second = split(example(), 4)
    calls = reader(monkeypatch, [first], [second])
    obj, _, answers = handler(path, staff, patient=patient)
    route.scan(obj)
    [(status, waiting)] = answers
    assert status == 200 and waiting["missing"] == [1] and waiting["drafts"] == []
    obj, _, answers = handler(path, staff, patient=patient, scan_id=waiting["scan_id"])
    route.scan(obj)
    [(status, done)] = answers
    assert status == 200 and done["missing"] == [] and done["drafts"][0]["record"]["lines"]
    assert calls == [len(JPEG), len(JPEG)]


@pytest.mark.parametrize("case", ["normal_launch", "no_session", "no_csrf"])
def test_the_route_needs_the_resident_session_and_csrf(ledger, monkeypatch, case):
    path, staff, patient, _ = ledger
    calls = reader(monkeypatch, [encode(example())])
    obj, sent, answers = handler(path, staff, patient=patient, tailnet=case != "normal_launch",
                                 user=case != "no_session", csrf=case != "no_csrf")
    route.scan(obj)
    assert sent and sent[0][0] == (404 if case == "normal_launch" else 403) and not answers and not calls


@pytest.mark.parametrize("headers", [{}, {"patient": "0"}, {"patient": "1x"}, {"patient": "01"}])
def test_a_missing_or_malformed_patient_header_is_refused(ledger, monkeypatch, headers):
    path, staff, _, _ = ledger
    calls = reader(monkeypatch, [encode(example())])
    obj, _, answers = handler(path, staff, **headers)
    route.scan(obj)
    assert answers == [(400, {"error": "bad_request"})] and not calls


def test_checks_before_the_photo_is_read(ledger, monkeypatch):
    path, staff, patient, outside = ledger
    calls = reader(monkeypatch, [encode(example())])
    # 範囲の外の患者
    obj, _, answers = handler(path, staff, patient=outside, allowed={11})
    route.scan(obj)
    assert answers == [(400, {"error": "project_not_allowed"})]
    # 無効の設定
    db = homecare_store.connect(path, REGISTRY.modules)
    with homecare_store.transaction(db):
        homecare_settings.update_tx(db, REGISTRY, staff, [
            {"key": read_session.SETTING_ENABLED, "value": False, "expected_version": 1}],
            reason="合成の理由", admin=True, resident=True)
    db.close()
    obj, _, answers = handler(path, staff, patient=patient)
    route.scan(obj)
    assert answers == [(400, {"error": "scan_unavailable"})]
    assert not calls, "写真は読まない"


@pytest.mark.parametrize(("reason", "code"), [("qr_image", "scan_image_invalid"), ("qr_timeout", "scan_timeout"),
                                              ("qr_unavailable", "scan_unavailable"), ("qr_busy", "scan_limit"),
                                              ("qr_too_many", "scan_too_many"), ("qr_failed", "scan_image_invalid"),
                                              ("qr_too_large", "scan_too_large")])
def test_reader_failures_answer_a_fixed_code(ledger, monkeypatch, reason, code):
    path, staff, patient, _ = ledger
    reader(monkeypatch, local_chat_qr.QrError(reason))
    obj, _, answers = handler(path, staff, patient=patient)
    route.scan(obj)
    assert answers == [(400, {"error": code})]
    assert read_session.STORE._scans == {}


def test_an_unknown_continuation_is_expired(ledger, monkeypatch):
    path, staff, patient, _ = ledger
    reader(monkeypatch, [encode(example())])
    obj, _, answers = handler(path, staff, patient=patient, scan_id="A" * 32)
    route.scan(obj)
    assert answers == [(400, {"error": "scan_expired"})]


def test_continuation_never_looks_up_another_patient_or_reads_the_body(ledger, monkeypatch):
    path, staff, patient, outside = ledger
    first, last = split(example(), 4)
    calls = reader(monkeypatch, [first], [last])
    obj, _, answers = handler(path, staff, patient=patient, allowed={11})
    route.scan(obj)
    scan_id = answers[0][1]["scan_id"]
    for number in (outside, outside + 1):
        obj, _, answers = handler(path, staff, patient=number, allowed={11}, scan_id=scan_id)
        route.scan(obj)
        assert answers == [(400, {"error": "scan_expired"})]
        assert obj.rfile.tell() == 0 and calls == [len(JPEG)]
    obj, _, answers = handler(path, staff, patient=patient, allowed={11}, scan_id=scan_id)
    route.scan(obj)
    assert answers[0][1]["drafts"]


@pytest.mark.parametrize("action", ["logout", "discard"])
def test_cancellation_during_first_decode_cannot_recreate_the_scan(ledger, monkeypatch, action):
    path, staff, patient, _ = ledger

    def extract(image):
        scan_id, = read_session.STORE._scans
        if action == "logout":
            route.signed_out(staff)
        else:
            read_session.discard({"scan_id": scan_id}, staff_id=staff)
        return [local_chat_qr.Symbol(encode(example()), None)], 0

    monkeypatch.setattr(local_chat_qr, "extract", extract)
    obj, _, answers = handler(path, staff, patient=patient)
    route.scan(obj)
    assert answers == [(400, {"error": "scan_expired"})]
    assert not read_session.STORE._scans and not read_session.STORE._reads


def test_decode_failure_releases_the_slot_but_keeps_the_previous_photo(ledger, monkeypatch):
    path, staff, patient, _ = ledger
    first, second = split(example(), 4)
    reader(monkeypatch, [first], local_chat_qr.QrError("qr_image"), [second])
    obj, _, answers = handler(path, staff, patient=patient)
    route.scan(obj)
    scan_id = answers[0][1]["scan_id"]
    obj, _, answers = handler(path, staff, patient=patient, scan_id=scan_id)
    route.scan(obj)
    assert answers == [(400, {"error": "scan_image_invalid"})]
    obj, _, answers = handler(path, staff, patient=patient, scan_id=scan_id)
    route.scan(obj)
    assert answers[0][1]["drafts"]


@pytest.mark.parametrize("change,code", [("patient", "version_conflict"), ("settings", "version_conflict"),
                                          ("staff", "actor_required"), ("scope", "project_not_allowed")])
def test_decode_has_no_open_database_and_rechecks_authorization_and_versions(ledger, monkeypatch, change, code):
    path, staff, patient, _ = ledger
    opened = []
    original = homecare_store.connect_readonly

    def capture(*args, **kwargs):
        opened.append(original(*args, **kwargs))
        return opened[-1]

    def extract(image):
        assert opened
        for prior in opened:
            with pytest.raises(sqlite3.ProgrammingError):
                prior.execute("SELECT 1")
        with closing(homecare_store.connect(path, REGISTRY.modules)) as db:
            if change == "patient":
                current = homecare_records.get(db, "patient", patient)
                homecare_records.update(db, "patient", patient, {"phone": "111"}, actor=staff,
                                        registry=REGISTRY, expected_version=current["version"])
            elif change == "settings":
                with homecare_store.transaction(db):
                    for version, value in enumerate((False, True), 1):
                        homecare_settings.update_tx(db, REGISTRY, staff, [
                            {"key": read_session.SETTING_ENABLED, "value": value, "expected_version": version}],
                            reason="合成の理由", admin=True, resident=True)
            elif change == "scope":
                homecare_links.unlink(db, patient, 11, actor=staff)
            else:
                db.execute("UPDATE staff SET active=0 WHERE staff_id=?", (staff,))
        return [local_chat_qr.Symbol(encode(example()), None)], 0

    monkeypatch.setattr(homecare_store, "connect_readonly", capture)
    monkeypatch.setattr(local_chat_qr, "extract", extract)
    obj, _, answers = handler(path, staff, patient=patient, allowed={11})
    route.scan(obj)
    assert answers == [(409 if code == "version_conflict" else 400, {"error": code})]
    assert not read_session.STORE._scans and not read_session.STORE._reads


@pytest.mark.parametrize("cancel", ["logout", "discard", "expired"])
def test_late_result_of_an_added_photo_cannot_revive_read_ids(ledger, monkeypatch, cancel):
    path, staff, patient, _ = ledger
    store = read_session.STORE
    now = [1000]
    store._clock = lambda: now[0]
    reader(monkeypatch, [encode(example())])
    obj, _, answers = handler(path, staff, patient=patient)
    route.scan(obj)
    scan_id = answers[0][1]["scan_id"]
    assert store._reads

    def cancel_during_decode(image):
        if cancel == "logout":
            route.signed_out(staff)
        elif cancel == "expired":
            now[0] += read_session.SCAN_SECONDS
        else:
            read_session.discard({"scan_id": scan_id}, staff_id=staff)
        return [local_chat_qr.Symbol(encode(example(date="R061202")), None)], 0

    monkeypatch.setattr(local_chat_qr, "extract", cancel_during_decode)
    obj, _, answers = handler(path, staff, patient=patient, scan_id=scan_id)
    route.scan(obj)
    assert answers == [(400, {"error": "scan_expired"})]
    assert not store._scans and not store._reads


def test_json_and_duplicate_security_headers_are_not_accepted_as_photos(ledger, monkeypatch):
    path, staff, patient, _ = ledger
    calls = reader(monkeypatch)
    for header in ("Content-Type", "X-MCS-Patient", "X-MCS-Scan"):
        obj, sent, answers = handler(path, staff, patient=patient, scan_id="A" * 32, body=b'{"symbols":[]}')
        if header == "Content-Type":
            obj.headers.replace_header(header, "application/json")
        else:
            obj.headers[header] = obj.headers[header]
        route.scan(obj)
        assert (sent and sent[0][0] == 403) or answers == [(400, {"error": "bad_request"})]
        assert not calls and not obj.rfile.tell()


def test_a_successful_photo_response_never_enters_an_http_cache(ledger, monkeypatch):
    path, staff, patient, _ = ledger
    reader(monkeypatch, [encode(example())])
    obj, _, _ = handler(path, staff, patient=patient)
    del obj._send, obj._json
    statuses, headers = [], {}
    obj.command = "POST"
    obj.send_response = statuses.append
    obj.send_header = headers.__setitem__
    obj.end_headers = lambda: None
    obj.wfile = io.BytesIO()
    route.scan(obj)
    assert statuses == [200] and headers["Cache-Control"] == "no-store"
    assert b'"read_id"' in obj.wfile.getvalue() and b"JAHISTC" not in obj.wfile.getvalue()


def test_upload_byte_boundaries_are_checked_before_reading_the_body(ledger, monkeypatch):
    path, staff, patient, _ = ledger
    calls = reader(monkeypatch, [], [])
    limit = 12 * 1024 * 1024
    for size in (limit - 1, limit, limit + 1):
        obj, sent, answers = handler(path, staff, patient=patient, body=JPEG + b"\0" * (size - len(JPEG)))
        route.scan(obj)
        if size <= limit:
            assert answers[0][1]["reason"] == "no_codes"
        else:
            assert sent == [(413,)] and not obj.rfile.tell()
        assert not read_session.STORE._scans
    assert calls == [limit - 1, limit]


def test_child_limits_use_fixed_errors_and_release_the_single_decoder(ledger, monkeypatch, caplog):
    path, staff, patient, _ = ledger
    marker = "SYNTHETIC_FALLBACK"
    responses = iter([b"- ?\n" * 23, b"- ?\n" * 24, b"- ?\n" * 25, b"too_large\n", "timeout", "failure", b""])

    def run(argv, **kwargs):
        assert kwargs["timeout"] == 20 and kwargs["stderr"] == subprocess.DEVNULL
        assert "size.width * size.height > 50000000" in argv[-1] and "lines.length >= 24" in argv[-1]
        assert not local_chat_qr._RUNNING.acquire(blocking=False)
        response = next(responses)
        if response == "timeout":
            raise subprocess.TimeoutExpired(marker, 20, output=marker.encode())
        if response == "failure":
            return subprocess.CompletedProcess(argv, 1, marker.encode())
        return subprocess.CompletedProcess(argv, 0, response)

    monkeypatch.setattr(local_chat_qr, "available", lambda: True)
    monkeypatch.setattr(local_chat_qr.subprocess, "run", run)
    for expected in (23, 24, "scan_too_many", "scan_too_large", "scan_timeout", "scan_image_invalid", 0):
        obj, _, answers = handler(path, staff, patient=patient)
        route.scan(obj)
        if isinstance(expected, int):
            assert answers[0][1]["detected"] == expected
        else:
            assert answers == [(400, {"error": expected})]
        assert marker not in repr(answers) and not read_session.STORE._scans
    assert marker not in caplog.text


def test_signing_out_drops_the_staff_members_reads(ledger, monkeypatch):
    path, staff, patient, _ = ledger
    first, _ = split(example(), 4)
    reader(monkeypatch, [first])
    obj, _, answers = handler(path, staff, patient=patient)
    route.scan(obj)
    assert read_session.STORE._scans
    route.signed_out(staff)
    assert read_session.STORE._scans == {}

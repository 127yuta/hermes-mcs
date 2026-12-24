"""お薬手帳のコードの写真を受ける経路（#1429 の G5）。読み取り器は合成の結果を返すスタブで、写真は使わない。"""
from __future__ import annotations

import io
from email.message import Message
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


@pytest.mark.parametrize(("reason", "code"), [("qr_image", "scan_image_invalid"), ("qr_timeout", "scan_image_invalid"),
                                              ("qr_unavailable", "scan_unavailable"), ("qr_busy", "scan_limit"),
                                              ("qr_too_many", "scan_limit"), ("qr_failed", "scan_image_invalid")])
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


def test_signing_out_drops_the_staff_members_reads(ledger, monkeypatch):
    path, staff, patient, _ = ledger
    first, _ = split(example(), 4)
    reader(monkeypatch, [first])
    obj, _, answers = handler(path, staff, patient=patient)
    route.scan(obj)
    assert read_session.STORE._scans
    route.signed_out(staff)
    assert read_session.STORE._scans == {}

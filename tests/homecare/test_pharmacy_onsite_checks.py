"""訪問前の方法指定と回答を、署名済みの担当薬剤師本人と対象範囲に限る。"""
from contextlib import contextmanager
import sqlite3
import time
from unittest.mock import patch
from uuid import uuid4

import homecare_api
import homecare_carryovers
import homecare_records as records
from homecare_store import Conflict
import homecare_testkit as kit
import homecare_visits
import pharmacy_onsite_sources as sources


def _setup(db, count=1):
    staff, patient = kit.staff_and_patient(db)
    values = dict(staff_id=staff, patient_id=patient, planned_minutes=15, kind="pharmacy.home_visit", start_time="12:00")
    first = homecare_visits.create(db, kit.REGISTRY, {**values, "visit_date": "2026-12-01"}, actor=staff)
    here = homecare_visits.create(db, kit.REGISTRY, {**values, "visit_date": "2026-12-02"}, actor=staff)
    for i in range(count):
        homecare_carryovers.add(db, first["visit_id"], {"body": f"家族と確認 {i}",
                                "expected_visit_version": first["version"]}, actor=staff)
    return dict(patient=patient, visit=here["visit_id"], actor=staff, version=here["version"], scope="all")


def _context(params):
    return dict(registry=kit.REGISTRY, allowed=None,
                actor_context=dict(auth_method="session", staff_id=params["actor"]))


def _read(db, params):
    return homecare_api.read(db, "pharmacy/onsite-checks", params, **_context(params))


def _body(params, row, **values):
    return dict(patient=params["patient"], visit=params["visit"], actor=params["actor"], scope=params["scope"],
                expected_visit_version=params["version"], expected_version=row["version"], key=row["key"],
                revision=row["revision"], values=values, request_key=f"{int(time.time()*1000)}-{uuid4()}")


def _write(db, params, body):
    return homecare_api.write(db, "pharmacy/onsite.save", body, **_context(params))


@contextmanager
def _reject(*errors):
    try:
        yield
    except errors:
        return
    raise AssertionError("この操作は拒否されます")


def test_method_versions_replay_and_staff(db):
    params = _setup(db, 2)
    first, second = _read(db, params)["items"]
    assert first["key"] != second["key"] and first["methods"] == ["undecided"]
    for methods in (["present"], ["self", "undecided"], [], ["unknown"]):
        with _reject(records.InvalidFields):
            _write(db, params, _body(params, first, action="plan", methods=methods, reason=""))
    body = _body(params, first, action="plan", methods=["self", "present"], reason="家族同席で確認")
    saved = _write(db, params, body)
    assert _write(db, params, body)["record"] == saved["record"]
    current, other = _read(db, params)["items"]
    assert current["methods"] == ["self", "present"] and other == second
    assert db.execute("SELECT COUNT(*) FROM pharmacy_onsite_checks").fetchone()[0] == 1
    with _reject(Conflict):
        _write(db, params, _body(params, first, action="plan", methods=["remote"]))
    with _reject(ValueError):
        _read(db, {**params, "patient": kit.patient(db, params["actor"])["patient_id"]})
    with _reject(ValueError):
        _read(db, {**params, "actor": kit.staff(db, params["actor"])["staff_id"]})
    db.execute("UPDATE visits SET version=version+1,visit_date='2026-12-03' WHERE visit_id=?", (params["visit"],))
    with _reject(Conflict):
        _write(db, params, body)
    assert _read(db, {**params, "version": params["version"] + 1})["items"][0]["methods"] == ["undecided"]


def test_separate_places_and_missing_source(db):
    params = _setup(db, 0)
    assert _read(db, params)["items"] == []
    common = dict(patient_id=params["patient"], current=True, created_at=1, supersedes=None, witnessed=False, visit_cancelled=False, visit_date="2026-12-01", starts_on="", ends_on="",
                  timing="prn", place_kind="other", targets=[], observation_id=1, version=1, note="予備袋",
                  observed_at="2026-12-01", actor_name="合成 薬剤師", visit_id=1, stale=False, source="family", result="unclear")
    rows = [dict(common, place=place) for place in ("寝室", "居間", "寝室")]
    with patch.object(sources.pharmacy_home_observations, "history", return_value=rows), patch.object(
            sources.pharmacy_outcomes, "read", side_effect=sqlite3.OperationalError()):
        result = _read(db, params)
        assert "outcome" in result["missing"] and len(result["items"]) == 2
        with _reject(records.InvalidFields):
            _write(db, params, _body(params, result["items"][0], action="plan", methods=["remote"]))


def test_linked_duplicates_do_not_merge_different_uses(db):
    params = _setup(db)
    source = _read(db, params)["items"][0]
    base = dict(stale=False, replaced_by=None, carryover_id=int(source["id"]), inquiry_id=5, version=1,
                prescription_id=2, position=1, kind="use", use_id=None, review_on="2026-12-02",
                drug_name="合成薬", evidence="合成の根拠")
    page = dict(items=[dict(history=[dict(base, outcome_id=i) for i in (1, 2)])], more=False)
    with patch.object(sources.pharmacy_outcomes, "read", return_value=page):
        rows = _read(db, params)["items"]
        assert len(rows) == 2 and {row["scope"]["use_id"] for row in rows} == {1, 2}


def test_only_linked_direct_phone_answer_covers_remote_scope_and_reversal_reopens_it(db):
    from contact_topic_testkit import Calls

    calls = Calls(db)
    args = dict(patient_id=calls.patient, staff_id=calls.actor, kind="pharmacy.home_visit", start_time="10:00")
    first = homecare_visits.create(db, kit.REGISTRY, {**args, "visit_date": "2026-12-19", "status": "done"}, actor=calls.actor)
    target = homecare_visits.create(db, kit.REGISTRY, {**args, "visit_date": "2026-12-20"}, actor=calls.actor)
    params = dict(patient=calls.patient, visit=target["visit_id"], actor=calls.actor, version=target["version"], scope="all")
    for i in range(3):
        homecare_carryovers.add(db, first["visit_id"], {"body": f"合成の確認{i}"}, actor=calls.actor)
        calls.start()
    for row in _read(db, params)["items"]:
        _write(db, params, _body(params, row, action="plan", methods=["remote"]))
    prior = _read(db, params)["items"]
    call = calls.call({"result": "replied", "answer_kind": "direct", "memo": "入替済み"},
                      {"result": "waiting", "answer_kind": "partial", "memo": "一部の確認"},
                      {"result": "waiting", "answer_kind": "hearsay", "memo": "伝聞"})
    for entry, original in zip(call["topics"], calls.read()["carryovers"], strict=True):
        entry.update(carryover_id=original["carryover_id"], source_version=original["source_version"])
    saved = calls.write("contact.topics", **call)
    answered, partial, heard = _read(db, params)["items"]
    assert answered["answered"] and answered["phone"]["memo"] == "入替済み"
    assert not partial["answered"] and not heard["answered"]
    with _reject(Conflict):
        _write(db, params, _body(params, prior[0], action="checked", note="旧画面"))
    _write(db, params, _body(params, answered, action="plan", methods=["remote", "physical"], reason="現物の確認"))
    direct = _read(db, params)["items"][0]
    assert not direct["answered"] and direct["phone"]["confirmed"]
    _write(db, params, _body(params, direct, action="plan", methods=["remote"]))
    calls.write("contact.reverse", id=saved["items"][0]["contact_id"], reason="合成の取消し")
    updated = _read(db, params)["items"][0]
    assert not updated.get("answered") and not updated["phone"]["valid"] and "memo" not in updated["phone"]
    assert not db.execute("SELECT 1 FROM visit_carryover_marks").fetchone()


def test_missed_then_confirmed_reuses_handover_with_atomic_receipt(db):
    params = _setup(db, 1)
    row = _read(db, params)["items"][0]
    with _reject(records.InvalidFields):
        _write(db, params, _body(params, row, action="checked", note="方法未定"))
    missed = _body(params, row, action="missed", note="家族が不在。予備袋を次回確認")
    recorded = _write(db, params, missed)
    assert _write(db, params, missed)["record"] == recorded["record"]
    remaining = _read(db, params)["items"][0]
    assert remaining["carried_note"] == missed["values"]["note"]
    assert db.execute("SELECT count(*) FROM visit_carryovers").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM visit_carryover_marks").fetchone()[0] == 1
    _write(db, params, _body(params, remaining, action="plan", methods=["present"], reason="家族と確認"))
    latest = _read(db, params)["items"][0]
    checked = _body(params, latest, action="checked", note="合成の家族と確認")
    db.execute("""CREATE TEMP TRIGGER onsite_fails BEFORE INSERT ON pharmacy_onsite_checks
                  BEGIN SELECT RAISE(ABORT,'synthetic'); END""")
    with _reject(sqlite3.IntegrityError):
        _write(db, params, checked)
    assert db.execute("SELECT count(*) FROM visit_carryover_marks").fetchone()[0] == 1
    db.execute("DROP TRIGGER onsite_fails")
    assert _write(db, params, checked)["record"] == _write(db, params, checked)["record"]
    assert not _read(db, params)["items"]
    assert db.execute("SELECT count(*) FROM visit_carryover_marks").fetchone()[0] == 2


def test_same_day_appointment_cannot_close_unknown_order(db):
    params = _setup(db, 1)
    db.execute("UPDATE visits SET visit_date='2026-12-02' WHERE visit_id!=?", (params["visit"],))
    row = _read(db, params)["items"][0]
    assert row["order"] == "unknown"
    _write(db, params, _body(params, row, action="plan", methods=["self"]))
    with _reject(records.InvalidFields):
        _write(db, params, _body(params, _read(db, params)["items"][0], action="checked", note="時刻未確認"))
    assert not db.execute("SELECT 1 FROM visit_carryover_marks").fetchone()


def test_multiscope_confirmation_never_closes_the_other_use(db):
    params = _setup(db)
    original = _read(db, params)["items"][0]
    base = dict(stale=False, replaced_by=None, carryover_id=int(original["id"]), inquiry_id=7, version=1,
                prescription_id=2, position=1, kind="use", use_id=None, review_on="2026-12-02",
                drug_name="合成薬", evidence="合成の根拠")
    page = dict(items=[dict(history=[dict(base, outcome_id=i) for i in (31, 32)])], more=False)
    with patch.object(sources.pharmacy_outcomes, "read", return_value=page):
        for item in _read(db, params)["items"]:
            _write(db, params, _body(params, item, action="plan", methods=["self"]))
        first = _read(db, params)["items"][0]
        _write(db, params, _body(params, first, action="checked", note="使用回31のみ確認"))
        done, remaining = _read(db, params)["items"]
        assert done["action"] == "checked" and remaining["action"] == "plan"
        assert not db.execute("SELECT 1 FROM visit_carryover_marks").fetchone()
        _write(db, params, _body(params, remaining, action="checked", note="使用回32を確認"))
        assert db.execute("SELECT count(*) FROM visit_carryover_marks").fetchone()[0] == 1


def test_new_state_residual_is_created_only_once_and_old_day_stays_separate(db):
    params = _setup(db, 0)
    state = dict(status="ok", reviews=[dict(key="a"*64, version=1, reason="支援者の交代", item="medication",
                 label="薬の設置", day="2026-12-02", status="due")], conflicts=[], changes=[])
    with patch.object(sources.pharmacy_state_review, "summary", return_value=state):
        first = _read(db, params)["items"][0]
        body = _body(params, first, action="other", note="家族へ電話して残数を確認")
        saved = _write(db, params, body)["record"]
        assert _write(db, params, body)["record"] == saved
        latest = _read(db, params)["items"][0]
        assert latest["carryover_id"] == saved["carryover_id"]
        assert db.execute("SELECT count(*) FROM visit_carryovers").fetchone()[0] == 1
        with _reject(Conflict):
            _write(db, params, _body(params, first, action="other", note="古いまま"))
        with _reject(ValueError):
            _write(db, params, {**body, "actor": params["actor"] + 1})


def test_reply_hints_share_one_patient_snapshot_and_never_adopt_candidates(db):
    from types import SimpleNamespace

    import pharmacy_matching
    import pharmacy_onsite_answers

    params = _setup(db, 0)
    row = dict(inquiry_id=11, version=2, status="sent", answered_at=None, sent_by=params["actor"],
               project_id=11, origin="selected")
    origins = {11: row, 12: {**row, "inquiry_id": 12, "sent_by": 99}}
    visits = dict(patient_id=params["patient"], staff_id=params["actor"])
    requests = {i: {"reply": dict(inquiry_id=inquiry, inquiry_version=2, channel="ict", status="sent",
                                  answered_at=None)} for i, inquiry in enumerate([11, 11, 12])}
    calls = []

    def publication(patient, reader, **kwargs):
        calls.append(patient)
        return reader(None, (11,), cfg={}, **kwargs)

    data = {"state": "partial", "items": [{"kind": "receipt"}, {"kind": "answer", "text": "合成の候補"}]}
    ctx = SimpleNamespace(care_events=SimpleNamespace(patient_read=publication))
    with patch.object(pharmacy_matching, "_origins", return_value=origins), patch.object(
            pharmacy_matching.inquiry_reply_view, "inquiry_posts", return_value=data) as inspect:
        pharmacy_onsite_answers.candidates(db, visits, requests, ctx)
    assert calls == [params["patient"]] and inspect.call_count == 1
    for request in requests.values():
        assert "answered" not in request and "合成の候補" not in str(request)
    assert requests[0]["reply"]["candidates"]["count"] == 1
    assert requests[0]["reply"]["candidates"] == requests[1]["reply"]["candidates"]
    assert requests[2]["reply"]["candidates"] == {"state": "missing"}

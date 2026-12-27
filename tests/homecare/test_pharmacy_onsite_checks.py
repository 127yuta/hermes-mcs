"""訪問前の方法指定と回答を、署名済みの担当薬剤師本人と対象範囲に限る。"""
from contextlib import closing, contextmanager
import sqlite3
import time
from unittest.mock import patch
from uuid import uuid4

import homecare_api
import homecare_carryovers
import homecare_records as records
import homecare_store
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
                  recorded_visit_date="2026-12-01", current_visit_version=1,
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


def _generic_check(db, params, key, registry):
    body = dict(visit=params["visit"], actor=params["actor"], action="checked", carryover=key)
    return homecare_api.write(db, "visit_carryover.mark", body, registry=registry, allowed=None)


def _two_uses(db):
    import pharmacy_prescriptions
    from rx_testkit import line

    params = _setup(db)
    key = int(_read(db, params)["items"][0]["id"])
    patient = params["patient"]

    def write(op, **fields):
        return homecare_api.write(db, "pharmacy/" + op, dict(actor=params["actor"], **fields),
                                  **_context(params))["record"]

    from rx_testkit import historical

    rid = historical(db, {"patient_id": patient, "issued_on": "2026-12-01",
                          "lines": [{"drug_name": "合成薬A", "days": 7, "line_kind": "regular"}]},
                     actor=params["actor"])["prescription_id"]
    inquiry = write("inquiry.save", values=dict(patient_id=patient, prescription_id=rid, kind="proposal", category="residual",
                    target_drug="合成薬A", content="合成の提案", rationale="合成の根拠", channel="phone", to_whom="合成医"))
    ident = inquiry["inquiry_id"]
    write("inquiry.send", id=ident, expected_version=1, sent_at="2026-12-01T10:00")
    write("inquiry.answer", id=ident, expected_version=2, answered_at="2026-12-01T11:00",
          answer="合成の回答", answer_source="合成医")
    for version, at in enumerate(("12:00", "18:00")):
        write("outcome.record", id=ident, patient=patient, inquiry_version=3, target_version=1, reflection_version=None,
              expected_version=version, carryover_id=key, values=dict(kind="use", result="used", source_kind="direct",
              observed_at="2026-12-01T" + at, precision="minute", informant="本人", evidence="合成の使用記録",
              position=1, prescription_id=rid))
    return params, key


def test_split_checks_survive_another_visit_but_not_a_cancelled_one(db):
    params, key = _two_uses(db)
    inactive = kit.homecare_modules.Registry([], bundled=kit.REGISTRY.bundled)
    first, second = _read(db, params)["items"]
    for item in (first, second):
        _write(db, params, _body(params, item, action="plan", methods=["self"]))
    first, second = _read(db, params)["items"]
    _write(db, params, _body(params, first, action="checked", note="昼だけ確認"))
    for registry in (kit.REGISTRY, inactive):
        result = homecare_api.read(db, "visit-carryovers", {"patient": params["patient"], "target": params["visit"]},
                                   registry=registry)
        assert result["items"][0]["separate_checks"]
        assert "合成の使用記録" not in str(result)
        with _reject(Conflict):
            _generic_check(db, params, key, registry)
    missed = _body(params, second, action="missed", note="夕は家族が不在")
    _write(db, params, missed)
    assert _write(db, params, missed)["record"]["carryover_id"] == key
    marks = homecare_carryovers.for_patient(db, params["patient"])[0]["marks"]
    assert [(mark["action"], mark["note"]) for mark in marks] == [("carried", "夕は家族が不在")]
    later = homecare_visits.create(db, kit.REGISTRY, dict(patient_id=params["patient"], staff_id=params["actor"],
                                    visit_date="2026-12-03", kind="pharmacy.home_visit"), actor=params["actor"])
    future = {**params, "visit": later["visit_id"], "version": later["version"]}
    a, b = _read(db, future)["items"]
    assert (a["action"], b["action"]) == ("checked", "missed")
    assert a["note"] == "昼だけ確認" and b["note"] == "夕は家族が不在"
    assert a["previous_day"] == b["previous_day"] == "2026-12-02"
    with _reject(Conflict):
        _generic_check(db, future, key, kit.REGISTRY)
    # Cancel the prior visit while this form is open. Its scoped answers cannot complete the later appointment.
    homecare_visits.update(db, kit.REGISTRY, params["visit"], {"status": "cancelled"},
                           actor=params["actor"], expected_version=params["version"])
    with _reject(Conflict):
        _write(db, future, _body(future, b, action="checked", note="夕を確認"))
    updated = _read(db, future)["items"]
    assert all(not row.get("action") and not row.get("carried_note") for row in updated)


def test_generic_check_stays_available_without_linked_scopes_and_fails_closed_on_read_error(db):
    params = _setup(db)
    key = int(_read(db, params)["items"][0]["id"])
    with patch.object(sources.pharmacy_outcomes, "read", side_effect=sqlite3.OperationalError()):
        with _reject(Conflict):
            _generic_check(db, params, key, kit.REGISTRY)
    assert _generic_check(db, params, key, kit.REGISTRY)["mark"]["action"] == "checked"


def test_completed_visit_preserves_one_checked_use_without_a_carried_mark(db):
    params, key = _two_uses(db)
    first, _ = _read(db, params)["items"]
    _write(db, params, _body(params, first, action="plan", methods=["self"]))
    first, _ = _read(db, params)["items"]
    _write(db, params, _body(params, first, action="checked", note="昼だけ本人に確認"))
    assert not homecare_carryovers.for_patient(db, params["patient"])[0]["marks"]
    done = homecare_visits.update(db, kit.REGISTRY, params["visit"], {"status": "done"},
                                  actor=params["actor"], expected_version=params["version"])
    with _reject(Conflict):
        _read(db, params)
    same = {**params, "version": done["version"]}
    checked, pending = _read(db, same)["items"]
    assert checked["action"] == "checked" and checked["note"] == "昼だけ本人に確認"
    assert not checked.get("previous_day") and not checked["recheck"] and not pending.get("action")
    later = homecare_visits.create(db, kit.REGISTRY, dict(patient_id=params["patient"], staff_id=params["actor"],
                                    visit_date="2026-12-03", kind="pharmacy.home_visit"), actor=params["actor"])
    future = {**params, "visit": later["visit_id"], "version": later["version"]}
    a, b = _read(db, future)["items"]
    assert a.get("action") == "checked" and a["note"] == "昼だけ本人に確認" and not b.get("action")
    assert a["previous_day"] == "2026-12-02"
    with _reject(Conflict):
        _generic_check(db, future, key, kit.REGISTRY)
    homecare_visits.update(db, kit.REGISTRY, params["visit"], {"actual_start_time": "12:05", "actual_end_time": "12:20"},
                           actor=params["actor"], expected_version=done["version"])
    assert all(not row.get("action") for row in _read(db, future)["items"])


def test_completed_visit_keeps_each_reason_until_the_remaining_use_is_confirmed(db):
    params, key = _two_uses(db)
    for row in _read(db, params)["items"]:
        _write(db, params, _body(params, row, action="plan", methods=["self"]))
    a, b = _read(db, params)["items"]
    _write(db, params, _body(params, a, action="checked", note="昼だけ確認"))
    _write(db, params, _body(params, b, action="missed", note="夕は家族が不在"))
    homecare_visits.update(db, kit.REGISTRY, params["visit"], {"status": "done"},
                           actor=params["actor"], expected_version=params["version"])
    later = homecare_visits.create(db, kit.REGISTRY, dict(patient_id=params["patient"], staff_id=params["actor"],
                                    visit_date="2026-12-03", kind="pharmacy.home_visit"), actor=params["actor"])
    future = {**params, "visit": later["visit_id"], "version": later["version"]}
    a, b = _read(db, future)["items"]
    assert a["action"] == "checked" and b["action"] == "missed" and b["note"] == "夕は家族が不在"
    _write(db, future, _body(future, b, action="checked", note="夕も確認"))
    marks = homecare_carryovers.for_patient(db, params["patient"])[0]["marks"]
    assert [(m["carryover_id"], m["action"]) for m in marks] == [(key, "carried"), (key, "checked")]
    assert not _read(db, future)["items"]


def test_uninstalled_module_does_not_block_a_core_check(db):
    from pathlib import Path
    from tempfile import TemporaryDirectory

    inactive = kit.homecare_modules.Registry([], bundled=kit.REGISTRY.bundled)
    with TemporaryDirectory() as folder, closing(homecare_store.connect(Path(folder) / "core.db", inactive.modules)) as core:
        actor, patient = kit.staff_and_patient(core, qualifications=("core.clerk",))
        visits = [homecare_visits.create(core, inactive, dict(patient_id=patient, staff_id=actor, visit_date=day,
                  kind="core.other"), actor=actor)["visit_id"] for day in ("2026-12-01", "2026-12-02")]
        key = homecare_carryovers.add(core, visits[0], {"body": "合成の確認"}, actor=actor)["carryover_id"]
        result = homecare_api.read(core, "visit-carryovers", {"patient": patient, "target": visits[1]}, registry=inactive)
        assert not result["items"][0].get("separate_checks")
        assert _generic_check(core, dict(visit=visits[1], actor=actor), key, inactive)["mark"]["action"] == "checked"


def _check_use(db, params, index):
    row = _read(db, params)["items"][index]
    _write(db, params, _body(params, row, action="plan", methods=["self"]))
    current = _read(db, params)["items"][index]
    return _write(db, params, _body(params, current, action="checked", note=("昼", "夕")[index] + "を確認"))["record"]


def _change(db, params, **values):
    visit = homecare_visits.update(db, kit.REGISTRY, params["visit"], values, actor=params["actor"],
                                   expected_version=params["version"])
    return {**params, "version": visit["version"]}


def test_partial_check_correction_reopens_only_its_scope_after_closure(db):
    first, key = _two_uses(db)
    noon = _check_use(db, first, 0)
    first = _change(db, first, status="done", actual_start_time="12:00", actual_end_time="12:15")
    later = homecare_visits.create(db, kit.REGISTRY, dict(patient_id=first["patient"], staff_id=first["actor"],
                                    visit_date="2026-12-03", kind="pharmacy.home_visit"), actor=first["actor"])
    second = {**first, "visit": later["visit_id"], "version": later["version"]}
    evening = _check_use(db, second, 1)
    second = _change(db, second, status="done", actual_start_time="18:00", actual_end_time="18:20")

    def overview():
        item, = homecare_carryovers.for_patient(db, first["patient"])
        page = [{"visit_id": item["from_visit_id"]}]
        homecare_carryovers.attach(db, first["patient"], page)
        summary, = page[0]["carryovers"]
        assert summary["state"] == item["state"] and summary["recheck"] == item["recheck"]
        return item

    def links():
        return {row[0] for row in db.execute("SELECT check_id FROM pharmacy_onsite_mark_checks WHERE mark_id=?",
                                              (overview()["marks"][-1]["mark_id"],))}

    assert overview()["state"] == "checked" and not _read(db, second)["items"]
    assert links() == {noon["check_id"], evening["check_id"]}
    first = _change(db, first, actual_start_time="12:05")
    assert overview()["state"] == "open" and overview()["recheck"]
    a, b = _read(db, second)["items"]
    assert not a.get("action") and a["recheck"]
    assert b["action"] == "checked" and b["note"] == "夕を確認" and not b["recheck"]
    with _reject(Conflict):
        _generic_check(db, second, key, kit.REGISTRY)
    first = _change(db, first, actual_start_time="12:00")
    assert not _read(db, second)["items"][0].get("action")
    assert db.execute("SELECT count(*) FROM visit_carryover_rechecks").fetchone()[0] == 1
    fresh = _check_use(db, second, 0)
    assert links() == {fresh["check_id"], evening["check_id"]}
    _change(db, first, status="cancelled")
    assert overview()["state"] == "checked" and not overview()["recheck"]
    second = _change(db, second, actual_end_time="18:25")
    assert all(not row.get("action") for row in _read(db, second)["items"])
    assert [mark["recheck"] for mark in overview()["marks"]] == ["corrected", "corrected"]
    with _reject(sqlite3.IntegrityError):
        db.execute("DELETE FROM pharmacy_onsite_mark_checks")


def test_old_multi_scope_closure_is_rechecked_once_without_guessing_links(tmp_path):
    import pharmacy_onsite_answers as answers

    core, pharmacy = kit.REGISTRY.modules
    old = kit.through(pharmacy, "onsite_mark_checks", tmp_path / "old", before=True)
    path = tmp_path / "old.db"
    with closing(homecare_store.connect(path, (core, old))) as db:
        params, key = _two_uses(db)
        _check_use(db, params, 0)
        decide = answers.decide

        def legacy(*args):
            # The old ledger saved the mark and both checks, but no reference between them.
            return decide(*args)[0], None

        with patch.object(answers, "decide", legacy):
            _check_use(db, params, 1)
        item, = homecare_carryovers.for_patient(db, params["patient"])
        assert item["state"] == "checked"
        source = item["from_visit_id"]
        plain = homecare_carryovers.add(db, source, {"body": "別の用件"}, actor=params["actor"])["carryover_id"]
        _generic_check(db, params, plain, kit.REGISTRY)
    for _ in range(2):
        with closing(homecare_store.connect(path, kit.REGISTRY.modules)) as db:
            items = {r["carryover_id"]: r for r in homecare_carryovers.for_patient(db, params["patient"])}
            assert items[plain]["state"] == "checked" and items[key]["state"] == "open"
            assert items[key]["marks"][0]["action"] == "checked" and items[key]["recheck"]
            assert not db.execute("SELECT 1 FROM pharmacy_onsite_mark_checks").fetchone()
            assert db.execute("SELECT count(*) FROM visit_carryover_rechecks").fetchone()[0] == 1
            assert all(not row.get("action") for row in _read(db, params)["items"])


def test_completion_with_a_changed_day_does_not_keep_the_old_scope(db):
    params, _ = _two_uses(db)
    _check_use(db, params, 0)
    changed = _change(db, params, status="done", visit_date="2026-12-03")
    noon, evening = _read(db, changed)["items"]
    assert noon["recheck"] and not noon.get("action") and not evening.get("action")

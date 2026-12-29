"""合成の処方提案と疑義照会。伝達事務と確定を分け、処方の原文を保存する。"""
import json

import pytest

import homecare_api
import homecare_links
import homecare_testkit as kit
import homecare_visits
import pharmacy_api
import pharmacy_inquiries
import pharmacy_prescriptions as rx
from rx_testkit import line

SENT = "2026-12-10T09:00"
ANSWER = {"answered_at": "2026-12-10T10:00", "answer": "合成の回答", "answer_source": "合成医に電話で確認"}


@pytest.fixture
def world(tmp_path):
    db = kit.connect(tmp_path / "ledger.db")
    pharmacist = kit.first_staff(db)["staff_id"]
    clerk = kit.staff(db, pharmacist)["staff_id"]
    a, b = [kit.patient(db, pharmacist, name=name)["patient_id"] for name in ("合成 甲", "合成 乙")]
    homecare_links.link(db, a, 11, actor=pharmacist)
    homecare_links.link(db, b, 12, actor=pharmacist)
    yield db, pharmacist, clerk, a, b
    db.close()


def draft(patient, **values):
    return {"patient_id": patient, "kind": "proposal", "category": "residual", "target_drug": "合成薬A",
            "content": "合成の提案", "rationale": "合成の検討", "to_whom": "合成医", "channel": "phone", **values}


def write(db, actor, op, row=None, *, allowed=None, session=True, **body):
    if row:
        body.update(id=row["inquiry_id"], expected_version=row["version"])
    context = {"staff_id": actor if session else None, "auth_method": "session" if session else "none",
               "resident": session}
    return homecare_api.write(db, "pharmacy/inquiry." + op, {"actor": actor, **body},
                              registry=kit.REGISTRY, allowed=allowed, actor_context=context)["record"]


def prescription(db, actor, patient):
    return rx.create(db, {"patient_id": patient, "issued_on": "2026-12-10",
                          "lines": [line("合成薬A", days=7)]}, actor=actor)["prescription_id"]


def test_clerk_can_record_but_cannot_confirm_and_a_call_does_not_change_rx(world):
    db, pharmacist, clerk, a, b = world
    rid = prescription(db, pharmacist, a)
    other = prescription(db, pharmacist, b)
    original = rx.prescription(db, rid)
    row = write(db, clerk, "save", values=draft(a, prescription_id=rid), session=False)
    for actor, session, error in [(clerk, True, "pharmacist_required"), (pharmacist, False, "auth_required")]:
        with pytest.raises(ValueError, match=error):
            write(db, actor, "send", row, sent_at=SENT, session=session)
    sent = write(db, pharmacist, "send", row, sent_at=SENT)
    assert sent["sent_by"] == pharmacist
    with pytest.raises(ValueError, match="invalid_fields"):
        write(db, pharmacist, "resolve", sent, status="rejected")
    answered = write(db, clerk, "answer", sent, session=False, **ANSWER)
    assert answered["status"] == "sent" and answered["reflected_prescription_id"] is None
    with pytest.raises(ValueError, match="invalid_fields"):
        write(db, clerk, "answer", sent, **ANSWER, status="reflected", reflected_prescription_id=rid)
    with pytest.raises(ValueError, match="pharmacist_required"):
        write(db, clerk, "withdraw", answered, reason="合成理由")
    for status in ("reflected", "partial", "rejected"):
        with pytest.raises(ValueError, match="pharmacist_required"):
            write(db, clerk, "resolve", answered, status=status)
    for status in ("reflected", "partial"):
        for target in (None, other):
            with pytest.raises(ValueError, match="invalid_fields"):
                write(db, pharmacist, "resolve", answered, status=status, reflected_prescription_id=target,
                      reflected_scope="合成薬A")
        with pytest.raises(ValueError, match="project_not_allowed"):
            write(db, pharmacist, "resolve", answered, status=status, reflected_prescription_id=other, allowed={11})
    with pytest.raises(ValueError, match="invalid_fields"):
        write(db, pharmacist, "resolve", answered, status="partial", reflected_prescription_id=rid)
    assert rx.prescription(db, rid) == original
    rx.void(db, rid, "duplicate", "", expected_version=1, actor=pharmacist)
    with pytest.raises(ValueError, match="prescription_voided"):
        write(db, pharmacist, "resolve", answered, status="reflected", reflected_prescription_id=rid)


def test_answer_time_evidence_and_reviewed_prescription_version(world):
    db, actor, clerk, patient, _ = world
    rid = prescription(db, actor, patient)
    draft_row = write(db, clerk, "save", values=draft(patient))
    sent = write(db, actor, "send", draft_row, sent_at=SENT)
    for invalid in ({"answered_at": "2026-12-10T08:59"}, {"answer": " "}, {"answer_source": ""}):
        with pytest.raises(ValueError, match="invalid_fields"):
            write(db, clerk, "answer", sent, **(ANSWER | invalid))
    answered = write(db, clerk, "answer", sent, **ANSWER)
    assert answered["status"] == "sent" and answered["answered_at"] == ANSWER["answered_at"]
    with pytest.raises(ValueError, match="version_conflict"):
        write(db, clerk, "answer", sent, **ANSWER)
    rx.update(db, rid, {"prescriber": "合成 代行医"}, expected_version=1, actor=actor)
    result = {"status": "partial", "reflected_prescription_id": rid, "reflected_scope": "合成薬Aのみ"}
    for stale in (1, True, None):
        with pytest.raises(ValueError, match="version_conflict"):
            write(db, actor, "resolve", answered, prescription_version=stale, **result)
    final = write(db, actor, "resolve", answered, prescription_version=2, **result)
    assert (final["reflected_version"], final["reflected_scope"]) == (2, "合成薬Aのみ")
    with pytest.raises(ValueError, match="version_conflict"):
        write(db, actor, "resolve", answered, prescription_version=2, **result)
    found, = pharmacy_api.read(db, "inquiries.of-prescription", {"patient": patient, "prescription": rid})["items"]
    assert (found["inquiry_id"], found["version"]) == (final["inquiry_id"], final["version"])


def test_answered_and_cancelled_are_not_counted_as_waiting_across_pages(world):
    db, actor, clerk, patient, _ = world
    rid = prescription(db, actor, patient)

    def start():
        row = write(db, clerk, "save", values=draft(patient, prescription_id=rid))
        return write(db, actor, "send", row, sent_at=SENT)

    first = start()
    answered = write(db, clerk, "answer", start(), **ANSWER)
    write(db, actor, "withdraw", start(), reason="合成の取消")
    for _ in range(48):
        write(db, clerk, "save", values=draft(patient, prescription_id=rid))
    result = pharmacy_api.read(db, "inquiries", {"patient": patient})
    assert result["more"] and result["unanswered_count"] == 1
    assert all(item["inquiry_id"] != first["inquiry_id"] for item in result["items"])
    assert answered["status"] == "sent" and answered["answered_at"]
    write(db, clerk, "answer", first, **ANSWER)
    assert pharmacy_api.read(db, "inquiries.of-prescription", {"patient": patient, "prescription": rid})["unanswered_count"] == 0


def test_only_the_exact_audited_decision_has_a_time(world):
    db, actor, clerk, patient, _ = world
    rid = prescription(db, actor, patient)
    row = write(db, clerk, "save", values=draft(patient, prescription_id=rid))
    sent = write(db, actor, "send", row, sent_at=SENT)
    answered = write(db, clerk, "answer", sent, **ANSWER)

    def read():
        return pharmacy_api.read(db, "inquiries", {"patient": patient})["items"][0]

    assert read()["resolved_at"] is None
    final = write(db, actor, "resolve", answered, status="reflected", reflected_prescription_id=rid)
    at, = db.execute("SELECT at FROM audit_events WHERE kind='pharmacy.inquiry.resolve' AND entity_id=?",
                     (final["inquiry_id"],)).fetchone()
    assert read()["resolved_at"] == at
    rx.update(db, rid, {"prescriber": "合成の訂正"}, expected_version=1, actor=actor)
    item = read()
    assert (item["resolved_at"], item["target_version"], item["target_current_version"], item["current_version"]) == (at, 1, 2, 2)
    assert "sent_prescription" not in item
    detail, = pharmacy_api.read(db, "inquiries", {"patient": patient, "id": final["inquiry_id"]})["items"]
    assert (detail["resolved_at"], detail["target_version"], detail["target_current_version"]) == (at, 1, 2)
    # Both the dated timeline and a linked inquiry outside its window keep the existing mark shape.
    for day, ids in ((SENT[:10], ()), ("2026-12-11", (final["inquiry_id"],))):
        marks, through = pharmacy_inquiries.communicated(db, patient, day, day, ids)
        mark, = marks
        assert through is None and mark["inquiry_id"] == final["inquiry_id"]
        assert mark["current_version"] == 2 and mark["reflected_version"] == 1
        assert mark["sent_prescription_version"] == 1 and mark["target_current_version"] == 2
        assert {"resolved_at", "target_version", "unanswered_count"}.isdisjoint(mark)
    # Older data without the version, or with no audit event for this version, must not borrow updated_at.
    db.execute("UPDATE pharmacy_inquiries SET reflected_version=NULL WHERE inquiry_id=?", (final["inquiry_id"],))
    assert read()["resolved_at"] is None
    db.execute("UPDATE pharmacy_inquiries SET reflected_version=1,version=version+1 WHERE inquiry_id=?", (final["inquiry_id"],))
    assert read()["resolved_at"] is None


def test_outcomes_and_links_on_both_prescriptions(world):
    db, actor, clerk, pid, _ = world
    source, target = (prescription(db, actor, pid) for _ in range(2))
    for status in ("reflected", "partial", "rejected"):
        row = write(db, clerk, "save", values=draft(pid, kind="inquiry", prescription_id=source))
        sent = write(db, actor, "send", row, sent_at=SENT)
        answered = write(db, clerk, "answer", sent, **ANSWER)
        fields = {} if status == "rejected" else {"reflected_prescription_id": target, "reflected_scope": "合成薬A"}
        final = write(db, actor, "resolve", answered, status=status, **fields)
        assert final["status"] == status
        for op in ("save", "answer", "send", "withdraw", "resolve"):
            with pytest.raises(ValueError, match="bad_transition"):
                write(db, actor, op, final, **({"status": "rejected"} if op == "resolve" else {}))
    for rid, count in ((source, 3), (target, 2)):
        rows = pharmacy_api.read(db, "inquiries.of-prescription", {"patient": pid, "prescription": rid})["items"]
        assert len(rows) == count and rx.prescription(db, rid)["version"] == 1


@pytest.mark.parametrize("sent_first", [False, True])
def test_withdrawal_and_correction_keep_history(world, sent_first):
    db, actor, clerk, pid, _ = world
    row = write(db, clerk, "save", values=draft(pid))
    with pytest.raises(ValueError, match="bad_transition"):
        write(db, actor, "resolve", row, status="reflected")
    changed = write(db, clerk, "save", row, values=draft(pid, content="合成の訂正"))
    with pytest.raises(ValueError, match="version_conflict"):
        write(db, actor, "send", row, sent_at=SENT)
    if sent_first:
        sent = write(db, actor, "send", changed, sent_at=SENT)
        with pytest.raises(ValueError, match="bad_transition"):
            write(db, clerk, "save", sent, values=draft(pid))
        answered = write(db, clerk, "answer", sent, **ANSWER)
        with pytest.raises(ValueError, match="invalid_fields"):
            write(db, clerk, "answer", answered, **ANSWER)
        changed = write(db, clerk, "answer", answered, **{**ANSWER, "answer": "合成の訂正回答"}, reason="合成の訂正理由")
    with pytest.raises(ValueError, match="invalid_fields"):
        write(db, actor, "withdraw", changed)
    final = write(db, actor, "withdraw", changed, reason="合成の取消理由")
    assert final["status"] == "withdrawn"
    with pytest.raises(ValueError, match="bad_transition"):
        write(db, actor, "send", final, sent_at=SENT)
    history = [(json.loads(r[0]), json.loads(r[1])) for r in db.execute(
        "SELECT before_json,after_json FROM audit_events WHERE kind LIKE 'pharmacy.inquiry.%' "
        "AND before_json IS NOT NULL ORDER BY event_id")]
    assert history[0][0]["content"] == "合成の提案" and history[0][1]["content"] == "合成の訂正"
    assert history[-1][1]["reason"] == "合成の取消理由"
    if sent_first:
        assert history[-2][0]["answer"] == ANSWER["answer"] and history[-2][1]["answer"] == "合成の訂正回答"


def test_scope_and_nested_links(world):
    db, actor, clerk, a, b = world
    visit = homecare_visits.create(db, kit.REGISTRY, {"kind": "pharmacy.home_visit", "patient_id": b,
                                   "visit_date": "2026-12-10"}, actor=actor)["visit_id"]
    foreign = prescription(db, actor, b)
    for fields in ({"visit_id": visit}, {"prescription_id": foreign}):
        for allowed, error in [(None, "invalid_fields"), ({11}, "project_not_allowed")]:
            with pytest.raises(ValueError, match=error):
                write(db, clerk, "save", values=draft(a, **fields), allowed=allowed)
    row = write(db, clerk, "save", values=draft(b, visit_id=visit))
    for op in ("save", "send", "answer", "resolve", "withdraw"):
        with pytest.raises(ValueError, match="project_not_allowed"):
            write(db, actor, op, row, allowed={11})
    with pytest.raises(ValueError, match="invalid_fields"):
        write(db, clerk, "save", row, values=draft(a))
    for route in ("inquiries", "inquiries.timeline", "inquiries.of-prescription"):
        with pytest.raises(ValueError, match="project_not_allowed"):
            pharmacy_api.read(db, route, {"patient": b}, allowed={11})
    with pytest.raises(ValueError, match="project_not_allowed"):
        pharmacy_api.read(db, "inquiries.of-prescription", {"patient": a, "prescription": foreign}, allowed={11})


def test_timeline_dates_are_inclusive_scoped_and_bounded(world, monkeypatch):
    db, actor, _, a, b = world
    params = {"patient": a, "from": "2026-12-10", "to": "2026-12-11"}
    for patient, at in [(a, "2026-12-09T23:59"), (a, "2026-12-10T00:00"), (b, SENT),
                        (a, "2026-12-11T23:59"), (a, "2026-12-12T00:00")]:
        row = write(db, actor, "save", values=draft(patient))
        write(db, actor, "send", row, sent_at=at)
    assert pharmacy_api.read(db, "inquiries.timeline", params)["items"] == [
        {"date": day, "kind": "proposal", "status": "sent"} for day in ("2026-12-11", "2026-12-10")]
    monkeypatch.setattr(pharmacy_inquiries, "TIMELINE_LIMIT", 1)
    result = pharmacy_api.read(db, "inquiries.timeline", params, allowed={11})
    assert result["more"] and len(result["items"]) == 1
    with pytest.raises(ValueError, match="bad_request"):
        pharmacy_api.read(db, "inquiries.timeline", {**params, "patient": None})


def test_reflection_keeps_version_after_changes_and_void(world):
    db, actor, _, pid, _ = world
    rid = prescription(db, actor, pid)
    row = write(db, actor, "save", values=draft(pid, prescription_id=rid))
    sent = write(db, actor, "send", row, sent_at=SENT)
    answered = write(db, actor, "answer", sent, **ANSWER)
    write(db, actor, "resolve", answered, status="reflected", reflected_prescription_id=rid)
    assert pharmacy_api.read(db, "prescriptions", {"patient": pid})["items"][0]["inquiry_count"] == 1
    rx.update(db, rid, {"received_at": SENT}, expected_version=1, actor=actor)
    item = pharmacy_api.read(db, "inquiries", {"patient": pid})["items"][0]
    assert (item["reflected_version"], item["current_version"]) == (1, 2)
    assert not item["content_changed"]
    rx.update(db, rid, {"prescriber": "合成 医師乙"}, expected_version=2, actor=actor)
    assert pharmacy_api.read(db, "inquiries", {"patient": pid})["items"][0]["content_changed"]
    rx.void(db, rid, "duplicate", "", expected_version=3, actor=actor)
    item = pharmacy_api.read(db, "inquiries", {"patient": pid})["items"][0]
    assert item["reflected_voided_at"] and item["target_voided_at"]


def test_removed_residual_can_be_kept_only_on_existing_draft(world):
    db, actor, _, pid, _ = world
    item = pharmacy_api.write(db, "residual.save", {"values": {"patient_id": pid, "drug_name": "合成薬A"}},
                              actor=actor)["record"]
    values = draft(pid, residual_item_key=item["item_key"])
    row = write(db, actor, "save", values=values)
    pharmacy_api.write(db, "residual.remove", {"item_key": item["item_key"], "expected_version": 1,
                                               "reason": "合成の取消"}, actor=actor)
    edited = write(db, actor, "save", row, values={**values, "content": "合成の訂正"})
    assert edited["content"] == "合成の訂正" and edited["residual_item_key"] == item["item_key"]
    with pytest.raises(ValueError, match="invalid_fields"):
        write(db, actor, "save", values=values)


def test_source_merge_does_not_combine_contact_targets_and_answer_wins_over_an_older_call(tmp_path, monkeypatch):
    from contextlib import closing

    from contact_topic_testkit import Calls
    from homecare_store import Conflict
    import pharmacy_sources
    from datetime import datetime

    now = datetime(2026, 12, 22, 10, tzinfo=homecare_visits.SITE_TIME)
    monkeypatch.setattr(homecare_visits, "site_now", lambda: now)
    with closing(kit.connect(tmp_path / "topics.db")) as db:
        c = Calls(db)
        target = c.start()
        sent = c.inquiry()
        c.start(recipient=c.another)
        first, second = [rx.create(db, {
            "patient_id": c.patient, "issued_on": "2026-12-10", "institution": name,
            "lines": [line("合成錠A", days=7)]}, actor=c.actor)["source_id"] for name in ("医療法人合成病院", "合成病院")]
        before = c.read()
        pharmacy_sources.merge(db, first, second, "同じ病院の表記", expected_version=1, actor=c.actor)
        assert c.read() == before and len(before["items"]) == 2
        request = c.call({"result": "replied", "answer_kind": "direct", "memo": "合成の回答"},
                         {"result": "callback", "answer_kind": "none"})
        write(db, c.actor, "answer", sent, **dict(ANSWER, answered_at="2026-12-20T10:00"))
        contacts = db.execute("SELECT COUNT(*) FROM contact_logs").fetchone()[0]
        with pytest.raises(Conflict):
            c.write("contact.topics", **request)
        assert db.execute("SELECT COUNT(*) FROM contact_logs").fetchone()[0] == contacts
        assert [r["after"] for r in c.read()["items"]] == [target["contact_id"]]


def test_sent_prescription_requires_a_unique_matching_edition_and_patient_scope(world):
    db, actor, clerk, patient, other = world
    rid = prescription(db, actor, patient)
    draft_row = write(db, clerk, "save", values=draft(patient, prescription_id=rid))
    original = rx.update(db, rid, {"prescriber": "合成旧医"}, expected_version=1, actor=actor)
    with pytest.raises(ValueError, match="version_conflict"):
        write(db, actor, "send", draft_row, sent_at=SENT, prescription_version=1)
    sent = write(db, actor, "send", draft_row, sent_at=SENT, prescription_version=2)
    rx.update(db, rid, {"prescriber": "合成新医"}, expected_version=2, actor=actor)

    def read(allowed):
        params = dict(patient=patient, id=sent["inquiry_id"], part="sent-prescription")
        return pharmacy_api.read(db, "inquiries", params, allowed=allowed)["items"][0]

    with pytest.raises(ValueError, match="project_not_allowed"):
        read({12})
    assert read({11})["sent_prescription"] == original
    pharmacy_inquiries.audit(db, actor, "pharmacy.prescription.update", rid, None, {**original, "patient_id": other})
    assert read({11})["sent_prescription"] == original
    pharmacy_inquiries.audit(db, actor, "pharmacy.prescription.update", rid, None, original)
    assert read({11})["sent_prescription"] is None
    db.execute("UPDATE pharmacy_inquiries SET sent_prescription_version=NULL WHERE inquiry_id=?", (sent["inquiry_id"],))
    legacy = read({11})
    assert legacy["target_version"] is None and legacy["target_current_version"] == 3 and legacy["sent_prescription"] is None


def test_wrong_patient_void_blocks_only_that_prescription_in_inquiry_history(world):
    db, actor, clerk, patient, _ = world
    source, target = (prescription(db, actor, patient) for _ in range(2))
    row = write(db, clerk, "save", values=draft(patient, prescription_id=source))
    sent = write(db, actor, "send", row, sent_at=SENT, prescription_version=1)
    answered = write(db, clerk, "answer", sent, **ANSWER)
    final = write(db, actor, "resolve", answered, status="partial", reflected_prescription_id=target,
                  reflected_scope="合成薬A")

    def detail():
        params = dict(patient=patient, id=final["inquiry_id"], part="sent-prescription")
        return pharmacy_api.read(db, "inquiries", params, allowed={11})["items"][0]

    rx.void(db, target, "wrong_patient", "", expected_version=1, actor=actor)
    partial = detail()
    assert not partial["target_wrong_patient"] and partial["reflected_wrong_patient"]
    assert partial["sent_prescription"]["prescription_id"] == source
    rx.void(db, source, "wrong_patient", "", expected_version=1, actor=actor)
    blocked = detail()
    assert blocked["target_wrong_patient"] and blocked["sent_prescription"] is None
    assert blocked["reflected_version"] == blocked["sent_prescription_version"] == 1
    assert blocked["answer"] == ANSWER["answer"] and blocked["status"] == "partial"
    marks, _ = pharmacy_inquiries.communicated(db, patient, SENT[:10], SENT[:10])
    assert marks[0]["target_wrong_patient"] and marks[0]["reflected_wrong_patient"]
    rx.restore(db, source, "患者を再確認", expected_version=2, actor=actor)
    assert detail()["sent_prescription"]["version"] == 1
    rx.void(db, source, "entry_error", "", expected_version=3, actor=actor)
    normal = detail()
    assert normal["target_voided_at"] and not normal["target_wrong_patient"] and normal["sent_prescription"]["version"] == 1


def test_undecided_answer_correction_partial_resolve_and_dual_reference_dedup(world):
    db, actor, clerk, pid, _ = world
    source, target = (prescription(db, actor, pid) for _ in range(2))
    sent = write(db, actor, "send", write(db, clerk, "save", values=draft(pid, kind="inquiry", prescription_id=source)), sent_at=SENT)
    assert pharmacy_api.read(db, "inquiries.of-prescription", {"patient": pid, "prescription": source})["unanswered_count"] == 1
    corrected = write(db, clerk, "answer", write(db, clerk, "answer", sent, **ANSWER), **{**ANSWER, "answer": "合成の訂正回答"}, reason="確認追記")
    assert corrected["status"] == "sent" and pharmacy_api.read(db, "inquiries.of-prescription", {"patient": pid, "prescription": source})["unanswered_count"] == 0
    final = write(db, actor, "resolve", corrected, status="partial", reflected_prescription_id=target, reflected_scope="合成薬Aのみ")
    for op, extra in (("answer", {**ANSWER, "reason": "再回答"}), ("withdraw", {"reason": "確定後取消"})):
        with pytest.raises(ValueError, match="bad_transition"):
            write(db, actor, op, final, **extra)
    same = write(db, actor, "send", write(db, clerk, "save", values=draft(pid, kind="inquiry", prescription_id=source)), sent_at=SENT)
    write(db, actor, "resolve", write(db, clerk, "answer", same, **ANSWER), status="reflected", reflected_prescription_id=source)
    src_items = pharmacy_api.read(db, "inquiries.of-prescription", {"patient": pid, "prescription": source})["items"]
    tgt_items = pharmacy_api.read(db, "inquiries.of-prescription", {"patient": pid, "prescription": target})["items"]
    assert len(src_items) == 2 and len({it["inquiry_id"] for it in src_items}) == 2 and [it["inquiry_id"] for it in tgt_items] == [final["inquiry_id"]]
    counts = {r["prescription_id"]: r["inquiry_count"] for r in pharmacy_api.read(db, "prescriptions", {"patient": pid})["items"]}
    assert (counts[source], counts[target]) == (2, 1)

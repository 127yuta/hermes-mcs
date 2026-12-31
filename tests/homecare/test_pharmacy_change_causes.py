"""年表の変化の「きっかけ」（#1425）: 薬剤師が選んだ訪問・照会だけを処方に結び、外すと記録が残る — 完全合成。"""
from copy import deepcopy
import sqlite3

import pytest

import homecare_api
import homecare_testkit as kit
import homecare_visits as visits
import pharmacy_api
import pharmacy_change_causes as causes
import pharmacy_drug_timeline as timeline
import pharmacy_inquiries as inquiries
import pharmacy_prescriptions as prescriptions
from homecare_records import InvalidFields
from homecare_store import Conflict, transaction
from homecare_testkit import REGISTRY
from rx_testkit import line

SIGNED = {"resident": True, "auth_method": "session"}
SENT = "2026-10-02T09:00"


@pytest.fixture
def world(tmp_path):
    db = kit.connect(tmp_path / "homecare.db")
    pharmacist = kit.first_staff(db)["staff_id"]
    clerk = kit.staff(db, pharmacist)["staff_id"]
    a, b = [kit.patient(db, pharmacist, name=name)["patient_id"] for name in ("合成 甲", "合成 乙")]
    yield db, pharmacist, clerk, a, b
    db.close()


def _rx(db, actor, pid, issued_on, amount="1"):
    return prescriptions.create(db, {"patient_id": pid, "issued_on": issued_on, "institution": "合成医院",
                                     "lines": [line("合成薬A錠5mg", amount=amount, days=14, started_on=issued_on,
                                                    drug_code="690000011")]}, actor=actor)


def _visit(db, actor, pid, day="2026-10-01", **values):
    return visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                        "visit_date": day, "start_time": "10:00", "status": "planned", **values},
                         actor=actor)


def _inquiry(db, actor, pid, *, send=True, kind="inquiry", sent_at=SENT):
    with transaction(db):
        row = inquiries.write_tx(db, "inquiry.save", {"actor": actor, "values": {
            "patient_id": pid, "kind": kind, "category": "other", "content": "合成の照会", "rationale": "合成の検討",
            "to_whom": "合成医", "channel": "phone"}}, actor=actor, registry=REGISTRY)
        if send:
            row = inquiries.write_tx(db, "inquiry.send", {"actor": actor, "id": row["inquiry_id"],
                                                          "expected_version": row["version"], "sent_at": sent_at},
                                     actor=actor, registry=REGISTRY)
    return row


def _join(db, actor, rx, target, key="visit_id", **extra):
    values = {"prescription_id": rx["prescription_id"], "expected_prescription_version": rx["version"],
              key: target[key], "expected_target_version": target["version"], **extra}
    with transaction(db):
        return causes.create_tx(db, values, actor=actor, registry=REGISTRY)


def _remove(db, actor, cause, version=None):
    with transaction(db):
        return causes.remove_tx(db, cause["cause_id"], cause["version"] if version is None else version,
                                actor=actor, registry=REGISTRY)


def _audits(db):
    return [row[0] for row in db.execute(
        "SELECT kind FROM audit_events WHERE kind LIKE 'pharmacy.change-cause.%' ORDER BY rowid")]


def test_a_join_keeps_who_and_when_and_a_removal_keeps_the_row(world):
    db, pharmacist, other, a, _b = world
    other = kit.staff(db, pharmacist, name="合成 薬剤師二", codes=("pharmacy.pharmacist",))["staff_id"]
    rx = _rx(db, pharmacist, a, "2026-10-03")
    before = prescriptions.prescription(db, rx["prescription_id"])
    joined = _join(db, pharmacist, rx, _visit(db, pharmacist, a))
    assert joined["created_by"] == pharmacist and joined["created_at"] and joined["cancelled_at"] is None
    assert [c["cause_id"] for c in causes.live(db, a)] == [joined["cause_id"]]
    assert causes.live(db, a)[0]["created_by_name"] == "合成 薬剤師"
    removed = _remove(db, other, joined)
    assert removed["cancelled_by"] == other and removed["cancelled_at"] and removed["version"] == 2
    assert causes.live(db, a) == []
    assert db.execute("SELECT COUNT(*) FROM pharmacy_change_causes").fetchone()[0] == 1
    assert _audits(db) == ["pharmacy.change-cause.create", "pharmacy.change-cause.remove"]
    # The prescription's lines, version and stored digests are untouched by joining and removing.
    assert prescriptions.prescription(db, rx["prescription_id"]) == before


def test_a_removed_join_can_be_made_again_but_a_live_one_only_once(world):
    db, pharmacist, _clerk, a, _b = world
    rx = _rx(db, pharmacist, a, "2026-10-03")
    visit = _visit(db, pharmacist, a)
    first = _join(db, pharmacist, rx, visit)
    with pytest.raises(Conflict, match="cause_already_linked"):
        _join(db, pharmacist, rx, visit)
    with pytest.raises(Conflict, match="version_conflict"):
        _remove(db, pharmacist, first, version=2)
    _remove(db, pharmacist, first)
    with pytest.raises(Conflict, match="already_cancelled"):
        _remove(db, pharmacist, first, version=2)
    assert _join(db, pharmacist, rx, visit)["cause_id"] != first["cause_id"]


def test_only_a_communicated_standing_inquiry_or_a_visit_that_is_not_cancelled_can_be_joined(world):
    db, pharmacist, _clerk, a, _b = world
    rx = _rx(db, pharmacist, a, "2026-10-03")
    sent = _inquiry(db, pharmacist, a)
    assert _join(db, pharmacist, rx, sent, key="inquiry_id")["inquiry_id"] == sent["inquiry_id"]
    draft = _inquiry(db, pharmacist, a, send=False)
    with pytest.raises(InvalidFields):
        _join(db, pharmacist, rx, draft, key="inquiry_id")
    with transaction(db):
        withdrawn = inquiries.write_tx(db, "inquiry.withdraw", {"actor": pharmacist, "id": sent["inquiry_id"],
                                                                "expected_version": sent["version"], "reason": "合成"},
                                       actor=pharmacist, registry=REGISTRY)
    with pytest.raises(InvalidFields):
        _join(db, pharmacist, _rx(db, pharmacist, a, "2026-10-20"), withdrawn, key="inquiry_id")
    cancelled = _visit(db, pharmacist, a, day="2026-10-05", status="cancelled")
    with pytest.raises(InvalidFields):
        _join(db, pharmacist, rx, cancelled)


def test_another_patients_record_answers_like_a_missing_one(world):
    db, pharmacist, _clerk, a, b = world
    rx = _rx(db, pharmacist, a, "2026-10-03")
    for target, key in ((_visit(db, pharmacist, b), "visit_id"), (_inquiry(db, pharmacist, b), "inquiry_id")):
        with pytest.raises(InvalidFields):
            _join(db, pharmacist, rx, target, key=key)
    # The storage refuses it too, whatever writes the row.
    visit = _visit(db, pharmacist, b, day="2026-10-04")
    with pytest.raises(sqlite3.IntegrityError, match="patient_mismatch"):
        db.execute("INSERT INTO pharmacy_change_causes(patient_id,prescription_id,visit_id,created_by,created_at,"
                   "updated_at) VALUES (?,?,?,?,1,1)", (a, rx["prescription_id"], visit["visit_id"], pharmacist))
    joined = _join(db, pharmacist, rx, _visit(db, pharmacist, a))
    with pytest.raises(sqlite3.IntegrityError, match="append_only"):
        db.execute("UPDATE pharmacy_change_causes SET visit_id=? WHERE cause_id=?", (visit["visit_id"], joined["cause_id"]))


def test_a_join_needs_one_target_the_versions_shown_and_a_pharmacist(world):
    db, pharmacist, clerk, a, _b = world
    rx = _rx(db, pharmacist, a, "2026-10-03")
    visit = _visit(db, pharmacist, a)
    inquiry = _inquiry(db, pharmacist, a)
    with pytest.raises(InvalidFields):
        _join(db, pharmacist, rx, visit, inquiry_id=inquiry["inquiry_id"])
    with pytest.raises(Conflict, match="version_conflict"):
        _join(db, pharmacist, {**rx, "version": rx["version"] + 1}, visit)
    with pytest.raises(Conflict, match="version_conflict"):
        _join(db, pharmacist, rx, {**visit, "version": visit["version"] + 1})
    with pytest.raises(ValueError, match="pharmacist_required"):
        _join(db, clerk, rx, visit)
    prescriptions.void(db, rx["prescription_id"], "entry_error", "合成", expected_version=rx["version"], actor=pharmacist)
    with pytest.raises(Conflict, match="prescription_voided"):
        _join(db, pharmacist, rx, visit)
    assert _audits(db) == []


def test_the_write_routes_need_a_signed_in_pharmacist(world):
    db, pharmacist, _clerk, a, _b = world
    rx = _rx(db, pharmacist, a, "2026-10-03")
    visit = _visit(db, pharmacist, a)
    body = {"actor": pharmacist, "prescription_id": rx["prescription_id"],
            "expected_prescription_version": rx["version"], "visit_id": visit["visit_id"],
            "expected_target_version": visit["version"]}

    def write(op, values, context):
        return homecare_api.write(db, "pharmacy/change-cause." + op, values, registry=REGISTRY, allowed=None,
                                  actor_context={"staff_id": pharmacist, **context})["record"]

    with pytest.raises(ValueError, match="^auth_required$"):
        homecare_api.write(db, "pharmacy/change-cause.create", body, registry=REGISTRY, allowed=None,
                           actor_context={"staff_id": None, "resident": False, "auth_method": "none"})
    made = write("create", body, SIGNED)
    gone = write("remove", {"actor": pharmacist, "id": made["cause_id"], "expected_version": made["version"]}, SIGNED)
    assert gone["cancelled_by"] == pharmacist


def test_the_timeline_carries_purposes_inquiries_prep_reasons_and_joins(world):
    db, pharmacist, _clerk, a, b = world
    _rx(db, pharmacist, a, "2026-09-01")
    changed = _rx(db, pharmacist, a, "2026-10-03", amount="2")
    visit = _visit(db, pharmacist, a, purposes=["pharmacy.purpose.rx_change", "pharmacy.purpose.leftover"])
    plain = _visit(db, pharmacist, a, day="2026-10-10")
    inquiry = _inquiry(db, pharmacist, a, kind="proposal")
    _inquiry(db, pharmacist, b)
    import pharmacy_prep
    pharmacy_prep.save(db, a, {"expected_revision": 0, "effective_on": "2026-10-01", "reason": "",
                               "values": {"holder": "BOX"}}, actor=pharmacist)
    shown = timeline.timeline(db, a, start="2026-09-01", end="2026-12-31", today="2026-12-24")
    joined = _join(db, pharmacist, changed, visit)
    result = timeline.timeline(db, a, start="2026-09-01", end="2026-12-31", today="2026-12-24")
    assert result["history_revision"] != shown["history_revision"]
    assert [(v["visit_id"], v["purposes"]) for v in result["visits"]] == [
        (visit["visit_id"], ["pharmacy.purpose.rx_change", "pharmacy.purpose.leftover"]), (plain["visit_id"], [])]
    assert [(i["inquiry_id"], i["kind"], i["status"]) for i in result["inquiries"]] == [
        (inquiry["inquiry_id"], "proposal", "sent")]
    assert [(p["kind"], p["date"], p["text"]) for p in result["prep_changes"]] == [("default", "2026-10-01", "BOX")]
    assert result["prep_state"] == "ok"
    (cause,) = result["causes"]
    assert (cause["cause_id"], cause["kind"], cause["prescription_id"], cause["visit_purposes"]) == (
        joined["cause_id"], "visit", changed["prescription_id"], ["pharmacy.purpose.rx_change",
                                                                  "pharmacy.purpose.leftover"])
    _remove(db, pharmacist, joined)
    assert timeline.timeline(db, a, start="2026-09-01", end="2026-12-31", today="2026-12-24")["causes"] == []


def test_a_joined_inquiry_sent_far_from_the_window_is_still_returned(world):
    db, pharmacist, _clerk, a, _b = world
    _rx(db, pharmacist, a, "2026-09-01")
    changed = _rx(db, pharmacist, a, "2026-12-01", amount="2")
    inquiry = _inquiry(db, pharmacist, a)
    _join(db, pharmacist, changed, inquiry, key="inquiry_id")
    result = timeline.timeline(db, a, start="2026-11-20", end="2026-12-31", today="2026-12-24")
    assert [i["inquiry_id"] for i in result["inquiries"]] == [inquiry["inquiry_id"]]
    assert [c["inquiry_id"] for c in result["causes"]] == [inquiry["inquiry_id"]]


def test_inquiries_cut_within_the_same_day_stay_partial_even_on_a_near_read(world, monkeypatch):
    db, pharmacist, _clerk, a, _b = world
    day = "2026-09-01"
    _rx(db, pharmacist, a, day)
    first = _inquiry(db, pharmacist, a, sent_at=day + "T09:00")
    _inquiry(db, pharmacist, a, sent_at=day + "T09:00")
    monkeypatch.setattr(inquiries, "TIMELINE_LIMIT", 1)
    for result in (timeline.timeline(db, a, start=day, end=day, today=day), timeline.near_inquiries(db, a, day)):
        assert result["inquiries_through"] == day
        assert [row["inquiry_id"] for row in result["inquiries"]] == [first["inquiry_id"]]


def test_more_inquiries_than_one_read_say_how_far_they_reach_and_a_change_reads_its_own(world, monkeypatch):
    db, pharmacist, _clerk, a, b = world
    _rx(db, pharmacist, a, "2026-09-01")
    _rx(db, pharmacist, a, "2026-12-01", amount="2")
    early = [_inquiry(db, pharmacist, a, sent_at=f"2026-09-0{day}T09:00") for day in (2, 3)]
    late = _inquiry(db, pharmacist, a, sent_at="2026-12-05T09:00")
    _inquiry(db, pharmacist, b, sent_at="2026-12-05T09:00")
    result = timeline.timeline(db, a, start="2026-09-01", end="2026-12-31", today="2026-12-24")
    assert result["inquiries_through"] is None
    assert [i["inquiry_id"] for i in result["inquiries"]] == [*(i["inquiry_id"] for i in early), late["inquiry_id"]]
    monkeypatch.setattr(inquiries, "TIMELINE_LIMIT", 2)
    cut = timeline.timeline(db, a, start="2026-09-01", end="2026-12-31", today="2026-12-24")
    # The oldest two are read; the change on 12-01 cannot be told it has no near inquiry.
    assert cut["inquiries_through"] == "2026-09-03"
    assert late["inquiry_id"] not in [i["inquiry_id"] for i in cut["inquiries"]]
    near = homecare_api.read(db, "pharmacy/drug-timeline.inquiries", {"patient": str(a), "day": "2026-12-01"},
                             registry=REGISTRY)
    assert (near["day"], near["inquiries_through"]) == ("2026-12-01", None)
    assert [(i["inquiry_id"], i["patient_id"]) for i in near["inquiries"]] == [(late["inquiry_id"], a)]
    for bad in ({"patient": str(a), "day": "2026-13-01"}, {"patient": str(a)}):
        with pytest.raises(ValueError, match="bad_request"):
            homecare_api.read(db, "pharmacy/drug-timeline.inquiries", bad, registry=REGISTRY)


def _reason_api(db, pharmacist, patient, rx):
    options = {"registry": REGISTRY, "actor_context": {**SIGNED, "staff_id": pharmacist}}

    def read(**params):
        return homecare_api.read(db, "pharmacy/change-reasons", {"patient": patient, "prescription": rx["prescription_id"],
                                 "version": rx["version"], **params}, **options)

    def write(op="create", *, allowed=None, **body):
        return homecare_api.write(db, "pharmacy/change-reason." + op, {"patient": patient, "actor": pharmacist, **body},
                                  allowed=allowed, **options)["record"]

    return read, write


def test_reasons_keep_the_exact_line_version_and_only_an_explicit_quote(world):
    from pharmacy_change_reasons import for_intervention

    db, pharmacist, _, a, b = world
    day = "2026-10-03"
    prior = _rx(db, pharmacist, a, day)
    foreign = _rx(db, pharmacist, b, day)
    lines = [line("合成薬A錠5mg", drug_code="690000011", days=7),
             line("合成薬A錠10mg", drug_code="690000012", days=7)]
    changed = prescriptions.create(db, {"patient_id": a, "issued_on": day, "lines": lines}, actor=pharmacist)
    inquiry = _inquiry(db, pharmacist, a)
    with transaction(db):
        answered = inquiries.write_tx(db, "inquiry.answer", {
            "id": inquiry["inquiry_id"], "expected_version": 2, "answer": "合成の眠気のため5mgだけを変更",
            "answer_source": "合成の電話", "answered_at": "2026-10-02T10:00"}, actor=pharmacist, registry=REGISTRY)
    cause = _join(db, pharmacist, changed, answered, "inquiry_id")
    assert cause["prescription_version"] == 1 and cause["target_version"] == 3
    read, write = _reason_api(db, pharmacist, a, changed)
    assert read(position=1)["items"] == []
    assert {c["prescription_id"] for c in read(position=1, choices="1")["choices"]} == {prior["prescription_id"]}
    body = dict(prescription_id=changed["prescription_id"], prescription_version=1, position=1, expected_head=0,
                previous_id=prior["prescription_id"], previous_position=1, previous_version=1, change_kind="decrease",
                reason_kind="explicit", cause_id=cause["cause_id"], target_version=3, source_field="answer",
                source_quote="合成の眠気のため", speaker="合成医師", stated_on=day, confirmation="confirmed")
    with pytest.raises(ValueError, match="project_not_allowed"):
        write(allowed=set(), **body)
    assert read(position=1)["items"] == []
    for error in ({"previous_id": foreign["prescription_id"]}, {"previous_version": 2}, {"target_version": 1},
                  {"position": 3}, {"source_quote": "合成の推測"}, {"source_field": "content"}, {"speaker": ""},
                  {"source_quote": ""}, {"stated_on": "2026-02-31"}):
        with pytest.raises(ValueError):
            write(**{**body, **error})
    created = write(**body)
    for head in (0, 1):
        with pytest.raises(Conflict, match="version_conflict"):
            write(**{**body, "expected_head": head})
    before = db.total_changes
    assert read(position=2)["items"] == []
    target = (changed["prescription_id"], 1, 1)
    direct, = for_intervention(db, a, answered["inquiry_id"], {target})
    assert direct["source_quote"] == body["source_quote"]
    assert not for_intervention(db, a, answered["inquiry_id"], {(target[0], 1, 2)})
    assert not for_intervention(db, a, answered["inquiry_id"] + 1, {target})
    assert not for_intervention(db, b, answered["inquiry_id"], {target})
    item, = read(position=1, inquiry=answered["inquiry_id"])["items"]
    assert item["state"] == "current" and item["source_quote"] == body["source_quote"]
    assert item["pair"]["after"]["line"]["drug_name"] == "合成薬A錠5mg"
    assert db.total_changes == before
    prescriptions.update(db, changed["prescription_id"], {"lines": lines[::-1], "mixes": [], "prep_groups": []},
                         expected_version=1, actor=pharmacist)
    assert read(version=2, position=1)["items"] == [] and read(version=2, position=2)["items"] == []
    assert not for_intervention(db, a, answered["inquiry_id"], {target})
    assert read(version=2, position=1)["earlier"]
    assert read(version=2)["items"][0]["state"] == "historical"
    assert read(version=2)["current_lines"][0]["line"]["drug_name"] == "合成薬A錠10mg"
    assert read(position=1)["items"][0]["pair"]["after"]["line"]["drug_name"] == "合成薬A錠5mg"
    with transaction(db):
        inquiries.write_tx(db, "inquiry.answer", {"id": inquiry["inquiry_id"], "expected_version": 3,
                           "answer": "訂正済み", "answer_source": "電話", "answered_at": "2026-10-02T10:00",
                           "reason": "合成の訂正"}, actor=pharmacist, registry=REGISTRY)
    missing, = read()["items"]
    assert missing["state"] == "unavailable" and "source_quote" not in missing and "speaker" not in missing
    write("remove", id=created["reason_id"], expected_version=1, withdrawal="合成の撤回")
    assert [row[0] for row in db.execute(
        "SELECT kind FROM audit_events WHERE kind LIKE 'pharmacy.change-reason.%' ORDER BY rowid")] == [
        "pharmacy.change-reason.create", "pharmacy.change-reason.remove"]
    assert read()["items"][0]["state"] == "withdrawn"
    with pytest.raises(Conflict):
        write("remove", id=created["reason_id"], expected_version=1, withdrawal="二重送信")


@pytest.mark.parametrize("change,side", [("start", "before"), ("stop", "after")])
def test_related_visit_and_assessment_never_turn_into_an_explicit_reason(world, change, side):
    db, actor, _, patient, _ = world
    record = _rx(db, actor, patient, "2026-10-02")
    visit = _visit(db, actor, patient)
    cause = _join(db, actor, record, visit)
    read, write = _reason_api(db, actor, patient, record)
    base = dict(prescription_id=record["prescription_id"], prescription_version=1, position=1, change_kind=change,
                confirmation="pending")
    write(**base, reason_kind="related", cause_id=cause["cause_id"], target_version=1, expected_head=0)
    write(**base, reason_kind="assessment", assessment="合成の薬剤師評価", expected_head=1)
    items = read(position=1)["items"]
    assert [r["reason_kind"] for r in items] == ["assessment", "related"]
    assert all(r["pair"][side] is None and not r["source_quote"] for r in items)
    _remove(db, actor, cause)
    assert [r["state"] for r in read()["items"]] == ["current", "unavailable"]
    prescriptions.void(db, record["prescription_id"], "entry_error", "", expected_version=1, actor=actor)
    with pytest.raises(Conflict):
        write(**base, reason_kind="unknown", expected_head=2)


def test_pre_reason_link_has_no_invented_version_after_upgrade_and_reopen(tmp_path):
    import dataclasses
    import shutil

    import homecare_modules
    import homecare_store
    import pharmacy_module

    path = tmp_path / "legacy.db"
    folder = tmp_path / "before-reasons"
    folder.mkdir()
    for source in pharmacy_module.MODULE.migrations.glob("*.sql"):
        if int(source.name[:4]) < 62:
            shutil.copy(source, folder / source.name)
    old = dataclasses.replace(pharmacy_module.MODULE, migrations=folder)
    registry = homecare_modules.Registry([old], bundled=[old])
    from rx_testkit import historical

    db = homecare_store.connect(path, registry.modules)
    actor, patient = kit.staff_and_patient(db)
    record = historical(db, {"patient_id": patient, "issued_on": "2026-10-03", "institution": "合成医院",
                             "lines": [{"drug_name": "合成薬A錠5mg", "days": 14, "line_kind": "regular",
                                        "started_on": "2026-10-03", "code_system": "receipt",
                                        "drug_code": "690000011"}]}, actor=actor)
    target = _inquiry(db, actor, patient)
    with transaction(db):
        db.execute("INSERT INTO pharmacy_change_causes(patient_id,prescription_id,inquiry_id,created_by,created_at,updated_at)"
                   " VALUES(?,?,?,?,1,1)", (patient, record["prescription_id"], target["inquiry_id"], actor))
    db.close()
    for _ in range(2):
        db = homecare_store.connect(path, REGISTRY.modules)
        try:
            source, = causes.live(db, patient)
            assert source["prescription_version"] is None and source["target_version"] is None
            read, _write = _reason_api(db, actor, patient, record)
            assert read()["sources"][0]["state"] == "legacy" and not read()["items"]
            assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        finally:
            db.close()


def test_reason_timeline_separates_reported_use_and_assessment_by_line(world):
    db, actor, _, patient, _ = world
    day = "2026-10-03"
    rx = prescriptions.create(db, {"patient_id": patient, "issued_on": day,
                              "lines": [line("合成薬5mg", days=7), line("合成薬10mg", days=7, drug_code="690000002")]},
                              actor=actor)
    key = rx["prescription_id"]

    def post(op, **values):
        return homecare_api.write(db, "pharmacy/" + op, {"actor": actor, **values}, registry=REGISTRY, allowed=None,
                                  actor_context={**SIGNED, "staff_id": actor})["record"]

    qid = post("inquiry.save", values={"patient_id": patient, "prescription_id": key, "kind": "proposal",
               "category": "other", "channel": "phone", "content": "合成の提案", "rationale": "合成の検討",
               "to_whom": "合成医師"})["inquiry_id"]
    post("inquiry.send", id=qid, expected_version=1, sent_at=day + "T10:00")
    post("inquiry.answer", id=qid, expected_version=2, answered_at=day + "T11:00", answer="合成の回答", answer_source="電話")
    use = dict(kind="use", result="used", source_kind="reported", observed_at=day + "T14:00", precision="minute",
               informant="合成の家族", evidence="合成の伝聞", position=1, prescription_id=key)
    assessment = dict(use, kind="assessment", result="uncertain", source_kind="direct",
                      observed_at="2026-10-04T10:00", item="眠気")
    for index, values in enumerate((use, assessment)):
        post("outcome.record", patient=patient, id=qid, inquiry_version=3, target_version=1,
             reflection_version=None, expected_version=index, values=values)
    read, _ = _reason_api(db, actor, patient, rx)
    before = db.total_changes
    one = read(position=1)
    assert not one["items"] and not one["sources"] and not read(position=2)["observations"]
    assert [(e["source_kind"], e["result"]) for e in one["observations"]] == [("reported", "used"), ("direct", "uncertain")]
    assert db.total_changes == before
    prescriptions.update(db, key, dict(lines=[line("合成薬10mg", days=7, drug_code="690000002"),
                                              line("合成薬5mg", days=7, amount="2")], mixes=[], prep_groups=[]),
                         expected_version=1, actor=actor)
    before = db.total_changes
    current = read(version=2, position=1)
    assert current["earlier"] and current["observations"] == [] and read(version=2, position=2)["observations"] == []
    assert not read(position=2)["observations"]
    old = read(position=1)["observations"]
    assert [(e["prescription_version"], e["position"], e["drug_name"], e["result"]) for e in old] == [
        (1, 1, "合成薬5mg", "used"), (1, 1, "合成薬5mg", "uncertain")]
    assert read(version=2)["past_observations"] == old
    assert not read(position=1, inquiry=qid + 1)["observations"]
    assert db.total_changes == before
    post("inquiry.answer", id=qid, expected_version=3, answered_at=day + "T11:00", answer="回答の訂正",
         answer_source="電話", reason="記載訂正")
    assert not read(position=1)["observations"]


def test_two_versions_of_one_prescription_are_two_explicit_line_choices(world):
    db, actor, _, patient, _ = world
    a = line("合成薬5mg", days=7, amount="2")
    b = line("合成薬10mg", days=7, drug_code="690000002")
    record = prescriptions.create(db, dict(patient_id=patient, issued_on="2026-10-03", lines=[a, b]), actor=actor)
    key = record["prescription_id"]
    prescriptions.update(db, key, dict(lines=[b, line("合成薬5mg", days=7, amount="1")], mixes=[], prep_groups=[]),
                         expected_version=1, actor=actor)
    read, write = _reason_api(db, actor, patient, record)
    choices = read(version=2, position=2, choices="1")["choices"]
    assert [(r["version"], r["position"]) for r in choices if r["prescription_id"] == key] == [(1, 1), (1, 2)]
    fields = dict(prescription_id=key, prescription_version=2, position=2, change_kind="decrease",
                  previous_id=key, previous_version=1, previous_position=1, reason_kind="assessment",
                  confirmation="confirmed", assessment="合成の見立て", expected_head=0)
    for invalid in (dict(previous_version=2), dict(previous_version=3), dict(previous_position=3)):
        with pytest.raises(ValueError):
            write(**{**fields, **invalid})
    write(**fields)
    item, = read(version=2, position=2)["items"]
    assert item["state"] == "current" and not read(version=2, position=1)["items"]
    pair = item["pair"]
    assert [(p["version"], p["position"], p["line"]["drug_name"]) for p in (pair["before"], pair["after"])] == [
        (1, 1, "合成薬5mg"), (2, 2, "合成薬5mg")]
    assert pair["before"]["line"]["dosage"]["amount"] == "2" and pair["after"]["line"]["dosage"]["amount"] == "1"
    assert choices[0]["dosage"]["amount"] == "2"
    prescriptions.update(db, key, dict(lines=[a, b], mixes=[], prep_groups=[]), expected_version=2, actor=actor)
    assert read(version=2, position=2)["items"][0]["state"] == "historical"
    assert {r["version"] for r in read(version=3, position=1, choices="1")["choices"] if r["prescription_id"] == key} == {1, 2}
    with pytest.raises(Conflict):
        write(**dict(fields, expected_head=1))


def test_withdrawal_rechecks_both_prescriptions_for_wrong_patient(world):
    db, actor, _, patient, _ = world
    first = _rx(db, actor, patient, "2026-10-01")
    current = _rx(db, actor, patient, "2026-10-03", amount="2")
    read, write = _reason_api(db, actor, patient, current)
    created = write(prescription_id=current["prescription_id"], prescription_version=1, position=1,
                    previous_id=first["prescription_id"], previous_version=1, previous_position=1,
                    change_kind="increase", reason_kind="unknown", confirmation="pending", expected_head=0)
    prescriptions.void(db, first["prescription_id"], "wrong_patient", "合成の取り違え", expected_version=1, actor=actor)
    before = db.total_changes
    assert not read(position=1)["items"]
    with pytest.raises(ValueError, match="not_found"):
        write("remove", id=created["reason_id"], expected_version=1, withdrawal="合成の訂正")
    assert db.total_changes == before


def test_reason_comparison_keeps_sites_and_administration_for_each_edition(world):
    db, actor, _, patient, _ = world

    def cream(site):
        return line("合成軟膏", form="3", unit="g", usage="合成の塗布指示", amount="10",
                    supplements=[{"kind": "6", "text": site}])

    injection = line("合成注", 2, form="5", unit="袋", route="intravenous", administration="合成指示", drug_code="690000002")
    prior = prescriptions.create(db, dict(patient_id=patient, issued_on="2026-10-01",
                                          lines=[cream("左上腕"), injection]), actor=actor)
    current = prescriptions.create(db, dict(patient_id=patient, issued_on="2026-10-02", lines=[cream("右上腕")]), actor=actor)
    read, write = _reason_api(db, actor, patient, current)
    key = current["prescription_id"]
    data = read(position=1, choices="1")
    first, second = data["choices"]
    assert first["direction"]["supplements"] == [{"kind": "6", "text": "左上腕"}]
    assert (second["route"], second["administration"]) == ("intravenous", "合成指示")
    assert data["selected"]["line"]["direction"]["supplements"] == [{"kind": "6", "text": "右上腕"}]
    write(prescription_id=key, prescription_version=1, position=1, change_kind="direction",
          previous_id=prior["prescription_id"], previous_version=1, previous_position=1,
          reason_kind="unknown", confirmation="pending", expected_head=0)
    pair = read(position=1)["items"][0]["pair"]
    assert [pair[side]["line"]["direction"]["supplements"][0]["text"] for side in ("before", "after")] == ["左上腕", "右上腕"]
    prescriptions.update(db, key, dict(lines=[cream("左上腕")], mixes=[], prep_groups=[]), expected_version=1, actor=actor)
    old = read(version=2, position=1, choices="1")["choices"][0]
    assert old["prescription_id"] == key and old["version"] == 1
    assert old["direction"]["supplements"] == [{"kind": "6", "text": "右上腕"}]


@pytest.mark.parametrize("kind", ["regular", "temporary"])
def test_opening_the_outlook_keeps_the_change_cause_and_its_visit(world, kind):
    db, actor, _clerk, patient, _other = world
    drug = {"days": 14, "timings": ["morning"], "per_day": 1, "drug_code": "690000011"}
    values = {"patient_id": patient, "issued_on": "2026-12-22", "institution": "合成医院",
              "lines": [line("合成薬A錠5mg", started_on="2026-12-22", **drug)]}
    before_rx = prescriptions.create(db, values, actor=actor)
    visit = _visit(db, actor, patient, day="2026-12-28")
    joined = _join(db, actor, before_rx, visit)
    values = {**values, "issued_on": "2027-01-05", "prescription_kind": kind,
              "lines": [line("合成薬A錠5mg", amount="2", started_on="2027-01-05", **drug)]}
    draft, stored = deepcopy(values), list(db.iterdump())

    def preview(**opened):
        return pharmacy_api.write(db, "prescription.preview", {"values": values, **opened},
                                  actor=actor, registry=REGISTRY)

    plain = preview()
    assert "next_regular_outlook" not in plain
    for _ in range(2):
        shown = preview(next_regular_outlook=True)
        outlook = shown.pop("next_regular_outlook")
        assert shown == plain
        row, = outlook["current"]
        assert (row["position"], row["drug_name"], row["timing"]) == (1, "合成薬A錠5mg", "morning")
        if kind == "regular":
            assert (outlook["status"], outlook["expanded"]) == ("ready", True)
            assert row["text"] == "今回の朝は包装指定なし。次回は同じ構成なら包装指定なしが候補"
            detail, = outlook["details"]
            assert (detail["drug_name"], detail["label"], detail["period_confirmed"]) == (
                "合成薬A錠5mg", "次回に照合する", False)
        else:
            assert (outlook["status"], outlook["expanded"], outlook["details"]) == ("temporary_only", False, None)
            assert row["text"] == "今回の朝は臨時・包装指定なし。次回の見通しは未判定"
    assert values == draft and list(db.iterdump()) == stored
    kept, = causes.live(db, patient)
    assert (kept["cause_id"], kept["prescription_id"], kept["visit_id"]) == (
        joined["cause_id"], before_rx["prescription_id"], visit["visit_id"])

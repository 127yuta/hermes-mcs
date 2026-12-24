"""年表の変化の「きっかけ」（#1425）: 薬剤師が選んだ訪問・照会だけを処方に結び、外すと記録が残る — 完全合成。"""
import sqlite3

import pytest

import homecare_api
import homecare_testkit as kit
import homecare_visits as visits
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

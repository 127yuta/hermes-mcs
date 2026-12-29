"""合成の訪問で確かめる、聞き取りの部分引用、訂正、再送と用途。"""
import json
import sqlite3
import time
import uuid

import pytest

import homecare_api
import homecare_links
import homecare_memos
import homecare_testkit as kit
import homecare_visits
import pharmacy_api
import pharmacy_hearings as hearings

BODY = "自分で管理したい、来月から朝の準備が難しい。"
DAY = "2026-12-10"


def scene(db):
    actor, patient = kit.staff_and_patient(db)
    visit = homecare_visits.create(db, kit.REGISTRY, {"patient_id": patient, "staff_id": actor,
        "kind": "pharmacy.home_visit", "visit_date": DAY}, actor=actor)
    homecare_memos.add(db, visit["visit_id"], BODY, actor=actor)
    return actor, patient, visit["visit_id"]


def sources(db, patient, visit, **params):
    params.setdefault("actor", homecare_visits.visit(db, visit)["staff_id"])
    return homecare_api.read(db, "pharmacy/hearings", {"patient": patient, "visit": visit, "sources": "1", **params},
                             registry=kit.REGISTRY, allowed=None)


def select(src, start, end, **values):
    return {**{k: src[k] for k in hearings.ORIGIN}, "start": start, "end": end, "speaker": "patient",
            "subject": "patient", "kind": "statement", "certainty": "direct", "observed_on": DAY,
            "purposes": ["record", "profile"], **values}


def post(db, actor, patient, visit, *, op="save", allowed=None, version=1, **values):
    return homecare_api.write(db, "pharmacy/hearing." + op,
        {"actor": actor, "patient": patient, "visit": visit, "expected_visit_version": version, **values},
        registry=kit.REGISTRY, allowed=allowed,
        actor_context={"resident": True, "staff_id": actor, "auth_method": "session"})["record"]["fact_ids"]


def test_two_facts_one_sentence_no_duplicate_words_or_implicit_profile_change(db):
    actor, patient, visit = scene(db)
    memo, = sources(db, patient, visit)["sources"]
    assert memo["body"] == BODY and memo["ranges"] == [[0, len(BODY)]]
    pos = BODY.index("、")
    first = select(memo, 0, pos)
    second = select(memo, pos + 1, len(BODY) - 1, speaker="family", speaker_name="娘", subject="family",
                    kind="plan", starts_on="2027-01-01", purposes=["record"])
    before = tuple(db.execute("SELECT * FROM patients WHERE patient_id=?", (patient,)).fetchone())
    ids = post(db, actor, patient, visit, facts=[first, second, first])
    assert len(ids) == 2
    assert post(db, actor, patient, visit, facts=[first, second]) == ids
    assert tuple(db.execute("SELECT * FROM patients WHERE patient_id=?", (patient,)).fetchone()) == before
    row, = hearings.available(db, patient, "profile")
    assert hearings.available(db, patient, "record", ids={ids[0]}) == [row]
    assert not hearings.available(db, patient, "record", ids=[])
    assert (row["quote"], row["speaker"], row["fact_id"]) == (BODY[:pos], "patient", ids[0])
    plan = hearings.current(db, patient, ids[1], 1, "record")
    assert (plan["quote"], plan["starts_on"], plan["speaker_name"]) == (BODY[pos+1:-1], "2027-01-01", "娘")
    assert not hearings.available(db, patient, "doctor") and not hearings.available(db, patient, "organize")
    events = db.execute("SELECT after_json FROM audit_events WHERE kind='pharmacy.hearing.save'").fetchall()
    assert len(events) == 2
    assert all("管理したい" not in r[0] for r in events)
    assert all("朝の準備" not in json.dumps(dict(r), ensure_ascii=False) for r in db.execute("SELECT * FROM pharmacy_hearing_facts"))
    with pytest.raises(ValueError, match="version_conflict"):
        post(db, actor, patient, visit, facts=[dict(first, purposes=["doctor"])])


def test_speakers_dates_ranges_and_source_versions_are_not_interchangeable(db):
    actor, patient, visit = scene(db)
    memo, = sources(db, patient, visit)["sources"]
    base = select(memo, 0, 3)
    ids = post(db, actor, patient, visit, facts=[base, dict(base, speaker="family", certainty="reported"),
                                                dict(base, observed_on="2026-12-09"), dict(base, start=1)])
    assert len(ids) == 4
    assert hearings.current(db, patient, ids[1], 1, "record")["certainty"] == "reported"
    homecare_memos.add(db, visit, BODY.split("、")[1] + BODY.split("、")[0], actor=actor)
    assert not hearings.available(db, patient, "record")
    current = sources(db, patient, visit)
    assert all(r["stale"] and "quote" not in r and "speaker_name" not in r for r in current["items"])
    with pytest.raises(ValueError, match="version_conflict"):
        post(db, actor, patient, visit, facts=[select(current["sources"][0], 0, 1), base])
    assert db.execute("SELECT count(*) FROM pharmacy_hearing_facts").fetchone()[0] == 4
    with pytest.raises(ValueError, match="version_conflict"):
        hearings.current(db, patient, ids[0], 1, "record")


def test_correction_withdrawal_and_supplement_are_scoped_and_append_only(db):
    actor, patient, visit = scene(db)
    memo, = sources(db, patient, visit)["sources"]
    base = select(memo, 0, 5)
    old, = post(db, actor, patient, visit, facts=[base])
    more, = post(db, actor, patient, visit, facts=[dict(base, supplements=old, expected_version=1, start=5, end=8)])
    correction = dict(base, supersedes=old, expected_version=1, speaker="family", reason="合成の訂正")
    new, = post(db, actor, patient, visit, facts=[correction])
    assert post(db, actor, patient, visit, facts=[correction]) == [new]
    assert hearings.current(db, patient, new, 2, "record")["supersedes"] == old
    assert post(db, actor, patient, visit, facts=[dict(base, speaker="family")]) == [new]
    with pytest.raises(ValueError, match="version_conflict"):
        post(db, actor, patient, visit, facts=[dict(base, speaker="family", purposes=["doctor"])])
    with pytest.raises(ValueError, match="version_conflict"):
        post(db, actor, patient, visit, facts=[dict(correction, speaker="other")])
    arguments = dict(op="withdraw", id=new, expected_version=2, reason="合成の撤回")
    retired = post(db, actor, patient, visit, **arguments)
    assert post(db, actor, patient, visit, **arguments) == retired
    assert [r["fact_id"] for r in hearings.available(db, patient, "record")] == [more]
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("DELETE FROM pharmacy_hearing_facts WHERE fact_id=?", (old,))


def test_scope_bad_ranges_and_clinical_uses(db):
    actor, patient, visit = scene(db)
    clerk = kit.staff(db, actor)["staff_id"]
    other = kit.patient(db, actor)["patient_id"]
    homecare_links.link(db, patient, 11, actor=actor)
    homecare_links.link(db, other, 12, actor=actor)
    memo, = sources(db, patient, visit)["sources"]
    entry = select(memo, 0, 3)
    with pytest.raises(ValueError, match="actor_required"):
        homecare_api.read(db, "pharmacy/hearings", {"patient": patient, "visit": visit, "sources": "1"},
                          registry=kit.REGISTRY, allowed={11})
    with pytest.raises(ValueError, match="actor_required"):
        homecare_api.read(db, "pharmacy/hearings", {"patient": patient, "visit": visit, "actor": clerk, "sources": "1"},
                          registry=kit.REGISTRY, allowed={11}, actor_context={"staff_id": actor, "auth_method": "session"})
    for broken in ({"end": 0}, {"start": True}, {"end": len(BODY) + 1}, {"purposes": ["fax"]},
                   {"starts_on": DAY, "ends_on": "2026-12-01"}, {"source_kind": "mcs"}, {"source_version": None}):
        with pytest.raises(ValueError):
            post(db, actor, patient, visit, facts=[entry, entry | broken])
    with pytest.raises(ValueError, match="project_not_allowed"):
        post(db, actor, patient, visit, allowed={12}, facts=[entry])
    with pytest.raises(ValueError):
        post(db, actor, other, visit, facts=[entry])
    for clinical in ({"kind": "assessment"}, {"purposes": ["doctor"]}, {"purposes": ["organize"]}):
        with pytest.raises(ValueError, match="pharmacist_required"):
            post(db, clerk, patient, visit, facts=[entry | clinical])
    assert not hearings.available(db, patient, "record")
    ident, = post(db, actor, patient, visit, facts=[entry])
    with pytest.raises(ValueError, match="^actor_required$"):
        homecare_api.read(db, "pharmacy/hearings", {"patient": other, "id": ident}, registry=kit.REGISTRY, allowed={12})
    with pytest.raises(ValueError, match="project_not_allowed"):
        homecare_api.read(db, "pharmacy/hearings", {"patient": other, "id": ident}, registry=kit.REGISTRY,
                          allowed={12}, actor_context={"staff_id": actor, "auth_method": "session"})
    with pytest.raises(ValueError):
        hearings.current(db, other, ident, 1, "record")
    homecare_visits.update(db, kit.REGISTRY, visit, {"visit_date": "2026-12-11"}, actor=actor, expected_version=1)
    with pytest.raises(ValueError, match="version_conflict"):
        post(db, actor, patient, visit, facts=[entry])
    assert not hearings.available(db, patient, "record")


def test_changed_record_and_reversed_contact_remove_only_their_own_ranges(db):
    actor, patient, visit = scene(db)

    def write(op, **body):
        return homecare_api.write(db, op, {"actor": actor, **body}, registry=kit.REGISTRY, allowed=None,
                                  actor_context={"resident": True, "staff_id": actor, "auth_method": "session"})

    write("visit-contact.record", visit=visit, expected_version=1, values={
        "recipient_kind": "patient", "recipient_id": patient, "channel": "phone", "direction": "out",
        "result": "reached", "decision": "confirmed", "contacted_at": DAY + "T09:00", "memo": "合成の連絡"})
    version = homecare_visits.visit(db, visit)["version"]
    draft = write("pharmacy/visit-record.create", expected_visit_version=version,
                  values={"visit_id": visit, "patient_id": patient, "support": "合成の支援"})["record"]
    by_kind = {s["source_kind"]: s for s in sources(db, patient, visit)["sources"]}
    assert set(by_kind) == {"memo", "contact", "record"}
    ids = post(db, actor, patient, visit, version=version, facts=[select(by_kind[k], 0, 3) for k in by_kind])
    assert len(ids) == 3
    write("pharmacy/visit-record.update", id=draft["record_id"], expected_version=draft["version"],
          expected_visit_version=version, values={"support": "合成の支援の訂正"})
    assert {r["source_kind"] for r in hearings.available(db, patient, "record")} == {"memo", "contact"}
    write("contact.reverse", id=by_kind["contact"]["source_id"], reason="合成の誤り")
    assert [r["source_kind"] for r in hearings.available(db, patient, "record")] == ["memo"]


def test_home_observation_is_checked_again_after_a_correction(db):
    actor, patient, visit = scene(db)

    def save(note, **extra):
        body = {"actor": actor, "request_key": f"{int(time.time() * 1000)}-{uuid.uuid4().hex}", "expected_version": 0,
                "values": dict(patient_id=patient, visit_id=visit, visit_version=1, place_kind="calendar",
                               place="合成の居間", timing="morning", starts_on=DAY, ends_on=DAY, result="set",
                               source="direct", precision="minute", observed_at=DAY + "T10:00", targets=[], note=note), **extra}
        return pharmacy_api.write(db, "home-observation.save", body,
                                  actor=actor, staff_id=actor, registry=kit.REGISTRY)["record"]

    original = save("合成の朝の準備")
    observed, = [s for s in sources(db, patient, visit)["sources"] if s["source_kind"] == "observation"]
    ident, = post(db, actor, patient, visit, facts=[select(observed, 3, 7, kind="observation", speaker="staff")])
    assert hearings.current(db, patient, ident, 1, "profile")["quote"] == "朝の準備"
    save("合成の訂正", supersedes=original["observation_id"], expected_version=1, reason="合成の理由")
    assert not hearings.available(db, patient, "profile")

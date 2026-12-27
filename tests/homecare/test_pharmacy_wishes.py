"""本人の希望、家族自身の希望、伝聞と利用先を合成の聞き取りから照合する。"""
import sqlite3

import pytest

import homecare_memos
import homecare_testkit as kit
import pharmacy_hearings
import pharmacy_wishes
from wish_testkit import World


def test_permission_and_speaker_are_independent(db):
    w = World(db)
    patient = w.hear("一人で管理したい")
    family = w.hear("一緒に管理したい", speaker="family", subject="family", name="合成家族甲")
    reported = w.hear("本人ができると言っていた", speaker="family", name="合成家族乙", reported=True)
    first = w.wish(patient, sharing="selected", purposes=["plan", "doctor"], summary="合成の要約")
    with pytest.raises(ValueError, match="version_conflict"):
        w.wish(patient, revision=0)
    with pytest.raises(ValueError, match="invalid_fields"):
        w.wish(family, sharing="unknown", purposes=["doctor"])
    w.wish(family, sharing="internal", purposes=["plan"])
    w.wish(reported)
    rows = w.read()["items"]
    assert len(rows) == 3
    assert {(r["subject"], r["speaker_name"], r["certainty"]) for r in rows} == {
        ("patient", "", "direct"), ("family", "合成家族甲", "direct"), ("patient", "合成家族乙", "reported")}
    assert rows[-1]["summary"] != rows[-1]["quote"]
    doctor = pharmacy_hearings.available(db, w.patient, "doctor")
    assert pharmacy_wishes.permissions(db, w.patient, "doctor", doctor) == {patient: first}
    withdrawn = w.wish(None, first, response="withdrawn")
    assert not pharmacy_wishes.allowed_facts(db, w.patient, "doctor", doctor)
    assert [x["wish_id"] for x in w.read(id=withdrawn)["items"]] == [withdrawn, first]
    assert len(w.read()["items"]) == 3
    with pytest.raises(sqlite3.IntegrityError, match="append_only"):
        db.execute("DELETE FROM pharmacy_wishes")


def test_wish_history_rechecks_source_and_current_use(db):
    w = World(db)
    fact = w.hear("合成の伝聞", speaker="family", name="合成家族甲", reported=True)
    old = w.wish(fact, sharing="internal", purposes=["plan"])
    corrected = w.hear("後日の本人発言", observed_on="2026-12-12")
    new = w.wish(corrected, old, sharing="internal", purposes=["plan"])
    current, previous = w.read(id=new)["items"]
    assert current["speaker"] == "patient" and previous["speaker"] == "family"
    assert pharmacy_wishes.allowed_facts(db, w.patient, "plan", pharmacy_hearings.available(db, w.patient, "plan")) == {corrected}
    homecare_memos.add(db, current["visit_id"], "元のメモを訂正", actor=w.actor)
    stale, = w.read()["items"]
    assert stale["stale"] and not stale["summary"] and "quote" not in stale
    assert not pharmacy_wishes.allowed_facts(db, w.patient, "plan", pharmacy_hearings.available(db, w.patient, "plan"))


def test_unasked_undecided_and_unstated_require_separate_records(db):
    w = World(db)
    w.wish(None, subject="patient", response="unasked")
    w.wish(w.hear("合成の保留"), response="deferred")
    w.wish(w.hear("合成の希望なし"), response="unspecified")
    assert [r["response"] for r in w.read()["items"]] == ["unspecified", "deferred", "unasked"]
    clerk = kit.staff(db, w.actor)["staff_id"]
    with pytest.raises(ValueError, match="pharmacist_required"):
        w.read(who=clerk)
    with pytest.raises(ValueError, match="pharmacist_required"):
        w.save("wish.record", who=clerk, patient=w.patient)
    w.allowed = set()
    with pytest.raises(ValueError, match="project_not_allowed"):
        w.read()


def test_profile_is_the_source_not_permission_to_reuse(db):
    w = World(db)
    ident = w.wish(w.hear("自分で確認したい"))
    assert [entry["wish_id"] for entry in pharmacy_wishes.applicable(db, w.patient, "profile")] == [ident]
    assert not pharmacy_wishes.applicable(db, w.patient, "plan")
    assert not pharmacy_wishes.applicable(db, w.patient, "doctor")
    w.wish(None, ident, response="withdrawn")
    assert not pharmacy_wishes.applicable(db, w.patient, "profile")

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


def test_wish_editor_rechecks_the_original_even_at_the_same_wish_revision(db):
    w = World(db)
    original = w.hear("自分で準備する")
    other = w.hear("家族が準備する", speaker="family", name="合成家族甲")
    ident = w.wish(original, summary="本人の希望", sharing="selected", purposes=["doctor"])
    assert "current" not in w.read(select="1")
    current = w.read(select="1", id=ident, revision=ident)
    assert current["current"]["quote"] == "自分で準備する"
    assert "doctor" in current["current"]["available_purposes"]
    assert [item["fact_id"] for item in current["items"]] == [other]
    homecare_memos.add(db, current["current"]["visit_id"], "元記録を訂正", actor=w.actor)
    changed = w.read(select="1", id=ident, revision=ident)
    retired = changed["current"]
    assert changed["revision"] == ident and retired["stale"] and not retired["summary"]
    assert "quote" not in retired and "available_purposes" not in retired
    assert changed["items"] == current["items"]
    next_id = w.wish(other, ident, sharing="internal", purposes=["plan"])
    withdrawn = w.wish(None, next_id, response="withdrawn")
    for inactive in (ident, next_id, withdrawn):
        with pytest.raises(ValueError, match="version_conflict"):
            w.read(select="1", id=inactive, revision=withdrawn)
    w.allowed = set()
    with pytest.raises(ValueError, match="project_not_allowed"):
        w.read(select="1", id=ident)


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


@pytest.mark.parametrize("action", ["withdraw", "correct"])
def test_reimport_cannot_drop_restrictions_from_a_retired_correction(db, action):
    w = World(db)
    first = w.hear("合成の確認")
    w.wish(first, sharing="internal", purposes=["plan"])
    old, = pharmacy_hearings.available(db, w.patient, "doctor")
    base = {k: old[k] for k in (*pharmacy_hearings.ORIGIN, *pharmacy_hearings.CLASSIFICATION, "start", "end")}
    base.update(speaker="family", speaker_name="合成家族")
    scope = dict(patient=w.patient, visit=old["visit_id"], expected_visit_version=1)

    def put(**extra):
        return w.save("hearing.save", **scope, facts=[dict(base, **extra)])["fact_ids"][0]

    def permitted():
        return pharmacy_wishes.allowed_facts(db, w.patient, "doctor", pharmacy_hearings.available(db, w.patient, "doctor"))

    second = put(supersedes=first, expected_version=1, reason="合成の訂正")
    assert put() == second and not permitted()
    if action == "withdraw":
        w.save("hearing.withdraw", **scope, id=second, expected_version=2, reason="合成の撤回")
    else:
        third = put(supersedes=second, expected_version=2, reason="第二の訂正", speaker_name="合成家族乙")
    with pytest.raises(ValueError, match="version_conflict"):
        put()
    other = {put(speaker_name="別の家族"), put(observed_on="2026-12-09")}
    assert permitted() == other
    if action == "correct":
        put(supersedes=third, expected_version=3, reason="元の話者に戻す")
        assert permitted() == other
    # Simulate an earlier build that stored an independent copy of the retired classification.
    row = dict(db.execute("SELECT * FROM pharmacy_hearing_facts WHERE fact_id=?", (second,)).fetchone())
    del row["fact_id"]
    row.update(identity_key="e" * 64, supersedes=None, version=1, reason="")
    with db:
        db.execute(f"INSERT INTO pharmacy_hearing_facts ({','.join(row)}) VALUES ({','.join('?' for _ in row)})",
                   tuple(row.values()))
    assert permitted() == other


def test_patient_alias_cannot_reopen_a_withdrawn_statement_or_restore_external_sharing(db):
    w = World(db)
    first = w.hear("合成の本人発言")
    w.wish(first, sharing="internal", purposes=["plan"])
    old, = pharmacy_hearings.available(db, w.patient, "doctor")
    base = {k: old[k] for k in (*pharmacy_hearings.ORIGIN, *pharmacy_hearings.CLASSIFICATION, "start", "end")}
    scope = dict(patient=w.patient, visit=old["visit_id"], expected_visit_version=1)

    def put(**extra):
        return w.save("hearing.save", **scope, facts=[dict(base, **extra)])["fact_ids"][0]

    assert put() == first
    with pytest.raises(ValueError, match="version_conflict"):
        put(speaker_name="本人")
    second = put(supersedes=first, expected_version=1, speaker_name="本人", reason="呼び名を訂正")
    assert put(speaker_name="本人") == second
    w.save("hearing.withdraw", **scope, id=second, expected_version=2, reason="合成の撤回")
    for change in ({"speaker_name": "ご本人"}, {"subject_name": "ご本人"}, {"speaker_name": "本人", "subject_name": "本人"}):
        with pytest.raises(ValueError, match="version_conflict"):
            put(**change)
    others = {put(speaker="family", speaker_name=name) for name in ("合成家族甲", "合成家族乙")}
    others.add(put(observed_on="2026-12-09"))
    assert len(others) == 3
    # An independent copy written by an earlier client cannot escape the same restriction.
    row = dict(db.execute("SELECT * FROM pharmacy_hearing_facts WHERE fact_id=?", (first,)).fetchone())
    del row["fact_id"]
    row.update(identity_key="e" * 64, speaker_name="別の呼び名", subject_name="本人")
    db.execute(f"INSERT INTO pharmacy_hearing_facts ({','.join(row)}) VALUES ({','.join('?' for _ in row)})",
               tuple(row.values()))
    available = pharmacy_hearings.available(db, w.patient, "doctor")
    assert pharmacy_wishes.allowed_facts(db, w.patient, "doctor", available) == others

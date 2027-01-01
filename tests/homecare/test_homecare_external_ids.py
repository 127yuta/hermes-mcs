"""外のシステムの患者番号を台帳の患者に結ぶ（#634）— 完全合成、一時台帳。"""
import pytest

import homecare_external_ids as ext
import homecare_testkit
from homecare_store import Conflict


@pytest.fixture
def world(db):
    admin = homecare_testkit.first_staff(db, admin=1)["staff_id"]
    return db, admin


def make_patient(db, actor, name, kana, birth=None):
    values = {"name": name, "kana": kana, "phone": "0"}
    if birth:
        values["birth_date"] = birth
    return homecare_testkit.patient(db, actor, **values)["patient_id"]


def intake(db, actor, number="X-100", source="nsips:本店", name="合成 花子", kana="ゴウセイ ハナコ",
           birth="1950-01-02", payload="f1"):
    return ext.record_intake(db, {"source": source, "external_number": number, "payload_key": payload,
                                  "name": name, "kana": kana, "birth_date": birth}, actor=actor)


def test_same_name_same_birthdate_never_auto_linked(world):
    db, admin = world
    one = make_patient(db, admin, "合成 花子", "ゴウセイ ハナコ", "1950-01-02")
    two = make_patient(db, admin, "合成 花子", "ゴウセイ ハナコ", "1950-01-02")
    row = intake(db, admin)
    cands = ext.candidates(db, row)
    assert {c["patient_id"] for c in cands} == {one, two}
    assert all(c["grade"] == "strong" for c in cands)
    assert all(c["selected"] is False for c in cands)
    # still open, nothing bound: even strong matches wait for the human
    assert row["state"] == "open"
    assert ext.history(db, number="X-100") == []


def test_birthdate_mismatch_excluded(world):
    db, admin = world
    make_patient(db, admin, "合成 花子", "ゴウセイ ハナコ", "1949-12-31")
    row = intake(db, admin, birth="1950-01-02")
    assert ext.candidates(db, row) == []


def test_unknown_patient_birthdate_is_weak_not_excluded(world):
    db, admin = world
    pid = make_patient(db, admin, "合成 花子", "ゴウセイ ハナコ")
    row = intake(db, admin, birth="1950-01-02")
    cands = ext.candidates(db, row)
    assert len(cands) == 1 and cands[0]["patient_id"] == pid
    assert cands[0]["grade"] != "strong"
    assert cands[0]["birth_match"] == "unknown"


def test_link_and_unlink_stay_in_history_and_audit(world):
    db, admin = world
    pid = make_patient(db, admin, "合成 花子", "ゴウセイ ハナコ", "1950-01-02")
    row = intake(db, admin)
    after = ext.confirm(db, row["intake_id"], pid, expected_version=1, actor=admin, reason="電話で確認")
    assert after["state"] == "resolved" and after["resolved_patient_id"] == pid
    result = ext.unlink(db, pid, "nsips:本店", "X-100", actor=admin, reason="結び間違い")
    assert any(one["intake_id"] == row["intake_id"] for one in result["affected_intakes"])
    actions = [one["action"] for one in ext.history(db, number="X-100")]
    assert actions == ["link", "unlink"]
    kinds = [dict(r)["kind"] for r in db.execute(
        "SELECT kind FROM audit_events WHERE kind LIKE 'external%' ORDER BY event_id")]
    assert "external-intake.record" in kinds and "external-id.link" in kinds and "external-id.unlink" in kinds
    # unlink does not re-open nor move the resolved record: the reflection stays put for a human decision
    assert ext._intake(db, row["intake_id"])["state"] == "resolved"


def test_resolved_exactly_once(world):
    db, admin = world
    pid = make_patient(db, admin, "合成 花子", "ゴウセイ ハナコ", "1950-01-02")
    row = intake(db, admin)
    ext.confirm(db, row["intake_id"], pid, expected_version=1, actor=admin)
    with pytest.raises(Conflict):
        ext.confirm(db, row["intake_id"], pid, expected_version=2, actor=admin)
    assert len([one for one in ext.history(db, number="X-100") if one["action"] == "link"]) == 1


def test_confirmed_binding_needs_no_reselection(world):
    db, admin = world
    pid = make_patient(db, admin, "合成 花子", "ゴウセイ ハナコ", "1950-01-02")
    row = intake(db, admin)
    ext.confirm(db, row["intake_id"], pid, expected_version=1, actor=admin)
    again = intake(db, admin, payload="f2")
    assert again["state"] == "resolved" and again["resolved_patient_id"] == pid


def test_unlinked_number_never_rebinds_itself(world):
    db, admin = world
    pid = make_patient(db, admin, "合成 花子", "ゴウセイ ハナコ", "1950-01-02")
    row = intake(db, admin)
    ext.confirm(db, row["intake_id"], pid, expected_version=1, actor=admin)
    ext.unlink(db, pid, "nsips:本店", "X-100", actor=admin, reason="結び間違い")
    again = intake(db, admin, payload="f3")
    assert again["state"] == "open" and again["resolved_patient_id"] is None


def test_same_number_other_shop_is_independent(world):
    db, admin = world
    pid = make_patient(db, admin, "合成 花子", "ゴウセイ ハナコ", "1950-01-02")
    row = intake(db, admin)
    ext.confirm(db, row["intake_id"], pid, expected_version=1, actor=admin)
    other = intake(db, admin, source="nsips:支店", payload="f4")
    assert other["state"] == "open"


def test_number_bound_to_another_patient_conflicts(world):
    db, admin = world
    one = make_patient(db, admin, "合成 花子", "ゴウセイ ハナコ", "1950-01-02")
    two = make_patient(db, admin, "合成 太郎", "ゴウセイ タロウ", "1950-01-02")
    row = intake(db, admin)
    ext.confirm(db, row["intake_id"], one, expected_version=1, actor=admin)
    second = intake(db, admin, payload="f5")
    # the second intake auto-resolved to the first patient; binding the number to another patient conflicts
    with pytest.raises(Conflict):
        ext.confirm(db, second["intake_id"], two, expected_version=1, actor=admin)


def test_resent_file_is_idempotent(world):
    db, admin = world
    row = intake(db, admin)
    again = ext.record_intake(db, {"source": "nsips:本店", "external_number": "X-100", "payload_key": "f1",
                                   "name": "合成 花子"}, actor=admin)
    assert again["intake_id"] == row["intake_id"]
    assert len(ext.pending(db, include_resolved=True)) == 1


def test_double_registration_is_marked(world):
    db, admin = world
    pid = make_patient(db, admin, "合成 花子", "ゴウセイ ハナコ", "1950-01-02")
    first = intake(db, admin, number="X-100")
    ext.confirm(db, first["intake_id"], pid, expected_version=1, actor=admin)
    second = intake(db, admin, number="X-200", payload="f6")
    ext.confirm(db, second["intake_id"], pid, expected_version=1, actor=admin)
    rows = ext.links_of_patient(db, pid)
    assert len(rows) == 2 and all(row["duplicate_in_source"] for row in rows)


def test_version_conflict_keeps_input(world):
    db, admin = world
    pid = make_patient(db, admin, "合成 花子", "ゴウセイ ハナコ", "1950-01-02")
    row = intake(db, admin)
    with pytest.raises(Conflict):
        ext.confirm(db, row["intake_id"], pid, expected_version=9, actor=admin)
    assert ext._intake(db, row["intake_id"])["state"] == "open"


def test_dismiss_never_creates_a_patient(world):
    db, admin = world
    row = intake(db, admin, name="誰もいない", kana="")
    after = ext.dismiss(db, row["intake_id"], expected_version=1, actor=admin, reason="対象外")
    assert after["state"] == "dismissed"
    assert db.execute("SELECT COUNT(*) FROM patients").fetchone()[0] == 0


def test_append_only_history_rejects_update_delete(world):
    db, admin = world
    pid = make_patient(db, admin, "合成 花子", "ゴウセイ ハナコ", "1950-01-02")
    row = intake(db, admin)
    ext.confirm(db, row["intake_id"], pid, expected_version=1, actor=admin)
    import sqlite3
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("UPDATE patient_external_ids SET action='unlink'")
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("DELETE FROM patient_external_ids")


def test_api_write_roundtrip(world):
    """The registered ops reach the same contract through homecare_api.write."""
    import homecare_api
    import homecare_catalog
    registry = homecare_catalog.registry(["pharmacy"])
    db, admin = world

    def write(op, body):
        return homecare_api.write(db, op, {**body, "actor": admin}, registry=registry, allowed=None,
                                  mcs_patients=lambda: [], actor_context={"staff_id": admin})

    pid = make_patient(db, admin, "合成 花子", "ゴウセイ ハナコ", "1950-01-02")
    made = write("external-intake.record", {"values": {"source": "nsips:本店", "external_number": "X-100",
                                                       "payload_key": "w1", "name": "合成 花子",
                                                       "kana": "ゴウセイ ハナコ", "birth_date": "1950-01-02"}})
    intake_id = made["record"]["intake_id"]
    confirmed = write("external-id.confirm", {"intake_id": intake_id, "patient_id": pid, "expected_version": 1})
    assert confirmed["record"]["state"] == "resolved"
    out = write("external-id.unlink", {"patient_id": pid, "source": "nsips:本店", "external_number": "X-100",
                                       "reason": "結び間違い"})
    assert any(one["intake_id"] == intake_id for one in out["record"]["affected_intakes"])

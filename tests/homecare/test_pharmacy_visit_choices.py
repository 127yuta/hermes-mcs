"""訪問で選んだ語の保存、患者と版の境界、既存の報告との独立性を合成台帳で確かめる。"""
import sqlite3

import pytest

import homecare_records
import homecare_store
import homecare_testkit as kit
import homecare_visits
import pharmacy_api
import pharmacy_records_reports as reports


@pytest.fixture
def world(tmp_path):
    db = kit.connect(tmp_path / "homecare.db")
    actor = kit.first_staff(db)["staff_id"]
    pid = kit.patient(db, actor)["patient_id"]

    def visit(day, patient=pid):
        return homecare_visits.create(db, kit.REGISTRY, {
            "patient_id": patient, "kind": "pharmacy.home_visit", "visit_date": f"2026-12-{day:02}",
            "staff_id": actor, "status": "done"}, actor=actor)["visit_id"]

    def write(op, **body):
        return pharmacy_api.write(db, "visit-record." + op, body, actor=actor, registry=kit.REGISTRY)["record"]

    def read(vid):
        return pharmacy_api.read(db, "visit-choices", {"visit": str(vid), "patient": str(pid)}, registry=kit.REGISTRY)

    yield db, actor, pid, visit, write, read
    db.close()


def test_confirmed_selection_is_patient_specific_and_not_report_content(world):
    db, actor, pid, visit, write, read = world
    first, draft, today = visit(1), visit(2), visit(4)
    other = kit.patient(db, actor, name="合成 太郎")["patient_id"]
    foreign = visit(3, other)
    choices = {"support": ["family"], "condition_change": ["unchanged"]}
    values = {"patient_specific": "合成の確認", "support": "家族へ説明"}
    for vid, patient in ((first, pid), (draft, pid), (foreign, other)):
        rec = write("create", values={**values, "visit_id": vid, "patient_id": patient}, choices=choices)
        if vid != draft:
            confirmed = write("confirm", id=rec["record_id"], expected_version=1)
            if vid == first:
                original = confirmed
    assert read(first)["previous"] is None
    assert read(first)["visit_created_at"] == homecare_visits.visit(db, first)["created_at"]
    assert read(first)["choices"] == choices
    assert read(today)["previous"] == {"visit_date": "2026-12-01", "record_id": original["record_id"],
                                        "choices": {"support": ["family"]}}
    with pytest.raises(ValueError, match="not_found"):
        read(foreign)
    with homecare_store.transaction(db):
        report = reports.draft_report_tx(db, kit.REGISTRY, original["record_id"], "physician", actor=actor)
    before = reports.render_report_html(db, report["report_id"])
    write("correct", id=original["record_id"], expected_version=original["version"], reason="合成の訂正",
          values=values, choices={})
    after = reports.render_report_html(db, report["report_id"])
    assert after["digest"] == before["digest"] and not after["source_changed"]
    assert read(today)["previous"]["choices"] == {}


def test_invalid_choices_roll_back_and_legacy_write_preserves_selection(world):
    db, actor, pid, visit, write, read = world
    vid = visit(1)
    values = {"visit_id": vid, "patient_id": pid, "storage": "適切"}
    for bad in (None, {"storage": ["unknown"]}, {"patient_specific": ["proper"]},
                {"storage": [[]]}, {"storage": ["proper", "scattered"]}, {"storage": ["hot_humid", "proper"]},
                {"adherence": ["often", "sometimes"]}):
        with pytest.raises(homecare_records.InvalidFields):
            write("create", values=values, choices=bad)
        assert read(vid)["record_version"] is None
    choices = {"storage": ["proper"]}
    record = write("create", values=values, choices=choices)
    write("update", id=record["record_id"], expected_version=1, values={"storage": "合成の追記"})
    assert read(vid)["choices"] == choices
    with pytest.raises(homecare_store.Conflict):
        write("update", id=record["record_id"], expected_version=1, values={}, choices={})
    with pytest.raises(homecare_records.InvalidFields):
        write("confirm", id=record["record_id"], expected_version=2)
    for sql in ("DELETE FROM pharmacy_visit_record_choices", "UPDATE pharmacy_visit_record_choices SET saved_version=5"):
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(sql)


@pytest.mark.parametrize("edit_draft", [False, True])
def test_previous_only_reuses_lines_still_present_after_edit(world, edit_draft):
    _, _, pid, visit, write, read = world
    first, today = visit(1), visit(2)
    rec = write("create", values={"visit_id": first, "patient_id": pid, "patient_specific": "合成の確認",
                                  "adherence": "指示どおり飲めている", "storage": "適切", "support": "声かけ\n家族へ説明"},
                choices={"adherence": ["as_directed"], "storage": ["proper"], "support": ["reminder", "family"]})
    rid = rec["record_id"]
    edited = {"patient_specific": "合成の確認", "adherence": "飲み忘れが多い", "storage": "不適切", "support": "家族へ説明"}
    if edit_draft:
        rec = write("update", id=rid, expected_version=rec["version"], values=edited)
    confirmed = write("confirm", id=rid, expected_version=rec["version"])
    if not edit_draft:
        write("correct", id=rid, expected_version=confirmed["version"], reason="合成の訂正", values=edited)
    assert read(today)["previous"]["choices"] == {"support": ["family"]}

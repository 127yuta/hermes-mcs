"""#931 D の受入試験: 訪問前の根拠と失敗時の挙動 — 完全合成。

台帳側の責務に絞る。MCS 側の変化・未回答との突合・片側失敗の隔離・共有部屋・閲覧権限失効の
既存検証は tests/views/test_patient_channels.py・tests/views/local_chat_dom/suites/patient_board.js（checkParallelSheetBrief
ほか）にあり、issue #931 の分類記録で対応付ける。"""
import sqlite3

import pytest

import homecare_api
import homecare_catalog
import homecare_records
import homecare_store
import homecare_testkit
import homecare_visits as visits
import pharmacy_previsit as previsit
import pharmacy_prescriptions as prescriptions
import pharmacy_records_reports as records_reports
from rx_testkit import line

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def world(db):
    return db, *homecare_testkit.staff_and_patient(db)


def _confirmed_record(db, actor, pid, day, fields, time="10:00"):
    visit = visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                         "visit_date": day, "start_time": time, "status": "done"}, actor=actor)
    with homecare_store.transaction(db):
        row = records_reports.create_tx(db, {"patient_id": pid, "visit_id": visit["visit_id"], **fields}, actor=actor)
        records_reports.confirm_tx(db, REGISTRY, row["record_id"], expected_version=row["version"], actor=actor)
    return row


def test_a_draft_only_record_never_becomes_the_carryover(world):
    """前回記録が下書きだけのとき、持ち越しは「確定した訪問の記録がまだありません」。
    下書きの文面は1枚に載らず、下書きがあることと記録がないことは同じ扱いにしない。"""
    db, actor, pid = world
    visit = visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                         "visit_date": "2026-01-20", "status": "done"}, actor=actor)
    with homecare_store.transaction(db):
        records_reports.create_tx(db, {"patient_id": pid, "visit_id": visit["visit_id"],
                                       "patient_specific": "下書きの合成の留意点"}, actor=actor)
    carry = previsit.sheet(db, pid)["carryover"]
    assert carry["state"] == "none" and carry["items"] == [] and carry["evidence"] == []
    assert "下書き" not in str(carry)


def test_a_newer_draft_does_not_shadow_the_older_confirmed_record(world):
    """確定済みの記録のあとに下書きができても、持ち越しは確定済みのほうを使う。"""
    db, actor, pid = world
    confirmed = _confirmed_record(db, actor, pid, "2026-01-10", {"patient_specific": "確定済みの合成の留意点"})
    visit = visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                         "visit_date": "2026-01-20", "status": "done"}, actor=actor)
    with homecare_store.transaction(db):
        records_reports.create_tx(db, {"patient_id": pid, "visit_id": visit["visit_id"],
                                       "patient_specific": "新しい下書きの文面"}, actor=actor)
    carry = previsit.sheet(db, pid)["carryover"]
    assert carry["state"] == "ok"
    assert carry["evidence"][0]["record_id"] == confirmed["record_id"]
    assert [item["text"] for item in carry["items"]] == ["確定済みの合成の留意点"]


def test_unreadable_older_draft_still_fails_the_sheet_and_only_omits_affected_pages(world):
    db, actor, pid = world
    _confirmed_record(db, actor, pid, "2026-01-20", {"patient_specific": "合成の留意点"})
    visit = visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                         "visit_date": "2026-01-10", "status": "done"}, actor=actor)
    with homecare_store.transaction(db):
        draft = records_reports.create_tx(db, {"patient_id": pid, "visit_id": visit["visit_id"]}, actor=actor)
    params = {"patient": str(pid)}

    def register():
        return homecare_api.read(db, "patient", {**params, "register": "1"}, registry=REGISTRY)["register"]

    before = set(register())
    # 持ち越し欄には使わない列でも、読めない TEXT を見逃さない。
    db.execute("UPDATE pharmacy_visit_records SET contact_team=CAST(X'FF' AS TEXT) WHERE record_id=?",
               (draft["record_id"],))
    with pytest.raises(sqlite3.OperationalError):
        homecare_api.read(db, "pharmacy/previsit-sheet", params, registry=REGISTRY)
    after = set(register())
    assert before - after == {"pharmacy/previsit-sheet", "pharmacy/visit-records"}
    assert {"visits", "pharmacy/care-plans"} <= after


def test_confirmation_requires_content_so_a_bare_confirmed_record_cannot_exist(world):
    """「確定したが持ち越しが空」の誤解を生む経路はない: 確定には患者への留意点が必須で、
    空のまま確定は入力の不足として拒否される。持ち越しの状態は none(未確定) と ok の区別だけが実際に現れる。"""
    db, actor, pid = world
    visit = visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                         "visit_date": "2026-01-10", "status": "done"}, actor=actor)
    with pytest.raises(homecare_records.InvalidFields) as refused:
        with homecare_store.transaction(db):
            row = records_reports.create_tx(db, {"patient_id": pid, "visit_id": visit["visit_id"]}, actor=actor)
            records_reports.confirm_tx(db, REGISTRY, row["record_id"], expected_version=row["version"], actor=actor)
    assert refused.value.fields == ["patient_specific"]
    carry = previsit.sheet(db, pid)["carryover"]
    assert carry["state"] == "none", "the refused confirmation left no record the sheet would use"


def test_carryover_never_crosses_into_another_patient(world):
    """台帳側の持ち越しは患者で絞られる。ほかの患者の確定記録は混ざらない。"""
    db, actor, pid = world
    other = homecare_records.create(db, "patient", {"name": "合成 他人", "phone": "0"}, actor=actor, registry=REGISTRY)["patient_id"]
    _confirmed_record(db, actor, other, "2026-01-10", {"patient_specific": "他人の合成の留意点"})
    carry = previsit.sheet(db, pid)["carryover"]
    assert carry["state"] == "none" and carry["items"] == []


def test_diff_evidence_pins_versions_so_a_corrected_record_is_reread(world):
    """根拠のピン留め: 証拠は処方 id と版を持ち、表示後に変わった記録は画面側で読み直しになる。
    （画面側の読み直しは checkParallelSheetBrief 系の DOM 検査が固定。ここでは根拠の形を固定する）"""
    db, actor, pid = world
    with homecare_store.transaction(db):
        prescriptions.create_tx(db, {"patient_id": pid, "issued_on": "2026-01-01", "institution": "合成病院",
                                     "prescription_kind": "regular",
                                     "lines": [line("合成薬A", days=14)]}, actor=actor)
        second = prescriptions.create_tx(db, {"patient_id": pid, "issued_on": "2026-01-15", "institution": "合成病院",
                                              "prescription_kind": "regular",
                                              "lines": [line("合成薬A", days=14)]}, actor=actor)
    sheet = previsit.sheet(db, pid)
    for source in sheet["prescription_diff"]["evidence"]:
        assert source["prescription_id"] and isinstance(source["version"], int) and source["version"] >= 1
    current = sheet["prescription_diff"]["evidence"][0]
    assert current["prescription_id"] == second["prescription_id"]
    updated = prescriptions.update(db, second["prescription_id"],
                                   {"lines": [line("合成薬B", days=7)], "prep_groups": [], "mixes": []},
                                   expected_version=second["version"], actor=actor)
    assert updated["version"] != current["version"], "a corrected prescription no longer matches the pinned evidence"

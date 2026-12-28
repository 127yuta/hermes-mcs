"""#1346: 体制基準に関わる年間実績の集計と基準並列表示 — 完全合成。"""
from __future__ import annotations

from contextlib import closing

import pytest

import homecare_catalog
import homecare_facilities as facilities
import homecare_meetings as meetings
import homecare_records as records
import homecare_store
import homecare_testkit as kit
import homecare_visits as visits
import pharmacy_api
import pharmacy_facility_standards as standards
import pharmacy_records_reports as records_reports
import pharmacy_requirements as requirements
import pharmacy_statistics

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def world(db):
    actor = records.create(db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]},
                           actor=None, registry=REGISTRY)["staff_id"]
    p_home = records.create(db, "patient", {"name": "合成 個人宅", "phone": "0", "address": "合成市1-1"},
                            actor=actor, registry=REGISTRY)["patient_id"]
    p_fac = records.create(db, "patient", {"name": "合成 施設入居", "phone": "0", "address": "合成市2-2"},
                           actor=actor, registry=REGISTRY)["patient_id"]
    fac = facilities.create_facility(db, {"name": "合成ホーム"}, actor=actor)["facility_id"]
    facilities.start_residency(db, {"patient_id": p_fac, "facility_id": fac, "started_on": "2026-01-01"}, actor=actor)
    return db, actor, p_home, p_fac


def _visit(db, actor, pid, day, kind="pharmacy.home_visit", *, status="done"):
    row = visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "visit_date": day, "kind": kind}, actor=actor)
    if status != "planned":
        visits.update(db, REGISTRY, row["visit_id"], {"status": status}, expected_version=row["version"], actor=actor)
    return row["visit_id"]


def test_annual_counts_exclusions_same_day_and_untracked_items(world):
    db, actor, p_home, p_fac = world
    # 対象期間: 2026-04-01 〜 2027-03-31（12か月）
    # 境界外（除外）
    _visit(db, actor, p_home, "2026-03-31")
    _visit(db, actor, p_home, "2027-04-01")
    # 境界内: 個人宅2日（うち1日は同日2回）+ 施設1回
    v1 = _visit(db, actor, p_home, "2026-04-01")
    _visit(db, actor, p_home, "2026-04-01", "pharmacy.emergency_visit")  # 同日2回目
    _visit(db, actor, p_home, "2027-03-31")
    _visit(db, actor, p_fac, "2026-06-15")
    # 除外対象: 中止・予定・配薬のみ・集金用件
    _visit(db, actor, p_home, "2026-05-01", status="cancelled")
    _visit(db, actor, p_home, "2026-05-02", status="planned")
    _visit(db, actor, p_home, "2026-05-03", kind="pharmacy.delivery")
    _visit(db, actor, p_home, "2026-05-04", kind="pharmacy.task.collection")

    # 報告書（確定＋提供済み1件、下書き1件は除外）
    with homecare_store.transaction(db):
        rec = records_reports.create_tx(db, {"visit_id": v1, "patient_id": p_home, "guidance": "合成指導"}, actor=actor)
        db.execute("UPDATE pharmacy_visit_records SET status='confirmed' WHERE record_id=?", (rec["record_id"],))
        rep1 = records_reports.draft_report_tx(db, REGISTRY, rec["record_id"], "physician", recipient="合成医師", actor=actor)
        db.execute("UPDATE pharmacy_reports SET status='confirmed', provided_on='2026-04-02' WHERE report_id=?", (rep1["report_id"],))
        records_reports.draft_report_tx(db, REGISTRY, rec["record_id"], "caremanager", recipient="合成CM", actor=actor)
        # 地域包括ケア会議（期間内2件、期間外1件）
        meetings.create_tx(db, REGISTRY, p_home, {"meeting_date": "2026-06-10", "kind": "core.care_team_meeting",
                                                  "staff_ids": [actor]}, actor=actor)
        meetings.create_tx(db, REGISTRY, p_home, {"meeting_date": "2026-09-10", "kind": "core.discharge_conference",
                                                  "staff_ids": [actor]}, actor=actor)
        meetings.create_tx(db, REGISTRY, p_home, {"meeting_date": "2026-03-01", "kind": "core.care_team_meeting",
                                                  "staff_ids": [actor]}, actor=actor)

    result = standards.evaluate(db, end_date="2027-03-31")
    assert result["period"] == {"start": "2026-04-01", "end": "2027-03-31"}
    assert result["visit_summary"]["total_visits"] == 4
    assert result["visit_summary"]["total_patient_days"] == 3
    assert result["visit_summary"]["same_day_duplicate_visits"] == 1
    assert result["visit_summary"]["single_building_visits"] == 3  # 個人宅3回（施設1回除外）

    by_key = {(i["group"], i["code"]): i for i in result["items"]}
    # 加算1: 2026-06-01以降なので基準48回、実績4回、差-44
    s1 = by_key[("homecare_system_1", "homecare_visits")]
    assert s1["counted"] == 4 and s1["threshold"] == 48 and s1["difference"] == -44
    assert "同日2回以上の重複訪問が1件" in s1["same_day_note"]

    # 加算2: 個人宅3回 / 全体4回 = 75.0%
    s2 = by_key[("homecare_system_2", "single_building_240")]
    assert s2["counted"] == 3 and s2["ratio_percent"] == 75.0 and s2["min_ratio_percent"] == 20.0

    # 地域連携薬局: 会議2回、報告1回
    regional = by_key[("regional_cooperation", "regional_meetings")]
    assert regional["counted"] == 2
    assert "出席0件、出欠未定2件" in regional["record_kind_label"]
    assert by_key[("regional_cooperation", "reports_and_contacts")]["counted"] == 1

    # 未記録項目は0回にせず「台帳に記録がありません」
    for code in ("narcotic_guidance", "sterile_prep", "pediatric_guidance"):
        item = by_key[("homecare_system_2", code)]
        assert item["counted"] is None and item["difference"] is None
        assert item["status"] == "not_recorded" and item["status_label"] == "台帳に記録がありません"
    inter = by_key[("regional_cooperation", "inter_pharmacy_supply")]
    assert inter["counted"] is None and inter["status_label"] == "台帳に記録がありません"

    # 算定・届出可否を断定しない、職員別集計を含まない、レセコン差注記あり
    text = str(result)
    assert "満たしています" not in text and "届出できます" not in text
    assert "staff_id" not in result and "per_staff" not in result
    assert "目安" in result["note"] and "レセコン" in result["note"]


def test_meetings_count_once_with_a_registered_pharmacist_and_separate_unknown_attendance(world):
    db, actor, pid, _ = world
    colleague = kit.staff(db, actor, "合成 薬剤師2", ("pharmacy.pharmacist",))["staff_id"]
    other = kit.staff(db, actor)["staff_id"]

    def add(staff, attendance, *, day="2026-04-01", kind="core.care_team_meeting"):
        meetings.create_tx(db, REGISTRY, pid, {"kind": kind, "meeting_date": day,
                                               "staff_ids": staff, "attendance": attendance}, actor=actor)

    with homecare_store.transaction(db):
        add([actor, colleague, other], "attend")
        add([actor], "", kind="core.discharge_conference")  # 同じ日の別会議
        add([colleague], "attend", day="2027-03-31")
        add([actor], "absent")
        add([actor], "absent_with_reply")
        add([other], "attend")
        add([other], "")
        add([], "attend")
        add([actor], "attend", kind="core.death_conference")
        add([actor], "attend", day="2027-04-01")
    # 退職後も出席者欄と資格の登録は残る。
    records.update(db, "staff", colleague, {"active": False}, expected_version=1, actor=actor, registry=REGISTRY)
    queries = []
    db.set_trace_callback(queries.append)
    try:
        result = pharmacy_api.read(db, "facility-standards", {"end": "2027-03-31"}, registry=REGISTRY)["standards"]
    finally:
        db.set_trace_callback(None)
    assert sum("patient_meeting_staff" in sql.lower() for sql in queries) == 1
    assert sum("staff_qualifications" in sql.lower() for sql in queries) == 1
    item = next(i for i in result["items"] if i["code"] == "regional_meetings")
    assert (item["counted"], item["threshold"], item["difference"]) == (3, 3, 0)
    assert "出席2件、出欠未定1件" in item["record_kind_label"]
    assert "現在の登録" in item["label"] and "出欠未定を含む" in item["label"]
    assert "会議当時の資格は未確認" in item["note"]
    # 月報の比較には、期間ごとの件数を含まない共通の項目名を使う。
    earlier = standards.evaluate(db, end_date="2026-03-31")
    previous = next(i for i in earlier["items"] if i["code"] == "regional_meetings")
    assert previous["counted"] == 0 and previous["label"] == item["label"]


@pytest.mark.parametrize("before", [True, False])
def test_old_ledger_distinguishes_missing_meeting_table_from_unrecorded_attendance(tmp_path, before):
    core = kit.through(REGISTRY.modules[0], "patient_meetings", tmp_path / "core", before=before)
    with closing(homecare_store.connect(tmp_path / "old.db", [core])) as db:
        if not before:
            actor = kit.first_staff(db)["staff_id"]
            pid = kit.old_row(db, "patients", name="合成 患者")
            mid = kit.old_row(db, "patient_meetings", patient_id=pid, kind="core.discharge_conference",
                              meeting_date="2026-04-01")
            db.execute("INSERT INTO patient_meeting_staff(meeting_id,staff_id) VALUES(?,?)", (mid, actor))
        result = standards.evaluate(db, end_date="2026-12-31")
        item = next(i for i in result["items"] if i["code"] == "regional_meetings")
        if before:
            assert item["status"] == "not_recorded" and item["counted"] is None and item["difference"] is None
        else:
            assert item["counted"] == 1 and "出席0件、出欠未定1件" in item["record_kind_label"]


def test_past_fiscal_year_uses_historical_effective_definition(world):
    db, actor, p_home, _ = world
    _visit(db, actor, p_home, "2025-10-10")
    past = standards.evaluate(db, end_date="2026-03-31")
    by_key = {(i["group"], i["code"]): i for i in past["items"]}
    # 2026-06-01 より前は旧定義（加算1: 24回）が選ばれ、2026-06-01施行の加算2項目は出ない
    assert by_key[("homecare_system_1", "homecare_visits")]["threshold"] == 24
    assert ("homecare_system_2", "single_building_240") not in by_key


def test_confirmed_same_building_excludes_patient_from_single_building_tally(world):
    db, actor, p_home, _ = world
    p_other = records.create(db, "patient", {"name": "合成 同棟", "phone": "0", "address": "合成市1-1 202号室"},
                             actor=actor, registry=REGISTRY)["patient_id"]
    with homecare_store.transaction(db):
        requirements.confirm_building_tx(db, p_home, p_other, True, "同一棟確認", actor=actor)
    _visit(db, actor, p_home, "2026-07-01")
    res = pharmacy_api.read(db, "facility-standards", {"end": "2026-12-31"}, registry=REGISTRY)["standards"]
    assert res["visit_summary"]["total_visits"] == 1
    assert res["visit_summary"]["single_building_visits"] == 0
    # statistics 寄与口からも同じ結果が返る
    assert pharmacy_statistics.facility_standards(db, end_date="2026-12-31")["visit_summary"]["total_visits"] == 1

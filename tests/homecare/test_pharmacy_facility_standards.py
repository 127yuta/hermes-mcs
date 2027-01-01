"""#1346: 体制基準に関わる年間実績の集計と基準並列表示 — 完全合成。"""
from __future__ import annotations

from contextlib import closing
from datetime import date
import sqlite3

import pytest

import homecare_catalog
import homecare_facilities as facilities
import homecare_meetings as meetings
import homecare_records as records
import homecare_store
import homecare_testkit as kit
import homecare_visits as visits
import office_report
import pharmacy_api
import pharmacy_facility_standards as standards
import pharmacy_records_reports as records_reports
import pharmacy_requirements as requirements
import pharmacy_statistics
import pharmacy_visit_report as visit_report
import test_pharmacy_visit_report as report_tests

REGISTRY = homecare_catalog.registry(["pharmacy"])
report_world = report_tests.world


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


def test_annual_counts_exclusions_same_day_and_untracked_items(world, monkeypatch):
    monkeypatch.setattr(visits, "site_today", lambda: "2027-04-01")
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
        rec = records_reports.create_tx(db, {"visit_id": v1, "patient_id": p_home, "guidance": "合成指導",
                                            "patient_specific": "合成所見"}, actor=actor)
        records_reports.confirm_tx(db, REGISTRY, rec["record_id"], expected_version=rec["version"], actor=actor)
        rep1 = records_reports.draft_report_tx(db, REGISTRY, rec["record_id"], "physician", recipient="合成医師", actor=actor)
        confirmed = records_reports.confirm_report_tx(db, REGISTRY, rep1["report_id"], expected_version=rep1["version"],
                                                      actor=actor)
        records_reports.record_provided_tx(db, rep1["report_id"], {"provided_method": "hand", "provided_on": "2026-04-02"},
                                           expected_version=confirmed["version"], actor=actor)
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
    # 施設登録がある場合もない場合も、算定区分は台帳だけでは分からない。
    assert result["visit_summary"]["single_building_visits"] is None

    by_key = {(i["group"], i["code"]): i for i in result["items"]}
    # 期間の途中で改定。終了日時点の基準を示すが、訪問記録と算定回数は比較しない。
    s1 = by_key[("homecare_system_1", "homecare_visits")]
    assert s1["counted"] == 4 and s1["threshold"] == 48 and s1["difference"] is None
    assert "同日2件目以降が1件" in s1["same_day_note"]
    s2 = by_key[("homecare_system_2", "single_building_240")]
    assert s2["status"] == "unverified" and s2["counted"] is None and s2["min_ratio_percent"] == 20
    assert all(i["difference"] is i["ratio_difference"] is i["ratio_percent"] is None for i in result["items"])

    # 2件の会議はいずれも出欠未定。出席記録と分け、施行前の基準とは比べない。
    regional = by_key[("regional_cooperation", "regional_meetings")]
    assert regional["counted"] == 0 and regional["threshold"] is None
    assert regional["reference_status"] == "not_effective"
    facts = {row["code"]: row["counted"] for row in result["ledger_rows"]}
    assert facts == {"homecare_visits": 4, "online": 0, "same_day": 1, "reports_and_contacts": 1,
                     "regional_meetings": 0, "attendance_unknown": 2}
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
    assert (item["counted"], item["threshold"], item["difference"]) == (2, None, None)
    assert next(r for r in result["ledger_rows"] if r["code"] == "attendance_unknown")["counted"] == 1
    after = standards.evaluate(db, end_date="2027-05-20")
    effective = next(i for i in after["items"] if i["code"] == "regional_meetings")
    assert "会議当時の資格は未確認" in effective["note"] and effective["threshold"] == 3
    # 月報の比較には、期間ごとの件数を含まない共通の項目名を使う。
    earlier = standards.evaluate(db, end_date="2026-03-31")
    previous = next(i for i in earlier["items"] if i["code"] == "regional_meetings")
    assert previous["counted"] == 0 and previous["label"] == item["label"]
    assert [r["label"] for r in earlier["ledger_rows"]] == [r["label"] for r in result["ledger_rows"]]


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
        assert item["status"] == "not_recorded" and item["counted"] is None and item["difference"] is None
        unknown = next(r for r in result["ledger_rows"] if r["code"] == "attendance_unknown")
        assert unknown["counted"] == (None if before else 1)
        report = office_report.Report((date(2026, 12, 1), date(2026, 12, 31)), "", 0)
        pharmacy_statistics.facility_standards_report(report, db)
        unread = next(iter(report.unavailable.values()))
        assert item["record_kind_label"] in unread
        assert (unknown["label"] in unread) == before


def test_past_fiscal_year_uses_historical_effective_definition(world):
    db, actor, p_home, _ = world
    _visit(db, actor, p_home, "2025-10-10")
    past = standards.evaluate(db, end_date="2026-03-31")
    by_key = {(i["group"], i["code"]): i for i in past["items"]}
    # 2026-06-01 より前は旧定義（加算1: 24回）が選ばれ、2026-06-01施行の加算2項目は出ない
    assert by_key[("homecare_system_1", "homecare_visits")]["threshold"] == 24
    assert ("homecare_system_2", "single_building_240") not in by_key


def test_even_a_confirmed_shared_building_cannot_establish_the_claim_category(world):
    db, actor, p_home, _ = world
    p_other = records.create(db, "patient", {"name": "合成 同棟", "phone": "0", "address": "合成市1-1 202号室"},
                             actor=actor, registry=REGISTRY)["patient_id"]
    with homecare_store.transaction(db):
        requirements.confirm_building_tx(db, p_home, p_other, True, "同一棟確認", actor=actor)
    _visit(db, actor, p_home, "2026-07-01")
    res = pharmacy_api.read(db, "facility-standards", {"end": "2026-12-31"}, registry=REGISTRY)["standards"]
    assert res["visit_summary"]["total_visits"] == 1
    assert res["visit_summary"]["single_building_visits"] is None
    assert all(i["counted"] is None for i in res["items"] if i["record_kind"] == "single_building_visits")
    # statistics 寄与口からも同じ結果が返る
    assert pharmacy_statistics.facility_standards(db, end_date="2026-12-31")["visit_summary"]["total_visits"] == 1


@pytest.mark.parametrize(("end", "threshold", "source", "has_second"), [
    ("2024-05-31", None, "未確認", False),
    ("2024-06-01", 24, "告示第59号", False),
    ("2026-05-31", 24, "告示第59号", False),
    ("2026-06-01", 48, "告示第71号", True),
])
def test_only_confirmed_dates_show_a_reference(db, end, threshold, source, has_second):
    result = standards.evaluate(db, end_date=end)
    first = result["items"][0]
    assert first["threshold"] == threshold and source in first["source"]
    assert first["reference_status"] == ("unverified" if threshold is None else "verified")
    assert first["threshold_operator"] == (None if threshold is None else ">=")
    assert any(i["group"] == "homecare_system_2" for i in result["items"]) == has_second
    assert all(i.since <= end for i in standards.applicable_criteria(end))
    assert all(i["threshold"] is None for i in result["items"] if i["group"] == "regional_cooperation")


def test_reference_operators_are_not_rounded_visits_or_a_filing_decision(db):
    result = standards.evaluate(db, end_date="2026-06-01")
    rules = {i["code"]: i for i in result["items"] if i["group"] == "homecare_system_2"}
    for amount, ratio in ((240, 20), (480, 10)):
        rule = rules[f"single_building_{amount}"]
        assert (rule["threshold"], rule["threshold_operator"], rule["unit"]) == (amount, ">=", "回")
        assert (rule["min_ratio_percent"], rule["ratio_operator"]) == (ratio, ">")
        assert "直近1年間" in rule["reference_period"] and "第95" in rule["source"]
        assert rule["counted"] is rule["difference"] is rule["ratio_percent"] is rule["ratio_difference"] is None
    assert "明記がなく" in rules["single_building_240"]["reference_period"]
    assert "前年5月1日〜当年4月末" in rules["single_building_480"]["reference_period"]
    for code, n in [("narcotic_guidance", 10), ("sterile_prep", 1), ("pediatric_guidance", 6)]:
        item = rules[code]
        assert item["threshold"] == n and item["threshold_operator"] == ">="
        assert item["ratio_operator"] is item["min_ratio_percent"] is item["counted"] is None


def test_regional_numbers_do_not_apply_early(db):
    for end in ("2027-05-19", "2027-05-20"):
        group = next(g for g in standards.evaluate(db, end_date=end)["groups"] if g["group"] == "regional_cooperation")
        assert group["planned_effective_on"] == "2027-05-20"
        assert "医薬発1030" in group["source"]
        if end == "2027-05-19":
            assert group["reference_status"] == "not_effective" and group["since"] is None
            assert all(item["threshold"] is None for item in group["items"])
        else:
            assert group["reference_status"] == "verified" and group["since"] == end
            assert {item["code"]: item["threshold"] for item in group["items"]} == {
                "regional_meetings": 3, "reports_and_contacts": 60, "regional_homecare_visits": 48,
                "inter_pharmacy_supply": 24}
            assert all(item["reference_period"] == "年間" and item["difference"] is None for item in group["items"])


def test_online_is_a_ledger_record_and_the_report_compares_only_like_units(world):
    db, actor, pid, _ = world
    _visit(db, actor, pid, "2026-06-01", "pharmacy.online")
    _visit(db, actor, pid, "2026-06-02")
    single = standards.evaluate(db, start_date="2026-06-01", end_date="2026-06-01")
    assert single["visit_summary"]["online_visits"] == single["visit_summary"]["total_visits"] == 1
    assert all(i["difference"] is None for i in single["items"])
    report = office_report.Report((date(2026, 6, 2), date(2026, 6, 2)), "", 0)
    pharmacy_statistics.facility_standards_report(report, db)
    assert len(report.sections) == 1
    title, rows = next(iter(report.sections.items()))
    assert title == "体制基準に関わる年間実績（12か月目安）"  # 共有のお気に入りのキー
    assert rows[0][1:] == (2, "件") and rows[1][1:] == (1, "件")
    assert not any("基準" in label or "割合" in label for label, _, _ in rows)
    scoped = office_report.Report((report.start, report.end), "patient", pid)
    pharmacy_statistics.facility_standards_report(scoped, db)
    assert scoped.sections == {}


def test_calendar_boundaries_and_incomplete_periods(db):
    assert standards.default_period("2024-02-29") == ("2023-03-01", "2024-02-29")
    assert standards.default_period("2026-04-30") == ("2025-05-01", "2026-04-30")
    for start, end in [(None, "0001-01-01"), (None, "2026-02-29"), ("2027-01-01", "2026-12-31")]:
        with pytest.raises(records.InvalidFields):
            standards.evaluate(db, start_date=start, end_date=end)


def test_reports_count_each_visit_report_once_on_its_first_uncancelled_provision(report_world):
    db, actor = report_world.db, report_world.pharmacist
    visit = report_world.visit("2026-05-01")
    report_world.record(visit)
    draft = report_world.generate(report_world.open(visit))
    doc = report_world.confirm(draft)["document_id"]

    def provide(doc, day, reverses=None):
        return db.execute(
            "INSERT INTO document_provisions(document_id,confirmed_version,method,provided_on,actor,created_at,reverses) "
            "VALUES(?,1,'hand',?,?,1,?)", (doc, day, actor, reverses)).lastrowid

    def count(start="2026-05-01", end="2026-05-31"):
        result = standards.evaluate(db, start_date=start, end_date=end)
        return next(r["counted"] for r in result["ledger_rows"] if r["code"] == "reports_and_contacts")

    with homecare_store.transaction(db):
        plan = kit.old_row(db, "documents", patient_id=report_world.pid, kind="pharmacy.care_plan", schema_version=1,
                           visit_id=visit["visit_id"], recipient_organization_id=report_world.physician,
                           recipient_relation="physician", status="confirmed", confirmed_version=1, created_by=actor)
        db.execute("INSERT INTO document_versions(document_id,confirmed_version,schema_version,values_json,"
                   "header_json,digest,draft_version,confirmed_by,confirmed_at) VALUES(?,1,1,'{}','{}',?,1,?,1)",
                   (plan, "a" * 64, actor))
        provide(plan, "2026-05-01")
        assert [r[0] for r in db.execute(f"SELECT document_id FROM {visit_report.report_rows(db)}")] == [doc]
        # 既存の訪問前の提供日は、最初の有効な提供日を隠さない。
        provide(doc, "2026-04-30")
        assert count("2026-04-01", "2026-04-30") == 0
        first = provide(doc, "2026-05-01")
        last = provide(doc, "2026-05-31")
        provide(doc, "2026-06-01")
        assert count() == 1
        assert count("2026-06-01", "2026-06-30") == 0
        provide(doc, "2026-05-01", first)
        assert count() == 1
        provide(doc, "2026-05-31", last)
        assert count() == 0
        assert count("2026-06-01", "2026-06-30") == 1


@pytest.mark.parametrize("end", ["2024-05-31", "2026-05-31", "2026-12-28", "2027-05-20"])
def test_legacy_statistics_keep_automatic_units_and_inclusive_suffixes_off_unknown_and_strict_values(db, end):
    def read(**params):
        return pharmacy_api.read(db, "facility-standards", {"end": end, **params}, registry=REGISTRY)["standards"]

    original = standards.evaluate(db, end_date=end)
    current = read(layout="separate")
    legacy = read()
    assert current == original
    assert legacy["items"] == current["items"] and legacy["ledger_rows"] == current["ledger_rows"]
    assert legacy["period"] == current["period"]
    # 旧画面は基準に必ず「以上」、件数に必ず「回」を付ける。割合の条件は項目名で伝える。
    shown = {row["code"]: row for group in legacy["groups"] for row in group["items"]}
    assert set(shown) == {i["code"] for i in current["items"] if i["reference_status"] == "verified"}
    assert all(i["threshold"] is not None and i["min_ratio_percent"] is None for i in shown.values())
    assert all(i["counted"] is not None or i["status"] == "not_recorded" and i["status_label"] for i in shown.values())
    if end < "2024-06-01":
        assert not shown and "未確認" in legacy["note"]
    if end < "2027-05-20":
        assert "施行前" in legacy["note"] and "提供済みの訪問報告書は0通" in legacy["note"]
    if end >= "2026-06-01":
        for amount, ratio in [(240, 20), (480, 10)]:
            old = shown[f"single_building_{amount}"]
            assert f"{ratio}%超" in old["label"] and old["threshold"] == amount
            assert old["status"] == "not_recorded" and "未確認" in old["status_label"]


@pytest.mark.parametrize("generation", ["notification_system_notice", "documents", "document_versions"])
def test_legacy_report_is_visible_across_the_two_document_migrations(tmp_path, generation):
    core = kit.through(REGISTRY.modules[0], generation, tmp_path / "core")
    pharmacy = kit.through(REGISTRY.modules[1], "visit_records_reports", tmp_path / "pharmacy")
    with closing(homecare_store.connect(tmp_path / "old.db", [core, pharmacy])) as db:
        actor = kit.first_staff(db)["staff_id"]
        patient = kit.old_row(db, "patients", name="合成患者")
        visit = kit.old_row(db, "visits", staff_id=actor, patient_id=patient, visit_date="2026-12-01",
                            kind="pharmacy.home_visit", status="done")
        homecare_store.audit(db, actor, "visit.create", visit, None, {"patient_id": patient, "visit_date": "2026-12-01"})
        record = kit.old_row(db, "pharmacy_visit_records", patient_id=patient, visit_id=visit, status="confirmed",
                             confirmed_by=actor, confirmed_at=1)
        report = kit.old_row(db, "pharmacy_reports", record_id=record, patient_id=patient, recipient_kind="physician",
                             status="confirmed", snapshot_json="{}", provided_on="2026-12-02", created_by=actor)
        # 確定時の訪問日をまだ復元できない報告は、提供日が記録されていても集計しない。
        unknown = standards.evaluate(db, end_date="2026-12-28")
        assert next(r["counted"] for r in unknown["ledger_rows"] if r["code"] == "reports_and_contacts") == 0
        homecare_store.audit(db, actor, "report.confirm", report, {"status": "draft"}, {"status": "confirmed"})
        for search in (False, True):
            items = db.execute(f"SELECT report_id FROM {visit_report.report_rows(db, search=search)}").fetchall()
            assert [item[0] for item in items] == [report]
        result = standards.evaluate(db, end_date="2026-12-28")
        assert next(r["counted"] for r in result["ledger_rows"] if r["code"] == "reports_and_contacts") == 1


def test_missing_confirmed_document_tables_do_not_make_an_upgraded_ledger_look_old(tmp_path):
    core = kit.through(REGISTRY.modules[0], "document_versions", tmp_path / "core")
    pharmacy = kit.through(REGISTRY.modules[1], "visit_records_reports", tmp_path / "pharmacy")
    with closing(homecare_store.connect(tmp_path / "broken.db", [core, pharmacy])) as db:
        db.execute("DROP TABLE document_provisions")
        db.execute("DROP TABLE document_versions")
        for search in (False, True):
            with pytest.raises(sqlite3.OperationalError, match="no such table"):
                db.execute(f"SELECT * FROM {visit_report.report_rows(db, search=search)}").fetchall()
        with pytest.raises(sqlite3.OperationalError, match="no such table"):
            standards.evaluate(db, end_date="2026-12-28")

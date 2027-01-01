"""Dated office statistics: parser contract, aggregate correctness on a synthetic scene, cooperation stubs.

Synthetic only — a real ledger and its published snapshot, never any live data."""
from datetime import date, datetime
import json
import sqlite3
from types import SimpleNamespace

import pytest

import ledger
import mcs_view
import office_report
import office_report_homecare
import stats_contract


def ts(day, hour=0, minute=0):
    return stats_contract.parse_timestamp(day) + hour * 3600 + minute * 60


def test_options_parser():
    period, earlier, kind, value = office_report.options("start=2026-12-01&end=2026-12-07")
    assert str(period[0]) == "2026-12-01" and str(period[1]) == "2026-12-07"
    assert str(earlier[0]) == "2026-11-24" and str(earlier[1]) == "2026-11-30"
    assert (kind, value) == ("", 0)
    # Month comparison shifts whole months and clamps the day; a month-end selection stays month-end.
    period, earlier, _, _ = office_report.options("start=2026-03-01&end=2026-03-31&compare=month")
    assert str(earlier[0]) == "2026-02-01" and str(earlier[1]) == "2026-02-28"
    period, earlier, _, _ = office_report.options("start=2024-02-01&end=2024-02-29&compare=year")
    assert str(earlier[1]) == "2023-02-28"
    period, earlier, _, _ = office_report.options("start=2026-12-08&end=2026-12-14&compare=week")
    assert str(earlier[0]) == "2026-12-01" and str(earlier[1]) == "2026-12-07"
    _, _, kind, value = office_report.options("start=2026-12-01&end=2026-12-07&filter=patient&value=3")
    assert (kind, value) == ("patient", 3)
    # The single-date shape rejects ISO week dates, incomplete dates, inverted or year-plus ranges.
    for query in ("start=2026-W50-1&end=2026-12-07", "start=2026-12-1&end=2026-12-07",
                  "start=2026-12-07&end=2026-12-01", "start=2025-12-01&end=2026-12-07",
                  "start=2026-12-01", "start=2026-12-01&end=2026-12-07&filter=patient",
                  "start=2026-12-01&end=2026-12-07&compare=daily", "start=2026-12-01&end=2026-12-07&extra=1"):
        with pytest.raises(ValueError):
            office_report.options(query)


def build_scene(root, *, modules=None):
    import homecare_catalog
    import homecare_store
    import self_identity

    live = root / "ledger.db"
    store = ledger.Ledger(str(live))
    with store.db:
        store.db.execute("INSERT INTO patients(project_id,patient_name,fetch_state) VALUES(1,'合成 花子','complete'),(2,'合成 次郎','complete')")
        messages = [
            (100, 1, None, 7, "看護師", "A病院", "2026-12-01", 9, 0, 0),
            (101, 1, 100, 1, "薬剤師", "合成薬局", "2026-12-01", 10, 30, 60),
            (102, 1, None, 8, "医師", "A病院", "2026-12-02", 20, 0, 120),
            (103, 2, None, 7, "看護師", "A病院", "2026-11-25", 9, 0, 0),
            (104, 1, None, 7, "看護師", "A病院", "2026-12-03", 9, 0, 0),
        ]
        for mid, pid, parent, sender, prof, org, day, hour, minute, lag in messages:
            posted = ts(day, hour, minute)
            state = "deleted" if mid == 104 else "full"
            store.db.execute("INSERT INTO messages(message_id,project_id,parent_id,sender_id,sender_name,profession,organization,"
                             "posted_at,posted_at_ts,body_text,body_state,content_hash,first_seen,notified_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                             (mid, pid, parent, sender, "合成 " + str(mid), prof, org, f"{day} {hour:02}:{minute:02}", posted,
                              "合成記録", state, "h" + str(mid), posted + lag, posted + lag + 5))
        for mid, reactions, mentions in [
                (100, [{"type": "viewed", "count": 2, "self_reacted": False}], [{"type": "station", "id": 55}]),
                (101, [{"type": "accepted", "count": 1, "self_reacted": True}], []),
                (102, [], [])]:
            observed = ts("2026-12-03", 12)
            content = json.dumps({"reactions": {"value": reactions, "observed_at": observed},
                                  "mentions": {"value": mentions, "observed_at": observed}}, ensure_ascii=False)
            store.db.execute("INSERT INTO message_metadata(message_id,source,content,checked_at) VALUES(?,?,?,?)",
                             (mid, "capture", content, observed))
        self_identity.record_self_profile(store.db, {"sender_id": 1, "name": "合成 薬剤師", "professions": ["薬剤師"],
                                                     "organizations": ["合成薬局"], "stations": [{"id": 55, "name": "合成薬局"}]})
        self_identity.record_station_staff(store.db, [{"staff_id": 1, "is_self": True}, {"staff_id": 2, "is_self": False}])
        store.db.execute("INSERT INTO requests(project_id,source_message_id,source_hash,title,status,revision,created_at,updated_at,due_date)"
                         " VALUES(1,100,'h100','合成依頼','open',1,?,?,?)", (ts("2026-12-01", 11), ts("2026-12-01", 11), "2026-12-15"))
    snapshot = ledger.publish_snapshot(str(live), str(root / "snapshots"))
    store.close()

    homecare = root / "homecare.db"
    registry = homecare_catalog.registry(("pharmacy",))
    db = homecare_store.connect(homecare, registry.modules if modules is None else modules)
    db.execute("BEGIN")
    db.execute("INSERT INTO staff(staff_id,name,created_at,updated_at) VALUES(1,'合成 薬剤師',1,1),(2,'合成 助手',1,1)")
    db.execute("INSERT INTO staff_availability(staff_id,weekdays,daily_target) VALUES(1,'0,1,2,3,4',1)")
    patients = [(1, "active", ts("2026-12-01", 8)), (2, "active", ts("2026-10-01", 8)),
                (3, "suspended", ts("2026-09-01", 8)), (4, "ended", ts("2026-08-01", 8))]
    db.executemany("INSERT INTO patients(patient_id,name,status,created_at,updated_at) VALUES(?,?,?,?,1)",
                   [(p, "合成 患者" + str(p), s, c) for p, s, c in patients])
    db.execute("INSERT INTO facilities(facility_id,name,created_at,updated_at) VALUES(1,'合成施設',1,1)")
    db.execute("INSERT INTO patient_residencies(patient_id,facility_id,started_on) VALUES(2,1,'2026-01-01')")
    coverage_table = "patient_coverages" if modules is None else "pharmacy_patient_coverages"
    db.execute(f"INSERT INTO {coverage_table}(patient_id,kind,started_on,confirmed_on,confirmed_method)"
               " VALUES(1,'medical','2026-01-01','2026-01-01','card')")
    db.execute("INSERT INTO patient_absences(patient_id,kind,started_on,created_at,updated_at) VALUES(1,'hospital','2026-12-10',1,1)")
    db.execute("INSERT INTO patient_mcs_links(patient_id,project_id,action,kind,actor_staff_id,at) VALUES(1,1,'link','patient_room',1,1)")
    db.execute("INSERT INTO visit_series(series_id,patient_id,kind,staff_id,rule,weekday,start_date,created_at)"
               " VALUES(1,1,'pharmacy.home_visit',1,'weekly',0,'2026-11-01',1)")
    visits = [
        (1, 1, 1, "pharmacy.home_visit", "2026-12-01", "09:00", "done", ts("2026-11-30", 12), 1, None),
        (2, 1, 1, "pharmacy.home_visit", "2026-12-05", "14:00", "done", ts("2026-12-05", 8), None, None),
        (3, 2, 2, "pharmacy.emergency_visit", "2026-12-02", "19:00", "done", ts("2026-12-01", 8), None, None),
        (4, 1, 1, "pharmacy.home_visit", "2026-12-07", None, "cancelled", ts("2026-12-07", 8), 1, None),
        (5, 2, None, "pharmacy.home_visit", "2026-12-10", None, "planned", ts("2026-12-01", 8), None, None),
        (6, 1, 1, "pharmacy.delivery", "2026-12-03", "10:00", "done", ts("2026-12-01", 8), None, None),
        (7, 1, 1, "pharmacy.home_visit", "2026-11-25", "09:00", "done", ts("2026-11-20", 8), 1, None),
        (8, 1, 1, "pharmacy.home_visit", "2026-12-15", "09:00", "planned", ts("2026-12-01", 8), 1, None),
        (9, 2, 1, "pharmacy.home_visit", "2026-12-20", "09:00", "planned", ts("2026-12-01", 8), None, None),
        (10, 1, 1, "pharmacy.home_visit", "2027-01-05", "09:00", "planned", ts("2026-12-01", 8), 1, None),
    ]
    db.executemany("INSERT INTO visits(visit_id,patient_id,staff_id,kind,visit_date,start_time,status,created_at,updated_at,series_id,round_id)"
                   " VALUES(?,?,?,?,?,?,?,?,1,?,?)", visits)
    db.execute("INSERT INTO pharmacy_visit_records(record_id,visit_id,patient_id,status,confirmed_at,leftover,created_at,updated_at)"
               " VALUES(1,1,1,'confirmed',?,'残薬あり',?,1)", (ts("2026-12-01", 18), ts("2026-12-01", 12)))
    db.execute("INSERT INTO pharmacy_visit_records(record_id,visit_id,patient_id,status,created_at,updated_at)"
               " VALUES(2,2,1,'draft',?,1)", (ts("2026-12-05", 18),))
    db.execute("INSERT INTO pharmacy_visit_record_revisions(record_id,version,reason,snapshot_json,actor,created_at)"
               " VALUES(1,2,'合成訂正','{}',1,?)", (ts("2026-12-02", 9),))
    db.execute("INSERT INTO pharmacy_visit_record_revisions(record_id,version,reason,snapshot_json,actor,created_at)"
               " VALUES(1,3,'合成訂正2','{}',1,?)", (ts("2026-12-02", 10),))
    db.execute("INSERT INTO pharmacy_reports(record_id,patient_id,recipient_kind,snapshot_json,status,created_by,confirmed_by,"
               "confirmed_at,provided_on,created_at,updated_at) VALUES(1,1,'physician','{}','confirmed',1,1,?,'2026-12-03',?,1)",
               (ts("2026-12-02", 9), ts("2026-12-02", 8)))
    before = json.dumps({"status": "active"}, ensure_ascii=False)
    after = json.dumps({"status": "ended"}, ensure_ascii=False)
    db.execute("INSERT INTO audit_events(at,kind,entity_id,before_json,after_json) VALUES(?,?,?,?,?)",
               (ts("2026-12-04", 10), "patient.update", 4, before, after))
    before = json.dumps({"visit_date": "2026-12-04", "start_time": "14:00", "staff_id": 1}, ensure_ascii=False)
    after = json.dumps({"visit_date": "2026-12-05", "start_time": "14:00", "staff_id": 1}, ensure_ascii=False)
    db.execute("INSERT INTO audit_events(at,kind,entity_id,before_json,after_json) VALUES(?,?,?,?,?)",
               (ts("2026-12-04", 11), "visit.update", 2, before, after))
    db.execute("INSERT INTO pharmacy_prescriptions(prescription_id,patient_id,issued_on,institution,created_at,updated_at)"
               " VALUES(1,1,'2026-12-03','合成医院',?,1)", (ts("2026-12-03", 9),))
    db.execute("INSERT INTO pharmacy_prescription_lines(prescription_id,position,drug_name,line_kind,days,started_on)"
               " VALUES(1,1,'合成薬A','regular',14,'2026-12-03'),(1,2,'合成薬B','prn',NULL,NULL)")
    db.execute("INSERT INTO report_favorites(section,actor,created_at) VALUES('訪問日別の実績',1,1)")
    db.execute("COMMIT")
    db.close()
    return snapshot, homecare


def rows_of(report, title):
    return {row[0]: row[1:] for row in report["sections"].get(title, ())}


@pytest.fixture
def scene(tmp_path, monkeypatch):
    import homecare_visits

    monkeypatch.setattr(homecare_visits, "site_now", lambda: datetime(2026, 12, 14, 12, 0, tzinfo=homecare_visits.SITE_TIME))
    snapshot, homecare = build_scene(tmp_path)
    view = mcs_view.View(snapshot)
    try:
        yield view, homecare
    finally:
        view.close()


def build(scene, query="start=2026-12-01&end=2026-12-07"):
    view, homecare = scene
    return office_report.build(view, homecare, office_report.options(query))


def test_build_counts_the_synthetic_scene(scene):
    result = build(scene)
    selected, previous, current = result["selected"], result["previous"], result["current"]
    assert result["favorites"] == ["訪問日別の実績"]
    assert selected["missing"] == []
    visits = rows_of(selected, "訪問日別の実績")
    assert visits["登録訪問（中止を含む）"] == (5,)
    assert visits["実施"] == (4,)
    assert visits["中止"] == (1,)
    assert visits["定期訪問"] == (2,)
    assert visits["緊急訪問・緊急共同指導"] == (1,)
    assert visits["実施患者"] == (2, "人")
    assert visits["当日登録"] == (2,)
    assert visits["定期シリーズ外の実施（臨時を含む）"] == (3,)
    before = rows_of(previous, "訪問日別の実績")
    assert before["実施"] == (1,)
    # The visit moved inside the period by a visit.update audit row is a schedule change.
    changes = rows_of(selected, "予定の変更")
    assert changes["期間内の訪問で日時・担当を期間内に変更"] == (1, "回")
    # Records: one confirmed the same day, one draft, one visit without any; two revision rows of one record.
    documents = rows_of(selected, "薬局の訪問記録・配薬のみを除く")
    assert documents["実施済み・記録なし"] == (1,)
    assert documents["記録下書き"] == (1,)
    assert documents["残薬欄に記載あり"] == (1,)
    assert documents["実施当日の記録確定率"] == (33.3, "%")
    assert documents["確定後の訂正版"] == (2, "版")
    assert documents["訂正のある記録"] == (1, "件")
    reports = rows_of(selected, "報告書・訪問日基準")
    assert reports["医師へ提供"] == (1,)
    assert reports["提供までの平均日数"] == (2.0, "日")
    # The patient whose status changed to ended inside the period is counted once, by the audit row.
    patients = rows_of(selected, "患者の増減")
    assert patients["新規登録"] == (1, "人")
    assert patients["終了への変更（実人数）"] == (1, "人")
    # Current sections carry the ledger state at the report date, not the period.
    people = rows_of(current, "利用中の患者・現在")
    assert people["利用中"] == (2, "人")
    assert people["施設入居"] == (1, "人")
    assert people["入院中"] == (1, "人")
    backlog = rows_of(current, "記録・報告書の残り・現在")
    assert backlog["記録下書き"] == (1,)
    forecast = rows_of(current, "訪問予定・今日を除く")
    assert forecast["今後7日間"] == (2,)
    # The deleted post never counts; the reply inside the period answers the same-thread post.
    posts = rows_of(selected, "投稿・削除済みを除く")
    assert posts["投稿"] == (3,)
    assert posts["返信"] == (1,)
    replies = rows_of(selected, "期間内の同一スレッド・自局の初回返信")
    assert replies["他者投稿"] == (2,)
    assert replies["当日"] == (1,)
    stamps = rows_of(selected, "スタンプ・公開時点の観測")
    assert stamps["観測率"] == (100.0, "%")
    # Nothing but fixed labels, aggregate values and dates: no name from the fixture anywhere.
    # The one exception is favorite_actors, which names each favorite's registrant by design.
    text = json.dumps(result, ensure_ascii=False)
    for name in ("合成 花子", "合成 次郎", "合成 患者", "合成記録", "合成依頼", "合成薬A", "合成医院"):
        assert name not in text
    without_actors = json.dumps({key: value for key, value in result.items() if key != "favorite_actors"},
                                ensure_ascii=False)
    assert "合成 薬剤師" not in without_actors
    assert result["favorite_actors"] == {"訪問日別の実績": "合成 薬剤師"}


def test_unpinned_favorite_leaves_the_report(scene):
    import homecare_api
    import homecare_catalog
    import homecare_store

    view, homecare = scene
    registry = homecare_catalog.registry(("pharmacy",))
    db = homecare_store.connect(homecare, registry.modules)
    try:
        homecare_api.write(db, "statistics.favorite", {"actor": 1, "section": "訪問日別の実績", "favorite": False},
                           registry=registry, allowed=None)
    finally:
        db.close()
    result = build(scene)
    assert (result["favorites"], result["favorite_actors"]) == ([], {})


def test_build_filters_by_patient(scene):
    result = build(scene, "start=2026-12-01&end=2026-12-07&filter=patient&value=1")
    visits = rows_of(result["selected"], "訪問日別の実績")
    assert visits["実施"] == (3,)  # patient 2's emergency visit leaves the cohort
    posts = rows_of(result["selected"], "投稿・削除済みを除く")
    assert posts["投稿"] == (3,)  # project 1 is linked to patient 1; the deleted post stays out


def test_build_survives_an_empty_register(tmp_path, monkeypatch):
    import homecare_catalog
    import homecare_store
    import homecare_visits

    monkeypatch.setattr(homecare_visits, "site_now", lambda: datetime(2026, 12, 14, 12, 0, tzinfo=homecare_visits.SITE_TIME))
    live = tmp_path / "ledger.db"
    store = ledger.Ledger(str(live))
    snapshot = ledger.publish_snapshot(str(live), str(tmp_path / "snapshots"))
    store.close()
    homecare = tmp_path / "homecare.db"
    registry = homecare_catalog.registry(("pharmacy",))
    homecare_store.connect(homecare, registry.modules).close()
    view = mcs_view.View(snapshot)
    try:
        result = office_report.build(view, homecare, office_report.options("start=2026-12-01&end=2026-12-07"))
    finally:
        view.close()
    assert result["selected"]["sections"] and result["favorites"] == []
    assert result["selected"]["missing"] == ["自局の識別", "本人のスタンプ"]


def test_cooperation_reads_stubbed_tables():
    """The aggregate reader accepts the minimal committed cooperation table shape."""
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE patients(patient_id, status);
        INSERT INTO patients VALUES(1,'active'),(2,'active');
        CREATE TABLE pharmacy_cooperation_enrollments(patient_id, status, contracted, patient_explained,
                                                       professions_explained, initial_document_delivered);
        INSERT INTO pharmacy_cooperation_enrollments VALUES(1,'active',1,1,1,1),(2,'active',1,1,0,0);
        CREATE TABLE pharmacy_cooperation_cases(case_id, patient_id, status, urgency, time_band, prescription_accepted,
                                                doctor_report_needed, settlement_status, transport_amount,
                                                requested_at, reported_at, accepted_at, created_at, base_amount, rate_percent);
        INSERT INTO pharmacy_cooperation_cases VALUES
            (1,1,'reported','high','night',1,1,'invoiced',1000,'2026-12-02 19:00','2026-12-02 23:00',NULL,0,2000,150),
            (2,2,'declined','normal','none',0,0,'unconfirmed',0,'2026-12-03 09:00',NULL,NULL,0,0,150),
            (3,1,'requested','high','midnight',0,1,'unconfirmed',0,'2026-11-01 09:00',NULL,NULL,0,NULL,150);
        CREATE TABLE audit_events(event_id INTEGER PRIMARY KEY AUTOINCREMENT, at, kind, entity_id, before_json, after_json);
    """)
    created = ts("2026-12-02", 18)
    db.execute("UPDATE pharmacy_cooperation_cases SET created_at=?", (created,))
    old = json.dumps({"status": "requested"}, ensure_ascii=False)
    new = json.dumps({"status": "accepted"}, ensure_ascii=False)
    db.execute("INSERT INTO audit_events(at,kind,entity_id,before_json,after_json) VALUES(?,?,?,?,?)",
               (created + 1800, "pharmacy.cooperation.case.update", 1, old, new))
    report = office_report.Report((date(2026, 12, 1), date(2026, 12, 7)), "", 0)
    office_report_homecare.cooperation(report, db)
    current = rows_of(report.export(), "協力薬局・現在")
    assert current["利用患者の登録率"] == (100.0, "%")
    assert current["契約・説明・文書が揃う登録"] == (1, "人")
    cases = rows_of(report.export(), "協力薬局・依頼日基準")
    assert cases["依頼"] == (2,)  # only the two December requests; November is outside
    assert cases["受諾率"] == (50.0, "%")
    assert cases["辞退率"] == (50.0, "%")
    assert cases["夜間"] == (1,) and cases["深夜"] == (0,)
    assert cases["当日報告率・報告済みのうち"] == (100.0, "%")
    acceptance = rows_of(report.export(), "協力薬局・受諾までの時間")
    assert acceptance["時間を計測できた受諾"] == (1, "件")
    assert acceptance["登録から受諾の記録まで・中央値"] == (0.5, "時間")
    settlement = rows_of(report.export(), "協力薬局・依頼分の精算")
    assert settlement["請求済み"] == (4000, "円")  # base 2000 x 150% + transport 1000, from the reported case alone
    assert settlement["交通費の記録額"] == (1000, "円")
    db.close()


def build_mutated(tmp_path, monkeypatch, mutate_snapshot=None, mutate_homecare=None, today="2026-12-14", *, modules=None,
                  enabled_modules=None):
    """Rebuild the synthetic scene, mutate stores before the first read, and build the report."""
    import homecare_visits

    monkeypatch.setattr(homecare_visits, "site_now", lambda: datetime.fromisoformat(today + "T12:00:00").replace(tzinfo=homecare_visits.SITE_TIME))
    snapshot, homecare = build_scene(tmp_path, modules=modules)
    if mutate_snapshot is not None:
        db = sqlite3.connect(str(snapshot))
        try:
            mutate_snapshot(db)
            db.commit()
        finally:
            db.close()
    if mutate_homecare is not None:
        db = sqlite3.connect(str(homecare))
        try:
            mutate_homecare(db)
            db.commit()
        finally:
            db.close()
    view = mcs_view.View(snapshot)
    try:
        return office_report.build(view, homecare, office_report.options("start=2026-12-01&end=2026-12-07"), enabled_modules)
    finally:
        view.close()


def test_next_visit_beyond_next_month_still_counts_as_planned(tmp_path, monkeypatch):
    """'次回訪問予定がない' must look past the forecast window that ends with next month."""
    def mutate(db):
        # Patient 5 is active with a single planned visit past next month's end (2027-01-31).
        db.execute("INSERT INTO patients(patient_id,name,status,created_at,updated_at) VALUES(5,'合成 患者5','active',1,1)")
        db.execute("INSERT INTO visits(visit_id,patient_id,staff_id,kind,visit_date,start_time,status,created_at,updated_at)"
                   " VALUES(11,5,1,'pharmacy.home_visit','2027-02-02','09:00','planned',1,1)")
    result = build_mutated(tmp_path, monkeypatch, mutate_homecare=mutate)
    section = rows_of(result["current"], "最新処方の服用終了見込み")
    assert section["次回訪問予定がない利用中"] == (0, "人")

    def mutate_no_visit(db):
        db.execute("INSERT INTO patients(patient_id,name,status,created_at,updated_at) VALUES(5,'合成 患者5','active',1,1)")
    second = tmp_path / "second"
    second.mkdir()
    result = build_mutated(second, monkeypatch, mutate_homecare=mutate_no_visit)
    section = rows_of(result["current"], "最新処方の服用終了見込み")
    assert section["次回訪問予定がない利用中"] == (1, "人")


def test_unobserved_stamps_report_unavailable_not_zero(tmp_path, monkeypatch):
    """Without a single observed post the stamp totals are unknown (None), never measured zeros."""
    def mutate(db):
        db.execute("DELETE FROM message_metadata")
    result = build_mutated(tmp_path, monkeypatch, mutate_snapshot=mutate)
    stamps = rows_of(result["selected"], "スタンプ・公開時点の観測")
    assert stamps["観測率"] == (0.0, "%")
    direction = rows_of(result["selected"], "本人のスタンプと自局返信")
    assert direction["送信"] == (None,)
    assert direction["受信"] == (None,)
    assert direction["スタンプのみ"] == (None,)
    # The unread rows are named apart from a figure with no denominator, which stays a plain null.
    unread = result["selected"]["unavailable"]["本人のスタンプと自局返信"]
    assert {"送信", "受信", "スタンプのみ", "いずれも記録なし"} <= set(unread)
    assert "受信した投稿の割合" not in unread and direction["受信した投稿の割合"] == (None, "%")


def test_withdrawn_attachments_are_not_counted(tmp_path, monkeypatch):
    """Attachments removed from their post stay out of the monthly totals."""
    def mutate(db):
        db.execute("INSERT INTO attachments(message_id,name,state) VALUES(100,'合成a.pdf','downloaded'),(100,'合成b.pdf','withdrawn')")
    result = build_mutated(tmp_path, monkeypatch, mutate_snapshot=mutate)
    files = rows_of(result["selected"], "添付")
    assert files["合計"] == (1,)
    assert files["PDF"] == (1,)


def test_current_extraction_forms_count_as_extracted(tmp_path, monkeypatch):
    """semantic_facts_v4 publications count toward 'posts with extraction records' like legacy extract_llm."""
    def mutate(db):
        db.execute("INSERT INTO artifacts(kind,project_id,message_id,content,created_at) VALUES('semantic_facts_v4',1,100,'{}',?)",
                   (ts("2026-12-02", 10),))
    result = build_mutated(tmp_path, monkeypatch, mutate_snapshot=mutate)
    analysis = rows_of(result["selected"], "解析記録・作成日基準")
    assert analysis["抽出記録のある投稿"] == (1,)


def test_thirty_day_forecast_reaches_past_next_month_end(tmp_path, monkeypatch):
    """Late in a month the 30-day horizon extends past next month's end; the query window must follow."""
    def mutate(db):
        db.execute("INSERT INTO visits(visit_id,patient_id,staff_id,kind,visit_date,start_time,status,created_at,updated_at)"
                   " VALUES(11,1,1,'pharmacy.home_visit','2027-03-01','09:00','planned',1,1)")
    result = build_mutated(tmp_path, monkeypatch, mutate_homecare=mutate, today="2027-01-31")
    forecast = rows_of(result["current"], "訪問予定・今日を除く")
    assert forecast["今後30日間"] == (1,)
    # The same visit does not enter the metrics bounded by next month's end.
    assert forecast["翌月の最多訪問日・件数"] == (0,)


def test_capability_evidence_is_not_a_med_change_in_the_report(tmp_path, monkeypatch):
    """Capability statements (「〜は出来ない」) stay out of the monthly medication-change rows."""
    def mutate(db):
        import inference_version
        def meta(mid):
            return json.dumps({"hash": "h" + str(mid), inference_version.VERSION_KEY: inference_version.CURRENT_VERSION})
        capability = json.dumps({"meds": [{"name": "インスリン", "action": "stop", "evidence": "自己注射は出来ない"}]}, ensure_ascii=False)
        change = json.dumps({"meds": [{"name": "薬B", "action": "stop", "evidence": "薬Bは中止"}]}, ensure_ascii=False)
        db.execute("INSERT INTO artifacts(kind,project_id,message_id,content,meta,created_at) VALUES('extract_llm',1,100,?,?,?)",
                   (capability, meta(100), ts("2026-12-02", 10)))
        db.execute("INSERT INTO artifacts(kind,project_id,message_id,content,meta,created_at) VALUES('extract_llm',1,102,?,?,?)",
                   (change, meta(102), ts("2026-12-02", 11)))
    result = build_mutated(tmp_path, monkeypatch, mutate_snapshot=mutate)
    meds = rows_of(result["selected"], "薬の変更候補")
    assert meds["変更言及のある投稿"] == (1,)
    assert meds["中止"] == (1,)


def test_self_reactions_count_even_when_the_author_is_unknown(tmp_path, monkeypatch):
    """self_reacted observations are the account's own reactions, independent of who authored the post."""
    def mutate(db):
        db.execute("UPDATE messages SET sender_id=NULL WHERE message_id=101")
    result = build_mutated(tmp_path, monkeypatch, mutate_snapshot=mutate)
    direction = rows_of(result["selected"], "本人のスタンプと自局返信")
    assert direction["送信"] == (1,)


def test_unobserved_mentions_report_unavailable_not_zero(tmp_path, monkeypatch):
    """Without a single evaluable mention observation the mention row is unknown (None), never a measured zero."""
    def mutate(db):
        db.execute("DELETE FROM message_metadata")
    result = build_mutated(tmp_path, monkeypatch, mutate_snapshot=mutate)
    posts = rows_of(result["selected"], "投稿・削除済みを除く")
    assert posts["本人・自局宛の記録"] == (None,)


def test_partially_evaluable_mentions_report_the_unevaluable_count(tmp_path, monkeypatch):
    """Posts whose mention state cannot be evaluated are counted explicitly, not folded into zero."""
    def mutate(db):
        db.execute("DELETE FROM message_metadata WHERE message_id=102")
    result = build_mutated(tmp_path, monkeypatch, mutate_snapshot=mutate)
    posts = rows_of(result["selected"], "投稿・削除済みを除く")
    assert posts["本人・自局宛の記録"] == (1,)
    assert posts["本人・自局宛を判定できない記録"] == (1,)


def test_missing_notification_tables_report_unavailable_not_zero(tmp_path, monkeypatch):
    """A snapshot without the notification tables yields an unavailable section, never measured zeros."""
    base = tmp_path / "base"
    base.mkdir()
    result = build_mutated(base, monkeypatch)
    cards = rows_of(result["selected"], "通知・期間内の確認操作")
    assert cards["カード"] == (0,)
    assert "通知・期間内の確認操作" not in result["selected"]["unavailable"]
    # A measured empty period has nothing to take a median of: null, and not named unread.
    assert cards["確認までの中央値"] == (None, "時間")

    def mutate(db):
        db.execute("DROP TABLE notification_cards")
        db.execute("DROP TABLE notification_acknowledgements")
        db.execute("DROP TABLE notification_triage")
    degraded = tmp_path / "degraded"
    degraded.mkdir()
    result = build_mutated(degraded, monkeypatch, mutate_snapshot=mutate)
    cards = rows_of(result["selected"], "通知・期間内の確認操作")
    assert cards["カード"] == (None,)
    assert cards["確認までの中央値"] == (None, "時間")
    assert result["selected"]["unavailable"]["通知・期間内の確認操作"] == [
        "カード", "確認までの中央値", "1時間以内", "3時間以内", "6時間以内", "24時間以内"]


def test_empty_mentions_are_decidable_even_without_station_ids(tmp_path, monkeypatch):
    """Posts observed with no user/station mentions are determined not-addressed even when
    the own station IDs are unknown — they must not count as unevaluable."""
    def mutate(db):
        profile = json.dumps({"sender_id": 1, "sender_id_source": "users/self", "name": "合成 薬剤師",
                              "professions": ["薬剤師"], "organizations": [], "stations": [],
                              "fetched_at": 2**31}, ensure_ascii=False)
        db.execute("INSERT INTO artifacts(kind,project_id,content,meta,created_at) VALUES('self_profile_v1',NULL,?,'{}',?)",
                   (profile, 2**31))
    result = build_mutated(tmp_path, monkeypatch, mutate_snapshot=mutate)
    posts = rows_of(result["selected"], "投稿・削除済みを除く")
    # 102と101はメンションなしと観測済みなので判定できる。100はstationメンションがあり自局不明で判定不能
    assert posts["本人・自局宛の記録"] == (0,)
    assert posts["本人・自局宛を判定できない記録"] == (1,)


def test_organization_name_with_comma_counts_as_one_choice(tmp_path, monkeypatch):
    """A single organization whose name carries the separator stays countable as itself."""
    import homecare_catalog
    import homecare_store
    import homecare_visits

    monkeypatch.setattr(homecare_visits, "site_now", lambda: datetime(2026, 12, 14, 12, 0, tzinfo=homecare_visits.SITE_TIME))
    live = tmp_path / "ledger.db"
    store = ledger.Ledger(str(live))
    posted = ts("2026-12-01", 9)
    with store.db:
        store.db.execute("INSERT INTO patients(project_id,patient_name,fetch_state) VALUES(1,'合成 花子','complete')")
        for mid, org in [(100, "Clinic, Inc."), (101, "Clinic")]:
            store.db.execute("INSERT INTO messages(message_id,project_id,parent_id,sender_id,sender_name,profession,organization,"
                             "posted_at,posted_at_ts,body_text,body_state,content_hash,first_seen,notified_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                             (mid, 1, None, 7, "合成 " + str(mid), "医師", org, "2026-12-01 09:00", posted,
                              "合成記録", "full", "h" + str(mid), posted, posted))
    snapshot = ledger.publish_snapshot(str(live), str(tmp_path / "snapshots"))
    store.close()
    homecare = tmp_path / "homecare.db"
    registry = homecare_catalog.registry(("pharmacy",))
    homecare_store.connect(homecare, registry.modules).close()
    view = mcs_view.View(snapshot)
    try:
        # The exact name counts only its own posts; a bare token still matches everything carrying it.
        result = office_report.build(view, homecare, office_report.options(
            "start=2026-12-01&end=2026-12-07&filter=organization&value=Clinic, Inc."))
        posts = rows_of(result["selected"], "投稿・削除済みを除く")
        assert posts["投稿"] == (1,), "the comma-carrying single name must not split into two tokens"
        result = office_report.build(view, homecare, office_report.options(
            "start=2026-12-01&end=2026-12-07&filter=organization&value=Clinic"))
        posts = rows_of(result["selected"], "投稿・削除済みを除く")
        assert posts["投稿"] == (2,), "the token still matches every post that carries it"
    finally:
        view.close()


def test_multi_organization_sender_matches_each_organization_token(tmp_path, monkeypatch):
    """A sender affiliated with multiple organizations (stored comma-joined) must match each single token."""
    import homecare_catalog
    import homecare_store
    import homecare_visits

    monkeypatch.setattr(homecare_visits, "site_now", lambda: datetime(2026, 12, 14, 12, 0, tzinfo=homecare_visits.SITE_TIME))
    live = tmp_path / "ledger.db"
    store = ledger.Ledger(str(live))
    posted = ts("2026-12-01", 9)
    with store.db:
        store.db.execute("INSERT INTO patients(project_id,patient_name,fetch_state) VALUES(1,'合成 花子','complete')")
        for mid, org in [(100, "A病院, 合成医院"), (101, "A病院"), (102, "別の医院")]:
            store.db.execute("INSERT INTO messages(message_id,project_id,parent_id,sender_id,sender_name,profession,organization,"
                             "posted_at,posted_at_ts,body_text,body_state,content_hash,first_seen,notified_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                             (mid, 1, None, 7, "合成 " + str(mid), "医師", org, "2026-12-01 09:00", posted,
                              "合成記録", "full", "h" + str(mid), posted, posted))
    snapshot = ledger.publish_snapshot(str(live), str(tmp_path / "snapshots"))
    store.close()
    homecare = tmp_path / "homecare.db"
    registry = homecare_catalog.registry(("pharmacy",))
    homecare_store.connect(homecare, registry.modules).close()
    view = mcs_view.View(snapshot)
    try:
        for token, expected in [("A病院", 2), ("合成医院", 1), ("別の医院", 1)]:
            result = office_report.build(view, homecare, office_report.options(
                "start=2026-12-01&end=2026-12-07&filter=organization&value=" + token))
            posts = rows_of(result["selected"], "投稿・削除済みを除く")
            assert posts["投稿"] == (expected,), token
    finally:
        view.close()


def test_underscore_in_a_profession_is_a_literal_character(tmp_path, monkeypatch):
    """"_" and "%" in a chosen name must not act as wildcards for other names."""
    import homecare_catalog
    import homecare_store
    import homecare_visits

    monkeypatch.setattr(homecare_visits, "site_now", lambda: datetime(2026, 12, 14, 12, 0, tzinfo=homecare_visits.SITE_TIME))
    live = tmp_path / "ledger.db"
    store = ledger.Ledger(str(live))
    posted = ts("2026-12-01", 9)
    with store.db:
        store.db.execute("INSERT INTO patients(project_id,patient_name,fetch_state) VALUES(1,'合成 花子','complete')")
        for mid, prof in [(100, "Care_Lead"), (101, "CareXLead"), (102, "Care%Lead"), (103, "CareYYLead")]:
            store.db.execute("INSERT INTO messages(message_id,project_id,parent_id,sender_id,sender_name,profession,organization,"
                             "posted_at,posted_at_ts,body_text,body_state,content_hash,first_seen,notified_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                             (mid, 1, None, 7, "合成 " + str(mid), prof, "A病院", "2026-12-01 09:00", posted,
                              "合成記録", "full", "h" + str(mid), posted, posted))
    snapshot = ledger.publish_snapshot(str(live), str(tmp_path / "snapshots"))
    store.close()
    homecare = tmp_path / "homecare.db"
    registry = homecare_catalog.registry(("pharmacy",))
    homecare_store.connect(homecare, registry.modules).close()
    view = mcs_view.View(snapshot)
    try:
        for token in ("Care_Lead", "Care%25Lead"):
            result = office_report.build(view, homecare, office_report.options(
                "start=2026-12-01&end=2026-12-07&filter=profession&value=" + token))
            posts = rows_of(result["selected"], "投稿・削除済みを除く")
            assert posts["投稿"] == (1,), token
    finally:
        view.close()


def test_old_and_new_reports_count_one_record_and_two_letters(tmp_path, monkeypatch):
    def mutate(db):
        db.execute("INSERT INTO organizations(organization_id,name,kind,created_at,updated_at) "
                   "VALUES(1,'合成 医院','medical',1,1)")
        db.executemany("INSERT INTO documents(patient_id,kind,schema_version,visit_id,recipient_organization_id,"
                       "recipient_relation,status,draft_json,created_by,created_at,updated_at) "
                       "VALUES(1,?,1,1,1,'physician',?,'{}',1,1,1)",
                       [("pharmacy.visit_report", "draft"), ("pharmacy.visit_report", "discarded"),
                        ("other.kind", "draft")])

    result = build_mutated(tmp_path, monkeypatch, mutate_homecare=mutate)
    reports = rows_of(result["selected"], "報告書・訪問日基準")
    assert reports["報告書あり（訪問記録数）"] == (1,)
    assert reports["報告書合計（通数）"] == (2, "通")
    assert reports["下書き"] == reports["医師へ提供"] == (1,)
    assert rows_of(result["current"], "記録・報告書の残り・現在")["報告書下書き"] == (1,)


def test_old_ledger_without_documents_keeps_legacy_counts(tmp_path, monkeypatch):
    import homecare_testkit as kit

    result = build_mutated(tmp_path, monkeypatch, modules=kit.before_documents(tmp_path))
    reports = rows_of(result["selected"], "報告書・訪問日基準")
    assert reports["報告書合計（通数）"] == (1, "通")
    assert reports["医師へ提供"] == (1,)
    assert reports["提供までの平均日数"] == (2.0, "日")


def test_missing_documents_on_an_upgraded_ledger_does_not_publish_partial_totals(tmp_path, monkeypatch):
    result = build_mutated(tmp_path, monkeypatch, mutate_homecare=lambda db: db.execute("DROP TABLE documents"))
    assert "記録・報告書" in result["selected"]["missing"]
    assert "報告書・訪問日基準" not in result["selected"]["sections"]


def test_cooperation_reopened_cases_keep_the_first_eligible_acceptance(scene):
    """The request date selects the period. Audit order selects one measurement per case."""
    from contextlib import closing
    from unittest.mock import patch

    import homecare_api
    import homecare_catalog
    import homecare_store

    registry = homecare_catalog.registry(("pharmacy",))

    def write(op, hour, values, prior=None):
        body = {"actor": 1, "values": values}
        if prior is not None:
            body.update(id=prior["case_id"], expected_version=prior["version"])
        with patch("time.time", return_value=ts("2026-12-08", hour)):
            return homecare_api.write(db, "pharmacy/cooperation/" + op, body, registry=registry, allowed=None)["record"]

    def record(day, *updates, **values):
        row = write("case.create", 0, {"patient_id": 1, "requested_at": day, **values})
        for hour, status in updates:
            row = write("case.update", hour, {"status": status}, row)

    with closing(homecare_store.connect(scene[1], registry.modules)) as db:
        # A repeated answer stays accepted. The next acceptance after reopening has an earlier clock.
        record("2026-12-01 00:00", (4, "accepted"), (5, "accepted"), (6, "requested"), (1, "reported"))
        record("2026-12-07 23:59", (2, "settled"), reported_at="2026-12-07", base_amount=800, transport_amount=30)
        record("2026-12-03", (9, "accepted"), status="accepted")
        record("2026-11-30 23:59", (-1, "accepted"), (0, "requested"), (0, "reported"),
               (2, "requested"), (3, "accepted"), (4, "declined"))
        write("incident.create", 1, {"occurred_at": "2026-12-07", "incident_kind": "near_miss", "summary": "合成事案"})

    result = build(scene)
    selected, previous = result["selected"], result["previous"]
    assert all("協力薬局" not in part["missing"] for part in (selected, previous))
    assert rows_of(selected, "協力薬局・依頼日基準")["受諾以降"] == (3,)
    assert rows_of(selected, "協力薬局・受諾までの時間") == {
        "登録から受諾の記録まで・中央値": (3, "時間"), "同・90パーセンタイル": (2, "時間"), "時間を計測できた受諾": (2, "件")}
    assert rows_of(selected, "協力薬局・依頼分の精算")["支払済み"] == (1230, "円")
    assert rows_of(selected, "協力薬局・インシデント")["ヒヤリハット"] == (1,)
    assert rows_of(previous, "協力薬局・依頼日基準")["受諾以降"] == (0,)
    earlier = rows_of(previous, "協力薬局・受諾までの時間")
    assert earlier["時間を計測できた受諾"] == (1, "件")
    assert earlier["登録から受諾の記録まで・中央値"] == (0, "時間")


_REQUESTED = '{"status":"requested"}'
_ACCEPTED = '{"status":"accepted"}'


def _case_history(db, day, created, *events):
    """Inject synthetic audit values the regular clock and serializer cannot produce."""
    case_id = db.execute("INSERT INTO pharmacy_cooperation_cases(patient_id,requested_at,created_at,updated_at)"
                         " VALUES(1,?,?,?)", (day, created, created)).lastrowid
    db.executemany("INSERT INTO audit_events(kind,entity_id,at,before_json,after_json)"
                   " VALUES('pharmacy.cooperation.case.update',?,?,?,?)",
                   [(case_id, *event) for event in events])


def test_cooperation_checks_the_time_difference_only_for_eligible_updates(tmp_path, monkeypatch):
    def mutate(db):
        # Both subtractions would overflow. Only the second belongs to a usable transition.
        _case_history(db, "2026-12-01", 1e308, (-1e308, _REQUESTED, _ACCEPTED), (0, _ACCEPTED, _REQUESTED),
                      (1e308, _REQUESTED, _ACCEPTED))
        _case_history(db, "2026-11-30", -1e308, (1e308, _REQUESTED, _ACCEPTED))

    result = build_mutated(tmp_path, monkeypatch, mutate_homecare=mutate)
    selected, previous = result["selected"], result["previous"]
    assert "協力薬局" not in selected["missing"]
    measured = rows_of(selected, "協力薬局・受諾までの時間")
    assert measured["時間を計測できた受諾"] == (1, "件")
    assert measured["登録から受諾の記録まで・中央値"] == (0, "時間")
    assert "協力薬局" in previous["missing"]
    assert "協力薬局・受諾までの時間" not in previous["sections"]
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize("at,before,after", [
    (5, "[]", _ACCEPTED), (5, _REQUESTED, "null"), (5, _ACCEPTED, "{"),
    ("bad", _REQUESTED, _ACCEPTED), (float("inf"), _REQUESTED, _ACCEPTED),
])
def test_cooperation_still_checks_later_audits_of_measured_cases(tmp_path, monkeypatch, at, before, after):
    def mutate(db):
        _case_history(db, "2026-11-30", 1, (2, _REQUESTED, _ACCEPTED), (3, _ACCEPTED, _REQUESTED),
                      (4, _REQUESTED, _ACCEPTED), (at, before, after))
        # No eligible update. Unused states and clocks do not make this period unreadable.
        _case_history(db, "2026-12-01", 1, ("bad", _ACCEPTED, "null"), ("bad", _REQUESTED, "{}"),
                      ("bad", _REQUESTED, '{"status":"other"}'))

    result = build_mutated(tmp_path, monkeypatch, mutate_homecare=mutate)
    selected, previous = result["selected"], result["previous"]
    assert "協力薬局" in previous["missing"]
    assert "協力薬局・受諾までの時間" not in previous["sections"]
    assert "協力薬局" not in selected["missing"]
    observed = rows_of(selected, "協力薬局・受諾までの時間")
    assert observed["時間を計測できた受諾"] == (0, "件")
    assert observed["登録から受諾の記録まで・中央値"] == (None, "時間")


def test_a_ledger_missing_some_pharmacy_tables_is_unread_not_empty(tmp_path, monkeypatch):
    """薬局の表が1つもない台帳だけが「該当なし」。一部だけが無いときは、読めなかった節として名前を出す（#1011）。"""
    result = build_mutated(tmp_path, monkeypatch,
                           mutate_homecare=lambda db: db.execute("DROP TABLE pharmacy_visit_record_revisions"))
    assert result["selected"]["missing"] == ["記録・報告書"]


def test_the_supply_forecast_checks_the_pharmacy_tables_once_for_all_patients(monkeypatch):
    """服用終了の見込みは、薬局の表の有無を患者ごとではなく1回だけ確かめる（#1011）。"""
    import pharmacy_expected
    import pharmacy_statistics

    periods = {"entries": [{"patient_id": 1, "target_id": 7, "version": 2, "base_date": "2026-12-03",
                            "end_date": "2026-12-19", "patient_end_date": "2026-12-19"}],
               "uncomputable": [{"patient_id": 2, "target_id": 8, "version": 1, "base_date": "2026-12-03"}]}
    monkeypatch.setattr(pharmacy_expected, "expectation_periods_many", lambda db, patient_ids: periods)
    db = sqlite3.connect(":memory:")
    hook = pharmacy_statistics.office_report["expectation_periods"]
    assert hook(db, {1, 2, 3}) is None
    db.execute("CREATE TABLE pharmacy_prescriptions(prescription_id INTEGER)")
    statements = []
    db.set_trace_callback(statements.append)
    assert hook(db, {1, 2, 3}) == {"medication_end": {"title": "最新処方の服用終了見込み", **periods}}
    assert sum("sqlite_master" in statement for statement in statements) == 1


def _drop_module_tables(db, prefix):
    names = [row[0] for row in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE ?", (prefix + "%",))]
    for name in names:
        db.execute(f'DROP TABLE "{name}"')


def _instruction_module(name, label, entries, uncomputable=()):
    import homecare_modules

    answer = {"instruction_deadline": {"title": "診療指示の期限", "entries": entries,
                                       "uncomputable": list(uncomputable)}}
    statistics = SimpleNamespace(office_report={"expectation_periods": lambda db, patient_ids: answer})
    return homecare_modules.Module(name, label, statistics=statistics)


def _instruction_entry(patient, target, version, end):
    return {"patient_id": patient, "target_id": target, "version": version, "base_date": "2026-12-01",
            "end_date": end, "patient_end_date": end}


def test_instruction_deadline_counts_documents_and_uncomputable_rows(tmp_path, monkeypatch):
    """複数の現行指示は患者数ではなく文書件数に表れ、計算不能は実測0と別に出る。"""
    import homecare_catalog

    entries = [_instruction_entry(1, 11, 1, "2026-12-14"), _instruction_entry(1, 11, 2, "2026-12-14"),
               _instruction_entry(1, 20, 1, "2026-12-10"), _instruction_entry(2, 11, 1, "2027-01-10")]
    monkeypatch.setitem(homecare_catalog.AVAILABLE, "clinic", _instruction_module("clinic", "合成診療", entries,
        [{"patient_id": 2, "target_id": 13, "version": 1, "base_date": "2026-12-01"}]))
    result = build_mutated(tmp_path, monkeypatch)
    rows = rows_of(result["current"], "診療指示の期限")
    assert rows["今日から7日間"] == (1, "人")
    assert rows["今日から7日間・文書"] == (2, "件")
    assert rows["今日から30日間"] == (2, "人")
    assert rows["今日から30日間・文書"] == (3, "件")
    assert rows["30日以内に終了・次回訪問が終了後または未定"] == (1, "人")
    assert rows["計算不能の患者"] == (1, "人")
    assert rows["計算不能の文書"] == (1, "件")


def test_expectation_report_does_not_depend_on_module_registration_order(tmp_path, monkeypatch):
    """2職種が同じ患者に別の期限を返しても、登録順を逆にしても人数と文書数は同じ。"""
    import homecare_catalog
    import homecare_modules

    def entries(first_day, second_day):
        return {
            "alpha": {"instruction_deadline": {"title": "甲の指示期限",
                       "entries": [_instruction_entry(1, "a", 1, first_day)], "uncomputable": []}},
            "zeta": {"instruction_deadline": {"title": "乙の指示期限",
                      "entries": [_instruction_entry(1, "z", 1, second_day)], "uncomputable": []}},
        }

    answers = entries("2026-12-18", "2026-12-26")
    outputs = []
    for order in (("alpha", "zeta"), ("zeta", "alpha")):
        for name in order:
            statistics = SimpleNamespace(office_report={"expectation_periods": lambda db, patient_ids, name=name: answers[name]})
            monkeypatch.setitem(homecare_catalog.AVAILABLE, name,
                                homecare_modules.Module(name, name, statistics=statistics))
        root = tmp_path / "-".join(order)
        root.mkdir()
        result = build_mutated(root, monkeypatch)
        outputs.append({title: rows_of(result["current"], title) for title in ("甲の指示期限", "乙の指示期限")})
        for name in order:
            del homecare_catalog.AVAILABLE[name]
    assert outputs[0] == outputs[1]
    assert outputs[0]["甲の指示期限"]["今日から7日間"] == (1, "人")
    assert outputs[0]["乙の指示期限"]["今日から7日間"] == (0, "人")
    assert outputs[0]["乙の指示期限"]["今日から14日間"] == (1, "人")


def test_clinic_only_ledger_has_no_pharmacy_forecast_heading(tmp_path, monkeypatch):
    """薬局の表を一度も持たない台帳では、0人の薬局見出しではなく診療側の意味だけを出す。"""
    import homecare_catalog

    monkeypatch.setitem(homecare_catalog.AVAILABLE, "clinic", _instruction_module(
        "clinic", "合成診療", [_instruction_entry(1, 11, 1, "2026-12-20")]))
    result = build_mutated(tmp_path, monkeypatch, mutate_homecare=lambda db: _drop_module_tables(db, "pharmacy_"))
    assert "診療指示の期限" in result["current"]["sections"]
    assert "最新処方の服用終了見込み" not in result["current"]["sections"]


def test_received_order_deadlines_use_valid_until_and_ignore_superseded_versions(tmp_path, monkeypatch):
    """受け取った指示書は valid_until の当日を含め、次の版へ移った古い版は現在の件数に入れない。"""
    import homecare_catalog
    import homecare_modules

    module = homecare_modules.Module(
        "clinic", "合成診療",
        received_kinds={"clinic.instruction": homecare_modules.ReceivedKind("診療指示", order=True, max_months=6)})
    monkeypatch.setitem(homecare_catalog.AVAILABLE, "clinic", module)

    def add_rows(db):
        db.execute("INSERT INTO organizations(organization_id,name,kind,created_at,updated_at) VALUES(1,'合成医院','medical',1,1)")
        rows = [
            (1, 1, "clinic.instruction", "2026-11-01", "2026-11-01", "2026-11-01", "2026-12-15", None, None),
            (2, 1, "clinic.instruction", "2026-12-01", "2026-12-01", "2026-12-01", "2026-12-14", 1, None),
            (3, 1, "clinic.instruction", "2026-12-02", None, None, None, None, None),
        ]
        db.executemany(
            "INSERT INTO received_documents(receipt_id,patient_id,kind,received_on,organization_id,organization_name,"
            "document_version,issued_on,valid_from,valid_until,file_id,supersedes,reverses,note,actor,created_at)"
            " VALUES(?,?,?,?,1,'合成医院','',?,?,?,NULL,?,?,'',1,1)",
            [(rid, patient, kind, received, issued, start, until, supersedes, reverses)
             for rid, patient, kind, received, issued, start, until, supersedes, reverses in rows])
        db.executemany("INSERT INTO received_orders(receipt_id,physician_name) VALUES(?, '合成医')", [(1,), (2,)])

    result = build_mutated(tmp_path, monkeypatch, mutate_homecare=add_rows)
    rows = rows_of(result["current"], "診療指示の期限")
    assert rows["今日から7日間"] == (1, "人")
    assert rows["今日から7日間・文書"] == (1, "件")
    assert rows["計算不能の患者"] == (1, "人")
    assert rows["計算不能の文書"] == (1, "件")


def test_a_malformed_expectation_entry_does_not_become_a_measured_zero(tmp_path, monkeypatch):
    """A defective module answer fails closed instead of silently looking like zero current work."""
    import homecare_catalog
    import homecare_modules

    broken = SimpleNamespace(office_report={"expectation_periods": lambda db, patient_ids: {
        "instruction_deadline": {"title": "診療指示の期限", "entries": [
            {"patient_id": 1, "target_id": 11, "version": 1, "base_date": "2026-12-01"}], "uncomputable": []}}})
    monkeypatch.setitem(homecare_catalog.AVAILABLE, "clinic",
                        homecare_modules.Module("clinic", "診療所", statistics=broken))
    result = build_mutated(tmp_path, monkeypatch)
    assert "診療指示の期限" not in result["current"]["sections"]
    assert "最新処方の服用終了見込み" in result["current"]["sections"]


def test_a_disabled_modules_deadlines_are_not_current_work(tmp_path, monkeypatch):
    """無効化した職種の保存済み文書は現在の期限見込みに混ぜず、有効な職種だけを数える。"""
    import homecare_catalog

    monkeypatch.setitem(homecare_catalog.AVAILABLE, "clinic", _instruction_module(
        "clinic", "合成診療", [_instruction_entry(1, 11, 1, "2026-12-20")]))
    disabled_root = tmp_path / "disabled"
    disabled_root.mkdir()
    disabled = build_mutated(disabled_root, monkeypatch, enabled_modules=("core", "pharmacy"))
    assert "診療指示の期限" not in disabled["current"]["sections"]
    active_root = tmp_path / "active"
    active_root.mkdir()
    active = build_mutated(active_root, monkeypatch, enabled_modules=("core", "pharmacy", "clinic"))
    assert rows_of(active["current"], "診療指示の期限")["今日から7日間"] == (1, "人")


def test_introduced_pharmacy_without_current_targets_is_a_measured_zero(tmp_path, monkeypatch):
    """薬局の表があるのに現行の対象がない場合は、見出しを消さず計算不能とも分けて0件と出す。"""
    def clear(db):
        db.execute("DELETE FROM pharmacy_prescription_lines")
        db.execute("DELETE FROM pharmacy_prescriptions")
    result = build_mutated(tmp_path, monkeypatch, mutate_homecare=clear)
    rows = rows_of(result["current"], "最新処方の服用終了見込み")
    assert rows["今日から7日間"] == (0, "人")
    assert rows["今日から7日間・文書"] == (0, "件")
    assert rows["計算不能の患者"] == (0, "人")


def test_pharmacy_forecast_uses_the_inclusive_end_day_without_a_core_conversion(tmp_path, monkeypatch):
    """12/3開始14日分は12/16終了。coreは翌日へ戻さず、患者と文書を別に数える。"""
    result = build_mutated(tmp_path, monkeypatch)
    rows = rows_of(result["current"], "最新処方の服用終了見込み")
    assert rows["今日から7日間"] == (1, "人")
    assert rows["今日から7日間・文書"] == (1, "件")
    assert rows["計算不能の患者"] == (0, "人")


def test_a_second_modules_visits_are_sorted_by_its_declaration(tmp_path, monkeypatch):
    import homecare_catalog
    import homecare_modules

    for name in ("before", "after"):
        (tmp_path / name).mkdir()
    before = build_mutated(tmp_path / "before", monkeypatch)
    received = []
    nursing = homecare_modules.Module(
        "nursing", "合成職種",
        visit_kinds={"nursing.routine": "合成の定期", "nursing.sudden_call": "合成の急な訪問", "nursing.errand": "合成の届け物"},
        regular_kinds=("nursing.routine",), urgent_kinds=("nursing.sudden_call",),
        record_kinds=("nursing.routine", "nursing.sudden_call"),
        statistics=SimpleNamespace(office_report={"documents": lambda r, db, done, *_: received.append(done)}))
    monkeypatch.setitem(homecare_catalog.AVAILABLE, "nursing", nursing)

    def add(db):
        db.executemany("INSERT INTO visits(visit_id,patient_id,staff_id,kind,visit_date,status,created_at,updated_at)"
                       " VALUES(?,1,1,?,'2026-12-04','done',1,1)",
                       [(21, "nursing.routine"), (22, "nursing.sudden_call"), (23, "nursing.errand")])

    after = build_mutated(tmp_path / "after", monkeypatch, mutate_homecare=add)
    was, now = (rows_of(result["selected"], "訪問日別の実績") for result in (before, after))
    assert now["実施"][0] == was["実施"][0] + 3
    assert now["定期訪問"][0] == was["定期訪問"][0] + 1
    assert now["緊急訪問・緊急共同指導"][0] == was["緊急訪問・緊急共同指導"][0] + 1
    title = "薬局の訪問記録・配薬のみを除く"
    assert rows_of(after["selected"], title) == rows_of(before["selected"], title)
    assert {21: "2026-12-04", 22: "2026-12-04"} in received
    assert all(set(done) <= {21, 22} for done in received)
    load, = (row for row in after["selected"]["tables"]["staff_load"] if row["staff_id"] == 1)
    assert load["emergency"] == 1

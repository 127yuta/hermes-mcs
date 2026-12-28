"""薬学的管理指導の計画: 下書き・確定の権限・版の履歴・見直しの期限 — 完全合成。"""
import pytest

import homecare_catalog
import homecare_records
import homecare_store
import pharmacy_care_plans as care_plans
from rx_testkit import line

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def world(db):
    pharmacist = homecare_records.create(db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]},
                                         actor=None, registry=REGISTRY)["staff_id"]
    clerical = homecare_records.create(db, "staff", {"name": "合成 事務", "qualifications": []},
                                       actor=pharmacist, registry=REGISTRY)["staff_id"]
    pid = homecare_records.create(db, "patient", {"name": "合成 患者", "phone": "0"}, actor=pharmacist, registry=REGISTRY)["patient_id"]
    return db, pharmacist, clerical, pid


def test_draft_confirm_and_revisions(world):
    db, pharmacist, clerical, pid = world
    # 下書きは事務も入力できる
    with homecare_store.transaction(db):
        plan = care_plans.create_tx(db, {"patient_id": pid, "disease": "合成の病", "management": "一包化",
                                         "frequency": "週1回"}, actor=clerical)
    assert care_plans.review_status(db, pid)["state"] == "draft_open"
    # 確定は薬剤師だけ
    with pytest.raises(ValueError, match="pharmacist_required"):
        with homecare_store.transaction(db):
            care_plans.confirm_tx(db, REGISTRY, plan["plan_id"], expected_version=plan["version"], actor=clerical)
    with homecare_store.transaction(db):
        confirmed = care_plans.confirm_tx(db, REGISTRY, plan["plan_id"], expected_version=plan["version"], actor=pharmacist)
    assert confirmed["status"] == "confirmed" and confirmed["confirmed_by"] == pharmacist
    assert len(care_plans.revisions(db, plan["plan_id"])) == 1
    status = care_plans.review_status(db, pid)
    assert status["state"] == "current" and status["deadline"]


def test_confirmed_plan_needs_revise(world):
    db, pharmacist, clerical, pid = world
    with homecare_store.transaction(db):
        plan = care_plans.create_tx(db, {"patient_id": pid}, actor=pharmacist)
    with homecare_store.transaction(db):
        confirmed = care_plans.confirm_tx(db, REGISTRY, plan["plan_id"], expected_version=plan["version"], actor=pharmacist)
    # 確定済みを直接 update しようとすると拒まれる
    with pytest.raises(homecare_store.Conflict):
        with homecare_store.transaction(db):
            care_plans.update_tx(db, plan["plan_id"], {"disease": "別の病"},
                                 expected_version=confirmed["version"], actor=pharmacist)
    # revise は下書きに戻し、再確定で版が積まれる
    with homecare_store.transaction(db):
        revised = care_plans.revise_tx(db, plan["plan_id"], {"disease": "別の病"}, expected_version=confirmed["version"],
                                       actor=clerical)
    assert revised["status"] == "draft"
    with homecare_store.transaction(db):
        care_plans.confirm_tx(db, REGISTRY, plan["plan_id"], expected_version=revised["version"], actor=pharmacist)
    versions = care_plans.revisions(db, plan["plan_id"])
    assert len(versions) == 2
    # 履歴は消せない（append-only）
    with pytest.raises(Exception):
        db.execute("DELETE FROM pharmacy_care_plan_revisions WHERE plan_id=?", (plan["plan_id"],))


def test_selected_confirmation_contents_and_version_are_bound(world):
    import pharmacy_api
    db, pharmacist, clerk, pid = world
    with homecare_store.transaction(db):
        plan = care_plans.create_tx(db, {"patient_id": pid, "consent_on": "2028-02-29",
                                         "management": "合成の原文"}, actor=clerk)
        other = care_plans.create_tx(db, {"patient_id": pid, "management": "別の計画"}, actor=clerk)
        first = care_plans.confirm_tx(db, REGISTRY, plan["plan_id"], expected_version=1, actor=pharmacist)
        care_plans.confirm_tx(db, REGISTRY, other["plan_id"], expected_version=1, actor=pharmacist)
    query = {"patient_id": str(pid), "id": str(plan["plan_id"]), "version": str(first["version"])}

    def read(params):
        return pharmacy_api.read(db, "care-plan-revisions", params, registry=REGISTRY)

    history = read(query)["revisions"]
    assert len(history) == 1 and "fields" not in history[0] and "snapshot_json" not in history[0]
    selected = {**query, "revision_id": str(history[0]["revision_id"])}
    assert read(selected)["revision"]["fields"]["management"] == "合成の原文"
    with pytest.raises(ValueError, match="not_found"):
        read({**selected, "id": str(other["plan_id"])})
    with pytest.raises(ValueError, match="not_found"):
        read({**selected, "patient_id": str(pid + 1)})
    with pytest.raises(ValueError, match="bad_request"):
        read({"id": selected["id"], "revision_id": selected["revision_id"]})
    with pytest.raises(homecare_store.Conflict):
        with homecare_store.transaction(db):
            care_plans.confirm_tx(db, REGISTRY, plan["plan_id"], expected_version=2, actor=pharmacist)
    with homecare_store.transaction(db):
        draft = care_plans.revise_tx(db, plan["plan_id"], {"management": "合成の変更"}, expected_version=2, actor=clerk)
    with pytest.raises(homecare_store.Conflict):
        read(selected)
    with pytest.raises(homecare_store.Conflict):
        pharmacy_api.read(db, "care-plan-review", query, registry=REGISTRY)
    assert draft["consent_on"] == "2028-02-29"  # 見直しで省いた欄は元の値を保つ。
    before = db.total_changes
    past = read({**selected, "version": str(draft["version"])})["revision"]
    assert db.total_changes == before
    assert (past["patient_id"], past["plan_id"]) == (pid, plan["plan_id"])
    assert past["version"] == 2 and past["fields"]["consent_on"] == "2028-02-29"
    assert past["fields"]["management"] == "合成の原文"
    assert len(care_plans.revisions(db, plan["plan_id"])) == 1
    with pytest.raises(homecare_store.Conflict):
        with homecare_store.transaction(db):
            care_plans.revise_tx(db, plan["plan_id"], {}, expected_version=3, actor=clerk)


def test_plan_draft_checks_the_operator_and_dates(world):
    db, pharmacist, clerk, pid = world
    with homecare_store.transaction(db):
        plan = care_plans.create_tx(db, {"patient_id": pid}, actor=clerk)
    with pytest.raises(ValueError, match="actor_required"):
        with homecare_store.transaction(db):
            care_plans.update_tx(db, plan["plan_id"], {}, expected_version=1, actor=None)
    for bad in ("2028-02-30", "20280229", "2028-W01-1", 2):
        with pytest.raises(homecare_records.InvalidFields):
            with homecare_store.transaction(db):
                care_plans.update_tx(db, plan["plan_id"], {"consent_on": bad}, expected_version=1, actor=pharmacist)
    assert care_plans.of_patient(db, pid)[0]["version"] == 1


def test_missing_plan_is_confirmation_needed(world):
    db, pharmacist, clerical, pid = world
    status = care_plans.review_status(db, pid)
    assert status["state"] == "missing" and status["label"] == "確認が必要"


def test_review_deadline_follows_the_site_day(world, monkeypatch):
    import homecare_visits
    db, pharmacist, clerical, pid = world
    with homecare_store.transaction(db):
        plan = care_plans.create_tx(db, {"patient_id": pid}, actor=pharmacist)
    with homecare_store.transaction(db):
        care_plans.confirm_tx(db, REGISTRY, plan["plan_id"], expected_version=plan["version"], actor=pharmacist)
    # 2026-01-31 23:30 JST is still 2026-01-31 at the site (14:30 UTC)
    db.execute("UPDATE pharmacy_care_plans SET confirmed_at=? WHERE plan_id=?", (1769869800.0, plan["plan_id"]))
    monkeypatch.setattr(homecare_visits, "site_today", lambda: "2026-02-21")
    status = care_plans.review_status(db, pid)
    assert status["deadline"] == "2026-02-28" and status["days"] == 7 and status["state"] == "due_soon"


@pytest.mark.parametrize("confirmed, deadline", [
    ("2026-07-31", "2026-08-31"),
    ("2026-03-31", "2026-04-30"),
    ("2028-01-31", "2028-02-29"),
    ("2026-12-30", "2027-01-30"),
])
def test_review_deadline_keeps_the_site_day_until_the_end_of_next_month(world, monkeypatch, confirmed, deadline):
    import datetime
    import homecare_visits
    db, pharmacist, _, pid = world
    with homecare_store.transaction(db):
        plan = care_plans.create_tx(db, {"patient_id": pid}, actor=pharmacist)
        care_plans.confirm_tx(db, REGISTRY, plan["plan_id"], expected_version=plan["version"], actor=pharmacist)
    stamp = datetime.datetime.fromisoformat(confirmed + "T00:30:00+09:00").timestamp()
    db.execute("UPDATE pharmacy_care_plans SET confirmed_at=? WHERE plan_id=?", (stamp, plan["plan_id"]))
    monkeypatch.setattr(homecare_visits, "site_today", lambda: deadline)
    status = care_plans.review_status(db, pid)
    assert status["deadline"] == deadline and status["days"] == 0 and status["state"] == "due_soon"


def test_care_plan_review_reads_the_comparison_without_writing(world):
    import pharmacy_api
    db, pharmacist, clerical, pid = world
    with homecare_store.transaction(db):
        plan = care_plans.create_tx(db, {"patient_id": pid, "disease": "合成の病"}, actor=pharmacist)
    answer = pharmacy_api.read(db, "care-plan-review", {"id": str(plan["plan_id"])}, registry=REGISTRY)
    assert answer["base"]["plan_id"] == plan["plan_id"]
    assert answer["prescription_diff"] == "処方は未登録です。"
    assert answer["record_highlights"] == []
    row = care_plans.current(db, pid) or care_plans.of_patient(db, pid)[0]
    assert row["version"] == plan["version"]


def test_visit_record_list_keeps_all_columns_and_plan_review_filters_only_by_creation_time(world):
    import homecare_visits as visits
    import pharmacy_api
    import pharmacy_records_reports as records_reports

    db, pharmacist, _, pid = world
    with homecare_store.transaction(db):
        plan = care_plans.create_tx(db, {"patient_id": pid}, actor=pharmacist)
        # 計画の作成と更新を分け、更新の前・同時・後に作られた記録を訪問日と違う順に入力する。
        since = care_plans.get(db, plan["plan_id"])["updated_at"] - 3
        db.execute("UPDATE pharmacy_care_plans SET created_at=?,updated_at=? WHERE plan_id=?",
                   (since - 3, since, plan["plan_id"]))
        by_day = {}
        for day, offset, status in ((2, -1, "draft"), (5, -2, "confirmed"), (4, 1, "draft"),
                                    (3, 0, "confirmed"), (1, 2, "confirmed")):
            visit = visits.create_tx(db, REGISTRY, {
                "patient_id": pid, "staff_id": pharmacist, "kind": "pharmacy.home_visit",
                "visit_date": f"2026-01-{day:02d}", "status": "done",
            }, actor=pharmacist)
            row = records_reports.create_tx(db, {
                "visit_id": visit["visit_id"], "patient_id": pid, "patient_specific": "合成の確認", "guidance": f"合成{day}",
            }, actor=pharmacist)
            rid = row["record_id"]
            if status == "confirmed":
                records_reports.confirm_tx(db, REGISTRY, rid, expected_version=row["version"], actor=pharmacist)
            db.execute("UPDATE pharmacy_visit_records SET created_at=? WHERE record_id=?", (since + offset, rid))
            stored = db.execute("SELECT * FROM pharmacy_visit_records WHERE record_id=?", (rid,)).fetchone()
            by_day[day] = {
                **stored, "visit_date": visit["visit_date"], "start_time": visit["start_time"],
                "actual_start_time": visit["actual_start_time"],
                "visit_kind": visit["kind"], "visit_status": visit["status"], "visit_version": visit["version"],
                "visit_created_at": visit["created_at"], "staff_id": pharmacist, "staff_name": visit["staff_name"],
            }
    listed = pharmacy_api.read(db, "visit-records", {"patient_id": str(pid)}, registry=REGISTRY)
    assert listed["records"] == [by_day[day] for day in (5, 4, 3, 2, 1)]
    review = pharmacy_api.read(db, "care-plan-review", {"id": str(plan["plan_id"])}, registry=REGISTRY)
    assert [(item["record_id"], item["status"], item["summary"]) for item in review["record_highlights"]] == [
        (by_day[4]["record_id"], "draft", "指導: 合成4"),
        (by_day[1]["record_id"], "confirmed", "指導: 合成1"),
    ]


def test_care_plan_review_says_no_regular_prescription_when_only_temporary_exist(world):
    import pharmacy_api
    import pharmacy_prescriptions as prescriptions
    db, pharmacist, clerical, pid = world
    prescriptions.create(db, {"patient_id": pid, "issued_on": "2026-01-10", "institution": "合成病院",
                              "prescription_kind": "temporary",
                              "lines": [line("合成頓服薬", form="2", times=3)]}, actor=pharmacist)
    with homecare_store.transaction(db):
        plan = care_plans.create_tx(db, {"patient_id": pid}, actor=pharmacist)
    answer = pharmacy_api.read(db, "care-plan-review", {"id": str(plan["plan_id"])}, registry=REGISTRY)
    assert answer["prescription_diff"] == "比較できる定期の処方がありません。"


def test_care_plan_review_reads_problems_and_pending_outcomes_only_when_requested(world):
    import homecare_api
    import pharmacy_api

    db, pharmacist, _, pid = world
    with homecare_store.transaction(db):
        plan = care_plans.create_tx(db, {"patient_id": pid}, actor=pharmacist)
    session = {"staff_id": pharmacist, "auth_method": "session", "resident": True}
    homecare_api.write(db, "pharmacy/problem.create", {
        "actor": pharmacist, "patient_id": pid,
        "values": {"title": "合成の残薬課題", "assessment": "服用忘れあり", "started_on": "2026-01-10",
                   "precision": "day", "assignee": pharmacist},
    }, registry=REGISTRY, allowed=None, actor_context=session)
    prop = homecare_api.write(db, "pharmacy/inquiry.save", {
        "actor": pharmacist,
        "values": {"patient_id": pid, "kind": "proposal", "category": "residual", "target_drug": "合成薬A",
                   "content": "合成の提案", "rationale": "合成の根拠", "channel": "phone", "to_whom": "合成医"},
    }, registry=REGISTRY, allowed=None, actor_context=session)["record"]
    homecare_api.write(db, "pharmacy/inquiry.send", {
        "actor": pharmacist, "id": prop["inquiry_id"], "expected_version": prop["version"],
        "sent_at": "2026-01-10T10:00",
    }, registry=REGISTRY, allowed=None, actor_context=session)

    before = db.total_changes
    standalone = pharmacy_api.read(db, "care-plan-review", {"id": str(plan["plan_id"])}, registry=REGISTRY)
    assert "problems" not in standalone and "pending_outcomes" not in standalone
    combined = pharmacy_api.read(db, "care-plan-review", {
        "id": str(plan["plan_id"]), "include_problems": "1", "include_outcomes": "1",
    }, registry=REGISTRY)
    assert len(combined["problems"]["items"]) == 1
    assert combined["problems"]["items"][0]["title"] == "合成の残薬課題"
    assert combined["pending_outcomes"]["count"] == 1
    assert combined["pending_outcomes"]["items"][0]["inquiry_id"] == prop["inquiry_id"]
    assert db.total_changes == before

"""月次の実績: 患者ごとの件数・異例の先頭出し・台帳の区分・確かめの印 — 完全合成。"""
import datetime

import pytest

import homecare_catalog
import homecare_monthly as monthly
import homecare_records
import homecare_store
import homecare_visits

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def world(tmp_path):
    db = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    actor = homecare_records.create(db, "staff", {"name": "合成 職員", "qualifications": ["pharmacy.pharmacist"]},
                                    actor=None, registry=REGISTRY)["staff_id"]
    pid = homecare_records.create(db, "patient", {"name": "合成 患者", "phone": "0"}, actor=actor, registry=REGISTRY)["patient_id"]
    yield db, actor, pid
    db.close()


def _month():
    return homecare_visits.site_today()[:7]


@pytest.mark.parametrize("allowed", [set(), {101}])
def test_restricted_launch_cannot_confirm_an_office_month_even_with_a_current_preview(world, allowed):
    import homecare_api

    db, actor, _ = world
    month = _month()
    view = monthly.review(db, REGISTRY, month)
    with pytest.raises(ValueError, match="project_not_allowed"):
        homecare_api.read(db, "monthly-review", {"month": month}, registry=REGISTRY, allowed=allowed)
    body = {"month": month, "hash": view["hash"], "expected_preview": view["revision"], "actor": actor}
    with pytest.raises(ValueError, match="project_not_allowed"):
        homecare_api.write(db, "monthly-review.mark", body, registry=REGISTRY, allowed=allowed)
    assert not monthly.review(db, REGISTRY, month)["reviewed"]
    assert not db.execute("SELECT 1 FROM audit_events WHERE kind='monthly.review'").fetchone()


def test_monthly_confirmation_detects_changes_and_excludes_cancellations_from_overlap(world):
    import homecare_api

    db, actor, pid = world
    day = homecare_visits.site_today()
    base = {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": day, "status": "planned"}
    first = homecare_visits.create(db, REGISTRY, {**base, "start_time": "09:00"}, actor=actor)
    homecare_visits.update(db, REGISTRY, first["visit_id"], {"status": "cancelled"},
                           expected_version=first["version"], actor=actor)
    second = homecare_visits.create(db, REGISTRY, {**base, "start_time": "13:00"}, actor=actor)
    initial = monthly.review(db, REGISTRY, day[:7])
    assert not any(row["code"] == "same_day_overlap" for row in initial["anomalies"])
    homecare_visits.update(db, REGISTRY, second["visit_id"], {"status": "done"},
                           expected_version=second["version"], actor=actor)

    def save(view):
        body = {"actor": actor, "month": day[:7], "hash": view["hash"], "expected_preview": view["revision"]}
        return homecare_api.write(db, "monthly-review.mark", body, registry=REGISTRY, allowed=None, mcs_patients=list)

    with pytest.raises(homecare_store.Conflict):
        save(initial)
    assert not db.execute("SELECT 1 FROM monthly_review_marks").fetchone()
    current = monthly.review(db, REGISTRY, day[:7])
    assert save(current)["done"]
    with pytest.raises(homecare_store.Conflict):
        save(current)
    assert monthly.review(db, REGISTRY, day[:7])["reviewed"]


def test_review_counts_and_anomalies(world):
    db, actor, pid = world
    month = _month()
    today = homecare_visits.site_today()
    visit = homecare_visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                                  "visit_date": today, "start_time": "10:00", "status": "planned"}, actor=actor)
    homecare_visits.update(db, REGISTRY, visit["visit_id"], {"status": "done"},
                           expected_version=visit["version"], actor=actor)
    # 過ぎた日の planned のまま
    past = (datetime.date.today() - datetime.timedelta(days=2)).isoformat()
    homecare_visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                          "visit_date": past, "start_time": "10:00", "status": "planned"}, actor=actor)
    result = monthly.review(db, REGISTRY, month)
    entry = next(row for row in result["patients"] if row["patient_id"] == pid)
    assert entry["done"] == 1 and entry["planned"] == 1
    assert any(a["code"] == "still_planned" for a in result["anomalies"])
    assert result["ledger_split"]["home"] == 1 and result["ledger_split"]["facility"] == 0
    assert result["tallies"]["by_staff"].get("合成 職員") == 1


def test_done_count_collision_with_the_unassigned_label_preserves_both_counts(world):
    db, actor, pid = world
    named = homecare_records.create(db, "staff", {"name": "未定", "qualifications": ["pharmacy.pharmacist"]},
                                    actor=actor, registry=REGISTRY)["staff_id"]
    day = homecare_visits.site_today()
    for start_time in ("09:00", "10:00"):
        homecare_visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": named, "kind": "pharmacy.home_visit",
                                              "visit_date": day, "start_time": start_time, "status": "done"}, actor=actor)
    # 旧い台帳や移行データには、現在の CHECK より前の担当なし実施済み行が残り得る。
    db.execute("PRAGMA ignore_check_constraints=ON")
    try:
        db.execute("INSERT INTO visits(patient_id,staff_id,kind,visit_date,start_time,status,note,version,created_at,updated_at) "
                   "VALUES(?,NULL,'pharmacy.home_visit',?,NULL,'done','',1,1.0,1.0)", (pid, day))
    finally:
        db.execute("PRAGMA ignore_check_constraints=OFF")
    result = monthly.review(db, REGISTRY, day[:7])
    by_staff = result["tallies"]["by_staff"]
    assert by_staff["未定"] == 1
    assert by_staff[f"未定（職員ID {named}）"] == 2
    assert sum(by_staff.values()) == 3


def test_review_mark_and_change_detection(world):
    db, actor, pid = world
    month = _month()
    today = homecare_visits.site_today()
    result = monthly.review(db, REGISTRY, month)
    monthly.mark_reviewed(db, month, result["hash"], actor=actor)
    assert monthly.review(db, REGISTRY, month)["reviewed"] is True
    homecare_visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                          "visit_date": today, "start_time": "11:00", "status": "planned"}, actor=actor)
    again = monthly.review(db, REGISTRY, month)
    assert again["reviewed"] is False and again["changed_since_review"] is True



def test_ledger_split_follows_the_residency_on_each_visit_day(world):
    db, actor, pid = world
    import homecare_facilities
    facility = homecare_facilities.create_facility(db, {"name": "合成施設", "address": "合成市1-1"}, actor=actor)
    month = "2026-03"
    homecare_facilities.start_residency(db, {"patient_id": pid, "facility_id": facility["facility_id"],
                                             "started_on": "2026-03-10"}, actor=actor)
    for day in ("2026-03-05", "2026-03-20"):
        visit = homecare_visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                                      "visit_date": day, "status": "planned"}, actor=actor)
        homecare_visits.update(db, REGISTRY, visit["visit_id"], {"status": "done"},
                               expected_version=visit["version"], actor=actor)
    split = monthly.review(db, REGISTRY, month)["ledger_split"]
    assert (split["home"], split["facility"]) == (1, 1)


@pytest.mark.parametrize("month, fingerprint, fields", [("2026-1", "0" * 24, ["month"]), ("2026-13", "0" * 24, ["month"]),
                                                        ("2026-01", "", ["hash"]), ("2026-01", "x" * 24, ["hash"])])
def test_marking_a_month_checks_the_month_and_the_fingerprint(world, month, fingerprint, fields):
    db, actor, _ = world
    with pytest.raises(homecare_records.InvalidFields) as error:
        with homecare_store.transaction(db):
            monthly.mark_reviewed(db, month, fingerprint, actor=actor)
    assert error.value.fields == fields


@pytest.mark.parametrize("planned", [None, "23:30"])
def test_monthly_preserves_schedule_and_overnight_actual_times(world, planned):
    db, actor, pid = world
    day = homecare_visits.site_today()
    actual = {"actual_start_time": "23:50", "actual_end_time": "00:15", "actual_end_next_day": 1}
    homecare_visits.create(db, REGISTRY, {
        "patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": day,
        "status": "done", "start_time": planned, **actual,
    }, actor=actor)
    visit, = monthly.review(db, REGISTRY, day[:7])["patients"][0]["visits"]
    assert visit["start_time"] == planned
    assert {key: visit[key] for key in actual} == actual


def _book(db, actor, pid, kind, day, **values):
    return homecare_visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": kind, "visit_date": day,
                                                 "start_time": "10:00", "status": "done", **values}, actor=actor)


def test_counts_cover_care_visits_while_checks_and_lists_keep_errands(world):
    db, actor, pid = world
    _book(db, actor, pid, "pharmacy.home_visit", "2026-03-10")
    errands = [kind for kind in REGISTRY.visit_kinds if homecare_visits.is_errand(kind)]
    assert "pharmacy.task.collection" in errands
    for kind in errands:
        _book(db, actor, pid, kind, "2026-03-10")
    late = _book(db, actor, pid, "pharmacy.task.contract", "2026-03-11", status="planned", staff_id=None)
    _book(db, actor, pid, "pharmacy.task.shortage", "2026-03-12", status="cancelled")

    result = monthly.review(db, REGISTRY, "2026-03")
    entry, = result["patients"]
    assert (entry["done"], entry["planned"], entry["cancelled"]) == (1, 0, 0)
    assert result["tallies"] == {
        "by_staff": {"合成 職員": 1}, "by_staff_detail": [{"staff_id": actor, "name": "合成 職員", "count": 1}],
        "by_week": {"2026-03-09": 1}, "by_kind": {REGISTRY.visit_kinds["pharmacy.home_visit"]: 1},
        "tasks": {"done": len(errands), "planned": 1, "cancelled": 1}}
    assert (result["ledger_split"]["home"], result["ledger_split"]["facility"]) == (1, 0)
    # An overdue or unassigned errand still needs attention, and its row is there to name it.
    assert [(item["code"], item["visit_id"]) for item in result["anomalies"]] == [
        ("still_planned", late["visit_id"]), ("unassigned", late["visit_id"])]
    assert len(entry["visits"]) == len(errands) + 3


def _collect(db, actor, visit_id, **values):
    import pharmacy_visit_tasks

    pharmacy_visit_tasks.save(db, visit_id, values, actor=actor,
                              expected_version=homecare_visits.visit(db, visit_id)["version"], expected_review=0)


@pytest.mark.parametrize("change", [{"actual_start_time": "10:05"}, {"status": "cancelled"}, {"staff_id": "other"},
                                    {"note": "合成の追記"}])
def test_payment_keeps_the_month_confirmed_and_a_visit_change_does_not(world, change):
    db, actor, pid = world
    other = homecare_records.create(db, "staff", {"name": "別の 職員", "qualifications": ["pharmacy.pharmacist"]},
                                    actor=actor, registry=REGISTRY)["staff_id"]
    visit_id = _book(db, actor, pid, "pharmacy.home_visit", "2026-03-10")["visit_id"]
    monthly.mark_reviewed(db, "2026-03", monthly.review(db, REGISTRY, "2026-03")["hash"], actor=actor)
    before = homecare_visits.visit(db, visit_id)["version"]
    _collect(db, actor, visit_id, collection="collected", method="cash")
    version = homecare_visits.visit(db, visit_id)["version"]
    assert version == before + 1
    result = monthly.review(db, REGISTRY, "2026-03")
    assert result["reviewed"] and not result["changed_since_review"]

    if "staff_id" in change:
        change = {"staff_id": other}
    elif "status" in change:
        _collect(db, actor, visit_id, collection="none", method="")  # A settled visit cannot be cancelled.
        version += 1
    homecare_visits.update(db, REGISTRY, visit_id, change, expected_version=version, actor=actor)
    result = monthly.review(db, REGISTRY, "2026-03")
    assert not result["reviewed"] and result["changed_since_review"]


def test_a_mark_saved_in_the_version_based_form_still_confirms_the_month(world):
    import hashlib

    db, actor, pid = world
    rows = [_book(db, actor, pid, "pharmacy.home_visit", "2026-03-10"),
            _book(db, actor, pid, "pharmacy.task.collection", "2026-03-11")]
    old = hashlib.sha256(";;".join(f"{row['visit_id']}|done|{row['version']}" for row in rows).encode()).hexdigest()[:24]
    monthly.mark_reviewed(db, "2026-03", old, actor=actor)
    result = monthly.review(db, REGISTRY, "2026-03")
    assert result["reviewed"] and not result["changed_since_review"] and result["hash"] != old
    homecare_visits.update(db, REGISTRY, rows[0]["visit_id"], {"start_time": "11:00"},
                           expected_version=rows[0]["version"], actor=actor)
    assert monthly.review(db, REGISTRY, "2026-03")["changed_since_review"]


def test_errands_are_counted_apart_from_visits_and_leave_the_confirmation_intact(world):
    db, actor, pid = world
    day = homecare_visits.site_today()

    def book(kind, status, start_time):
        return homecare_visits.create(db, REGISTRY, {
            "patient_id": pid, "staff_id": actor, "kind": kind, "visit_date": day, "start_time": start_time,
            "status": status}, actor=actor)

    book("pharmacy.home_visit", "done", "09:00")
    before = monthly.review(db, REGISTRY, day[:7])
    assert before["tallies"]["tasks"] == {"planned": 0, "done": 0, "cancelled": 0}
    monthly.mark_reviewed(db, day[:7], before["hash"], actor=actor)
    book("pharmacy.task.collection", "done", "11:00")
    book("pharmacy.task.collection", "planned", "12:00")
    book("pharmacy.task.contract", "cancelled", "13:00")

    after = monthly.review(db, REGISTRY, day[:7])
    entry, = after["patients"]
    assert (entry["done"], entry["planned"], entry["cancelled"]) == (1, 0, 0)
    assert after["ledger_split"] == before["ledger_split"]
    assert after["tallies"] == {**before["tallies"], "tasks": {"planned": 1, "done": 1, "cancelled": 1}}
    assert len(entry["visits"]) == 4
    assert [a["code"] for a in after["anomalies"]] == ["same_day_overlap", "same_day_overlap"]
    assert after["reviewed"] and not after["changed_since_review"]
    assert after["hash"] == before["hash"]

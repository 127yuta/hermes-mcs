"""訪問前の1枚（決まった並べ方） — 完全合成。推論は使わない。"""
import sqlite3

import pytest

import homecare_catalog
import homecare_store
import homecare_testkit
import pharmacy_previsit as previsit
import pharmacy_prescriptions as prescriptions
import pharmacy_records_reports as records_reports
from rx_testkit import line

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def world(db):
    return db, *homecare_testkit.staff_and_patient(db)




def _morning_dose(amount):
    return line("合成薬A", amount=amount, unit="mg", single=amount, per_day=1, usage="合成朝食後", days=14)


def test_diff_and_expected_and_carryover(world):
    db, actor, pid = world
    import homecare_visits as visits
    # 処方2件: 用量の変化がある（同じ処方元・定期）
    with homecare_store.transaction(db):
        prescriptions.create_tx(db, {"patient_id": pid, "issued_on": "2026-01-01", "institution": "合成病院",
                                             "prescription_kind": "regular",
                                             "lines": [_morning_dose("5")]},
                                        actor=actor)
        prescriptions.create_tx(db, {"patient_id": pid, "issued_on": "2026-01-15", "institution": "合成病院",
                                              "prescription_kind": "regular",
                                              "lines": [_morning_dose("10")]},
                                         actor=actor)
    sheet = previsit.sheet(db, pid)
    assert sheet["prescription_diff"]["state"] == "ok"
    assert any("変更" in item and "合成薬A" in item for item in sheet["prescription_diff"]["items"])
    assert len(sheet["prescription_diff"]["evidence"]) == 2
    assert sheet["expected_next"] is not None
    import pharmacy_api
    current = sheet["prescription_diff"]["evidence"][0]
    params = {"patient": pid, "id": current["prescription_id"]}
    assert pharmacy_api.read(db, "prescriptions", params)["items"][0]["version"] == current["version"]
    with pytest.raises(ValueError, match="not_found"):
        pharmacy_api.read(db, "prescriptions", {**params, "patient": pid + 1})
    # 確定した記録の持ち越し
    visit = visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                         "visit_date": "2026-01-20", "status": "done"}, actor=actor)
    with homecare_store.transaction(db):
        record = records_reports.create_tx(db, {"visit_id": visit["visit_id"], "patient_id": pid,
                                                "patient_specific": "合成の留意点", "leftover": "合成薬A 5錠"},
                                           actor=actor)
        records_reports.confirm_tx(db, REGISTRY, record["record_id"], expected_version=record["version"], actor=actor)
    sheet = previsit.sheet(db, pid)
    labels = [item["label"] for item in sheet["carryover"]["items"]]
    assert "前回の留意点" in labels and "前回の残薬" in labels
    assert sheet["carryover"]["evidence"]


def test_last_visit_uses_day_and_time_even_when_staff_entered_older_records_last(world):
    import homecare_visits as visits
    db, actor, pid = world
    for day, time in [("2026-01-02", "16:00"), ("2026-01-02", "11:30"), ("2026-01-01", "16:00")]:
        visit = visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                             "visit_date": day, "start_time": time, "status": "done"}, actor=actor)
        with homecare_store.transaction(db):
            row = records_reports.create_tx(db, {"patient_id": pid, "visit_id": visit["visit_id"],
                                                 "patient_specific": f"{day} {time}", "points": "合成の留意点"}, actor=actor)
            records_reports.confirm_tx(db, REGISTRY, row["record_id"], expected_version=row["version"], actor=actor)
    carry = previsit.sheet(db, pid)["carryover"]
    assert carry["evidence"][0]["start_time"] == "16:00"
    assert [item["text"] for item in carry["items"]] == ["2026-01-02 16:00", "合成の留意点"]


@pytest.mark.parametrize("status", ["confirmed", "draft"])
def test_sheet_reads_all_rows_but_only_copies_the_first_confirmed_record(world, status):
    db, actor, pid = world
    # 同時刻は訪問IDと記録IDの大小が逆。空欄の確定記録があっても、古い記録の文面を使わない。
    for visit_id, start, record_id, state, text in (
        (1, "10:00", 30, status, "合成の前回"),
        (2, "10:00", 20, status, ""),
        (3, None, 40, status, "合成の時刻未定"),
        (4, "11:00", 50, "draft", "合成の下書き"),
    ):
        homecare_testkit.old_row(db, "visits", visit_id=visit_id, patient_id=pid, staff_id=actor,
                                 kind="pharmacy.home_visit", visit_date="2026-01-02", start_time=start,
                                 status="done", version=visit_id + 5)
        homecare_testkit.old_row(db, "pharmacy_visit_records", record_id=record_id, visit_id=visit_id,
                                 patient_id=pid, status=state, patient_specific=text, version=visit_id + 1)
    seen, copied = [], []

    class CountedRow(sqlite3.Row):
        def keys(self):
            copied.append(self["record_id"])  # dict(row)
            return super().keys()

    def count_record(cursor, values):
        if {"record_id", "visit_version"} <= {column[0] for column in cursor.description}:
            row = CountedRow(cursor, values)
            seen.append(row["record_id"])
            return row
        return sqlite3.Row(cursor, values)

    db.row_factory = count_record
    carry = previsit.sheet(db, pid)["carryover"]
    assert seen == [50, 20, 30, 40]
    if status == "draft":
        assert copied == []
        assert carry == {"items": [], "state": "none", "evidence": []}
    else:
        assert copied == [20]
        assert carry == {"items": [], "state": "empty", "evidence": [
            {"record_id": 20, "visit_id": 2, "visit_date": "2026-01-02", "start_time": "10:00",
             "visit_status": "done", "visit_version": 7, "version": 3}]}


def test_empty_states_are_explicit(world):
    db, actor, pid = world
    sheet = previsit.sheet(db, pid)
    assert sheet["prescription_diff"]["state"] == "none"
    assert sheet["carryover"]["state"] == "none"
    assert sheet["note"]


def _rx(db, pid, actor, issued_on, institution, kind="regular", lines=None):
    return prescriptions.create(db, {"patient_id": pid, "issued_on": issued_on, "institution": institution,
                                     "prescription_kind": kind,
                                     "lines": lines or [_morning_dose("5")]},
                                actor=actor)


def test_sheet_compares_within_one_source_across_another_sources_noise(world):
    """合成A1→B1→A2: the sheet compares A2 against A1, never the newer B1 (#630, #931-A)."""
    db, actor, pid = world
    a1 = _rx(db, pid, actor, "2026-01-01", "合成A院")
    _rx(db, pid, actor, "2026-02-01", "合成Bクリニック", lines=[line("合成薬B", days=7)])
    a2 = _rx(db, pid, actor, "2026-03-01", "合成A院", lines=[_morning_dose("10")])
    diff = previsit.sheet(db, pid)["prescription_diff"]
    assert diff["state"] == "ok" and len(diff["evidence"]) == 2
    assert diff["evidence"][0]["prescription_id"] == a2["prescription_id"]
    assert diff["evidence"][1]["prescription_id"] == a1["prescription_id"]
    assert any("変更" in item for item in diff["items"])
    assert not any("合成薬B" in item for item in diff["items"])  # B1 makes no discontinuation candidate in A's course


def test_sheet_stops_comparing_when_the_same_source_predecessor_is_voided(world):
    db, actor, pid = world
    a1 = _rx(db, pid, actor, "2026-01-01", "合成A院")
    b1 = _rx(db, pid, actor, "2026-02-01", "合成Bクリニック")
    a2 = _rx(db, pid, actor, "2026-03-01", "合成A院")
    a1_now = prescriptions.prescription(db, a1["prescription_id"])
    prescriptions.void(db, a1["prescription_id"], "duplicate", "", expected_version=a1_now["version"], actor=actor)
    diff = previsit.sheet(db, pid)["prescription_diff"]
    assert diff["state"] == "no_same_source" and diff["items"] == []
    assert diff["unchosen"]["prescription_id"] == b1["prescription_id"]
    assert [row["prescription_id"] for row in diff["evidence"]] == [a2["prescription_id"]]


def test_sheet_states_for_first_and_unlinked(world):
    db, actor, pid = world
    first = _rx(db, pid, actor, "2026-01-01", "合成A院")
    assert previsit.sheet(db, pid)["prescription_diff"]["state"] == "first"
    unlinked = _rx(db, pid, actor, "2026-02-01", "")
    diff = previsit.sheet(db, pid)["prescription_diff"]
    assert diff["state"] == "unlinked" and diff["unchosen"]["prescription_id"] == first["prescription_id"]
    assert diff["evidence"][0]["prescription_id"] == unlinked["prescription_id"]


def test_sheet_skips_temporary_for_the_regular_course(world):
    db, actor, pid = world
    a1 = _rx(db, pid, actor, "2026-01-01", "合成A院")
    _rx(db, pid, actor, "2026-02-20", "合成A院", kind="temporary", lines=[line("合成頓服薬", form="2", times=3)])
    a2 = _rx(db, pid, actor, "2026-02-10", "合成A院", lines=[_morning_dose("10")])
    diff = previsit.sheet(db, pid)["prescription_diff"]
    assert diff["state"] == "ok"
    assert diff["evidence"][0]["prescription_id"] == a2["prescription_id"]
    assert diff["evidence"][1]["prescription_id"] == a1["prescription_id"]


def test_selected_visit_excludes_prescriptions_issued_after_that_visit(world):
    """12/1にA+B、12/7の訪問、12/12にAだけ: 訪問時点の1枚は12/12を今回にも根拠にも使わない。"""
    db, actor, pid = world
    import homecare_visits as visits
    import pharmacy_api
    first = _rx(db, pid, actor, "2026-12-01", "合成A院", lines=[line("合成薬A", days=14), line("合成薬B", days=14)])
    later = _rx(db, pid, actor, "2026-12-12", "合成A院", lines=[line("合成薬A", days=14)])
    target = visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                          "visit_date": "2026-12-07", "status": "planned"}, actor=actor)
    params = {"patient": str(pid), "part": "primary", "visit": str(target["visit_id"]),
              "visit_version": str(target["version"])}
    sheet = pharmacy_api.read(db, "previsit-sheet", params, registry=REGISTRY)["sheet"]
    diff = sheet["prescription_diff"]
    assert sheet["comparison_visit"]["visit_date"] == "2026-12-07"
    assert sheet["current_comparison_basis"] == {"prescription_id": later["prescription_id"], "version": later["version"]}
    assert diff["state"] == "first"
    assert [row["prescription_id"] for row in diff["evidence"]] == [first["prescription_id"]]
    assert not any("合成薬B" in item for item in diff["items"])
    diff_only = pharmacy_api.read(db, "previsit-sheet", {**params, "part": "prescription_diff"}, registry=REGISTRY)["sheet"]
    assert diff_only["comparison_visit"]["visit_id"] == target["visit_id"]
    assert diff_only["prescription_diff"] == diff

    current = previsit.sheet(db, pid)["prescription_diff"]
    assert [row["prescription_id"] for row in current["evidence"]] == [later["prescription_id"], first["prescription_id"]]
    assert any("合成薬B" in item for item in current["items"])


def test_selected_visit_does_not_fall_back_to_a_future_first_prescription(world):
    db, actor, pid = world
    import homecare_visits as visits
    later = _rx(db, pid, actor, "2026-12-12", "合成A院")
    target = visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                          "visit_date": "2026-12-07", "status": "planned"}, actor=actor)
    sheet = previsit.sheet(db, pid, target=target)
    diff = sheet["prescription_diff"]
    assert diff["state"] == "none_before_visit"
    assert diff["evidence"] == [] and diff["items"] == []
    assert sheet["current_comparison_basis"]["prescription_id"] == later["prescription_id"]
    assert previsit.sheet(db, pid)["prescription_diff"]["evidence"][0]["prescription_id"] == later["prescription_id"]


def test_selected_visit_distinguishes_temporary_only_and_late_entry_with_bounded_reads(world):
    import homecare_visits as visits
    import pharmacy_api

    db, actor, pid = world
    target = visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                          "visit_date": "2026-12-07", "status": "planned"}, actor=actor)
    params = {"patient": str(pid), "part": "prescription_diff", "visit": str(target["visit_id"]),
              "visit_version": str(target["version"])}
    later = _rx(db, pid, actor, "2026-12-08", "合成A院")

    def read(state):
        statements = []
        before = db.total_changes
        db.set_trace_callback(statements.append)
        try:
            sheet = pharmacy_api.read(db, "previsit-sheet", params, registry=REGISTRY)["sheet"]
        finally:
            db.set_trace_callback(None)
        assert db.total_changes == before
        assert sheet["current_comparison_basis"]["prescription_id"] == later["prescription_id"]
        diff = sheet["prescription_diff"]
        assert diff["state"] == state
        return [item["prescription_id"] for item in diff["evidence"]], len(statements)

    ids, initial = read("none_before_visit")
    assert not ids
    for day in ("07", "06", "05"):
        _rx(db, pid, actor, "2026-12-" + day, "合成A院", kind="temporary")
        assert read("temporary_only") == ([], initial)
    late = _rx(db, pid, actor, "2026-12-01", "合成A院")
    assert read("first")[0] == [late["prescription_id"]]


def test_visit_boundary_includes_same_day_separate_paper_but_not_the_next_day(world):
    db, actor, pid = world
    import homecare_visits as visits
    first = _rx(db, pid, actor, "2026-12-01", "合成A院", lines=[line("合成薬A", days=14), line("合成薬B", days=14)])
    same_day = _rx(db, pid, actor, "2026-12-07", "合成A院", lines=[line("合成薬A", days=14)])
    next_day = _rx(db, pid, actor, "2026-12-08", "合成A院", lines=[line("合成薬A", days=7)])
    target = visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                          "visit_date": "2026-12-07", "status": "planned"}, actor=actor)
    diff = previsit.sheet(db, pid, target=target)["prescription_diff"]
    assert [row["prescription_id"] for row in diff["evidence"]] == [same_day["prescription_id"], first["prescription_id"]]
    assert any("合成薬B" in item for item in diff["items"])
    assert all(row["prescription_id"] != next_day["prescription_id"] for row in diff["evidence"])
    assert previsit.sheet(db, pid)["prescription_diff"]["evidence"][0]["prescription_id"] == next_day["prescription_id"]


def test_target_diff_uses_the_exact_server_side_visit_identity(world):
    db, actor, pid = world
    import homecare_visits as visits
    import pharmacy_api
    target = visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                          "visit_date": "2026-12-07", "status": "planned"}, actor=actor)
    base = {"patient": str(pid), "part": "prescription_diff", "visit": str(target["visit_id"]),
            "visit_version": str(target["version"])}
    assert pharmacy_api.read(db, "previsit-sheet", base, registry=REGISTRY)["sheet"]["comparison_visit"]["visit_id"] == target["visit_id"]
    with pytest.raises(ValueError, match="not_found"):
        pharmacy_api.read(db, "previsit-sheet", {**base, "patient": str(pid + 100)}, registry=REGISTRY)
    with pytest.raises(homecare_store.Conflict):
        pharmacy_api.read(db, "previsit-sheet", {**base, "visit_version": str(target["version"] + 1)}, registry=REGISTRY)
    cancelled = visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                             "visit_date": "2026-12-07", "status": "cancelled"}, actor=actor)
    errand = visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.task.collection",
                                          "visit_date": "2026-12-07", "status": "planned"}, actor=actor)
    for row in (cancelled, errand):
        with pytest.raises(ValueError, match="not_found"):
            pharmacy_api.read(db, "previsit-sheet", {**base, "visit": str(row["visit_id"]),
                                                     "visit_version": str(row["version"])}, registry=REGISTRY)


def test_target_diff_sql_count_is_fixed_when_future_prescriptions_accumulate(world):
    db, actor, pid = world
    import homecare_visits as visits
    _rx(db, pid, actor, "2026-12-01", "合成A院")
    target = visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                          "visit_date": "2026-12-07", "status": "planned"}, actor=actor)

    def measured():
        queries = []
        db.set_trace_callback(queries.append)
        try:
            previsit.sheet(db, pid, primary=True, target=target)
        finally:
            db.set_trace_callback(None)
        return len([sql for sql in queries if sql.lstrip().upper().startswith("SELECT")])

    _rx(db, pid, actor, "2026-12-12", "合成A院")
    one_future = measured()
    for day in range(13, 20):
        _rx(db, pid, actor, f"2026-12-{day}", "合成A院")
    assert measured() == one_future


def test_target_diff_uses_issue_date_not_late_registration_order(world):
    db, actor, pid = world
    import homecare_visits as visits
    later = _rx(db, pid, actor, "2026-12-12", "合成A院")
    arrived_late = _rx(db, pid, actor, "2026-12-01", "合成A院")
    target = visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                          "visit_date": "2026-12-07", "status": "planned"}, actor=actor)
    diff = previsit.sheet(db, pid, target=target)["prescription_diff"]
    assert [row["prescription_id"] for row in diff["evidence"]] == [arrived_late["prescription_id"]]
    assert diff["evidence"][0]["prescription_id"] != later["prescription_id"]

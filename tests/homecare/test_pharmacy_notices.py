"""薬局のお知らせ（#627）: 既定では何も出さず、有効にした規則だけが期限どおりに要対応で出る — 完全合成。"""
import sqlite3
from unittest.mock import patch

import pytest

import homecare_facilities as facilities
import homecare_notices as notices
import homecare_visits as visits
import pharmacy_dispensing
import pharmacy_episodes
import pharmacy_notices
import pharmacy_prescriptions as prescriptions
import pharmacy_receipts
import pharmacy_supply
from homecare_store import transaction
from homecare_testkit import REGISTRY, patient, staff_and_patient
from rx_testkit import historical

OVERDUE, RUNOUT, NO_VISIT = pharmacy_notices.OVERDUE, pharmacy_notices.RUNOUT, pharmacy_notices.NO_VISIT
NO_NEXT = "core.no_next_visit"
ARRIVED, RECEIVED, STOPPED, NO_RECORD, UNCOMPUTABLE, FACILITY = (
    "明日までに見込み日が来る処方の記録", "処方箋を受け取り、処方が未入力", "処方の記録が止まっている",
    "処方の記録がない", "見込み日を計算できない", "施設の入居者（お知らせの対象外）")


@pytest.fixture
def world(db):
    return db, *staff_and_patient(db)


def _enable(db, *rules, grace=None):
    changed = {pharmacy_notices.SWITCHES[rule]: "true" for rule in rules}
    if grace is not None:
        changed[pharmacy_notices.GRACE] = str(grace)
    for key, value in changed.items():
        db.execute("INSERT INTO homecare_settings(key,module,value_json,updated_by,updated_at,created_at) "
                   "VALUES(?,'pharmacy',?,NULL,1,1)", (key, value))
    db.commit()


def _issue(db, actor, pid, issued_on, days, *, hospital="合成医院", kind="regular", started=None):
    line = {"drug_name": "合成薬", "days": days, "started_on": started}
    return historical(db, {"patient_id": pid, "institution": hospital, "issued_on": issued_on,
                           "prescription_kind": kind, "lines": [line]}, actor=actor)["prescription_id"]


def _visit(db, actor, pid, day, kind="pharmacy.home_visit", **values):
    return visits.create(db, REGISTRY, {"patient_id": pid, "kind": kind, "visit_date": day, "start_time": "10:00",
                                        **values}, actor=actor)


def _receive(db, actor, pid, day, institution=""):
    with transaction(db):
        return pharmacy_receipts.record_tx(db, {"patient_id": pid, "channel": "fax", "received_at": f"{day}T09:00",
                                                "institution": institution}, actor=actor)


def _rules(db, today):
    listed = notices.listing(db, REGISTRY, today)
    assert "unavailable" not in listed
    return [row["rule"] for row in listed["items"]]


def _tallies(db, today, **options):
    """Label → (rows, rows already recorded)."""
    return {tally["label"]: (len(tally["patients"]), sum(1 for row in tally["patients"] if row.get("recorded")))
            for tally in notices.listing(db, REGISTRY, today, **options).get("tallies", ())}


def test_the_default_settings_add_no_notice_and_no_count(world):
    db, actor, pid = world
    _issue(db, actor, pid, "2026-12-01", 7)
    listed = notices.listing(db, REGISTRY, "2026-12-20")
    assert [row["rule"] for row in listed["items"]] == [NO_NEXT]
    assert "tallies" not in listed and "unavailable" not in listed


@pytest.mark.parametrize("grace, today, overdue, stopped", [
    (None, "2026-12-14", False, False),  # 前日
    (None, "2026-12-15", False, False),  # 当日
    (None, "2026-12-16", False, False),  # 猶予の最終日
    (None, "2026-12-17", True, False),   # その翌日
    (None, "2026-12-30", True, False),   # 猶予＋14日
    (None, "2026-12-31", False, True),   # 猶予＋15日
    (5, "2026-12-20", False, False), (5, "2026-12-21", True, False), (5, "2027-01-03", True, False),
    (5, "2027-01-04", False, True),
    (14, "2026-12-29", False, False), (14, "2026-12-30", True, False),
    (14, "2027-01-12", True, False), (14, "2027-01-13", False, True)])
def test_the_overdue_rule_starts_after_the_grace_and_ends_fourteen_days_later(world, grace, today, overdue, stopped):
    db, actor, pid = world
    rx = _issue(db, actor, pid, "2026-12-01", 14)  # 見込み日 2026-12-15
    _enable(db, OVERDUE, grace=grace)
    listed = notices.listing(db, REGISTRY, today)
    found = [row for row in listed["items"] if row["rule"] == OVERDUE]
    assert bool(found) is overdue
    assert (STOPPED in _tallies(db, today)) is stopped
    if overdue:
        assert (found[0]["priority"], found[0]["due"], found[0]["key"]) == (
            "high", "2026-12-15", f"patient:{pid}/prescription:{rx}")
        assert "記録が見つかりません" in found[0]["detail"] and "交付日から計算" in found[0]["detail"]


def test_each_source_is_judged_by_its_own_date_and_a_new_prescription_answers_it(world):
    db, actor, pid = world
    _issue(db, actor, pid, "2026-12-01", 14)
    _issue(db, actor, pid, "2026-12-10", 28, hospital="別の合成医院")
    _enable(db, OVERDUE)
    rows = [row for row in notices.listing(db, REGISTRY, "2026-12-20")["items"] if row["rule"] == OVERDUE]
    assert len(rows) == 1 and rows[0]["detail"].startswith("合成医院の")
    _issue(db, actor, pid, "2026-12-18", 14)
    assert OVERDUE not in _rules(db, "2026-12-20")


def test_a_reason_only_record_does_not_hide_the_next_cycle(world):
    db, actor, pid = world
    _issue(db, actor, pid, "2026-12-01", 14)
    _enable(db, OVERDUE)
    row = next(row for row in notices.listing(db, REGISTRY, "2026-12-20")["items"] if row["rule"] == OVERDUE)
    notices.ack(db, {"notice_id": row["notice_id"], "note": "合成の理由", "_registry": REGISTRY, "today": "2026-12-20"},
                actor=actor)
    assert OVERDUE not in _rules(db, "2026-12-21")
    _issue(db, actor, pid, "2026-12-22", 7)  # 見込み日 2026-12-29
    assert OVERDUE in _rules(db, "2027-01-02")


def test_a_received_paper_is_counted_as_waiting_for_entry_never_as_missing(world):
    db, actor, pid = world
    _issue(db, actor, pid, "2026-12-01", 14)
    _enable(db, OVERDUE)
    early = _receive(db, actor, pid, "2026-12-01", "合成医院")  # 今の処方より新しくない受取
    assert OVERDUE in _rules(db, "2026-12-20")
    named = _receive(db, actor, pid, "2026-12-14", "合成医院")  # 未会計・処方は未入力
    assert OVERDUE not in _rules(db, "2026-12-20")
    assert _tallies(db, "2026-12-20")[RECEIVED] == (1, 0)
    with transaction(db):
        for receipt in (early, named):
            pharmacy_receipts.change_tx(db, "receipt.cancel", {"id": receipt["receipt_id"], "expected_version": 1,
                                                               "reason": "合成の取消"}, actor=actor)
    assert OVERDUE in _rules(db, "2026-12-20")
    _receive(db, actor, pid, "2026-12-14")  # 医療機関が空: どの処方元か決められない
    assert OVERDUE not in _rules(db, "2026-12-20")
    _receive(db, actor, pid, "2026-12-15", "未登録の合成医院")
    assert OVERDUE not in _rules(db, "2026-12-20")
    assert _tallies(db, "2026-12-20") == {"受取あり・処方元未照合": (1, 0)}


def test_a_paper_from_another_known_source_does_not_answer_this_one(world):
    db, actor, pid = world
    _issue(db, actor, pid, "2026-12-01", 14)
    _issue(db, actor, pid, "2026-12-01", 60, hospital="別の合成医院")
    _enable(db, OVERDUE)
    _receive(db, actor, pid, "2026-12-14", "別の合成医院")
    assert OVERDUE in _rules(db, "2026-12-20")


def test_voided_temporary_suspended_ended_and_facility_patients_stay_out(world):
    db, actor, pid = world
    _enable(db, OVERDUE, RUNOUT, NO_VISIT)
    voided = _issue(db, actor, pid, "2026-12-01", 14)
    prescriptions.void(db, voided, "duplicate", "", expected_version=1, actor=actor)
    temporary = patient(db, actor, name="合成 臨時")["patient_id"]
    _issue(db, actor, temporary, "2026-12-01", 14, kind="temporary")
    for status in ("suspended", "ended"):
        other = patient(db, actor, name=f"合成 {status}")["patient_id"]
        _issue(db, actor, other, "2026-12-01", 14)
        db.execute("UPDATE patients SET status=? WHERE patient_id=?", (status, other))
    resident = patient(db, actor, name="合成 入居")["patient_id"]
    _issue(db, actor, resident, "2026-12-01", 14)
    facility = facilities.create_facility(db, {"name": "合成ホーム"}, actor=actor)["facility_id"]
    db.execute("INSERT INTO patient_residencies(patient_id,facility_id,started_on) "
               "VALUES(?,?,'2026-01-01')", (resident, facility))
    db.commit()
    listed = notices.listing(db, REGISTRY, "2026-12-20")
    assert {row["rule"] for row in listed["items"]} == {NO_NEXT}
    assert {row["patient_id"] for row in listed["items"]} == {pid, temporary, resident}
    assert _tallies(db, "2026-12-20") == {NO_RECORD: (1, 0), UNCOMPUTABLE: (1, 0), FACILITY: (1, 0)}


def test_the_runout_rule_compares_with_the_next_planned_visit(world):
    db, actor, pid = world
    _issue(db, actor, pid, "2026-12-01", 14, started="2026-12-02")  # 切れる見込み 2026-12-16
    _enable(db, RUNOUT)
    assert _rules(db, "2026-12-05") == [NO_NEXT]  # 次の予定がない患者は core の規則に任せる
    visit = _visit(db, actor, pid, "2026-12-17")
    row = notices.listing(db, REGISTRY, "2026-12-05")["items"][0]
    assert (row["rule"], row["priority"], row["due"]) == (RUNOUT, "high", "2026-12-16")
    assert "服用開始日と日数から計算" in row["detail"] and "12月17日" in row["detail"]
    _visit(db, actor, pid, "2026-12-10", "pharmacy.task.collection")  # 集金では薬は届かない
    assert _rules(db, "2026-12-05") == [RUNOUT]
    visits.update(db, REGISTRY, visit["visit_id"], {"visit_date": "2026-12-16"}, expected_version=1, actor=actor)
    assert _rules(db, "2026-12-05") == []  # 訪問日を直すと残らない


def test_a_pharmacists_dates_lead_both_forecast_rules(world):
    db, actor, pid = world
    rx = _issue(db, actor, pid, "2026-12-01", 14)
    _visit(db, actor, pid, "2026-12-24")
    _enable(db, OVERDUE, RUNOUT)
    for kind, day in (("next", "2026-12-18"), ("runout", "2026-12-22")):
        pharmacy_supply.adjust(db, {"patient_id": pid, "kind": kind, "adjusted_on": day, "reason": "残薬があった",
                                    "basis_prescription_id": rx}, actor=actor, registry=REGISTRY)
    rows = {row["rule"]: row for row in notices.listing(db, REGISTRY, "2026-12-20")["items"]}
    assert {rule: row["due"] for rule, row in rows.items()} == {OVERDUE: "2026-12-18", RUNOUT: "2026-12-22"}
    assert all("薬剤師が直した日" in row["detail"] and "残薬" not in row["detail"] for row in rows.values())


def test_a_corrected_runout_keeps_the_notice_of_two_prescriptions_of_one_day(world):
    db, actor, pid = world
    _long, short = (_issue(db, actor, pid, "2026-12-01", days) for days in (14, 10))
    _enable(db, OVERDUE)

    def ids():
        return [row["notice_id"] for row in notices.listing(db, REGISTRY, "2026-12-20")["items"] if row["rule"] == OVERDUE]

    before = ids()
    pharmacy_supply.adjust(db, {"patient_id": pid, "kind": "runout", "adjusted_on": "2026-12-12", "reason": "残薬があった",
                                "basis_prescription_id": short}, actor=actor, registry=REGISTRY)
    assert len(before) == 1 and ids() == before, "連絡の記録はこの番号に結ばれている"


def test_a_prescription_without_a_visit_replaces_the_core_notice_of_that_patient_only(world):
    db, actor, pid = world
    other = patient(db, actor, name="合成 次郎")["patient_id"]
    _issue(db, actor, pid, "2026-12-01", 14)
    assert _rules(db, "2026-12-05") == [NO_NEXT, NO_NEXT]  # 無効な規則は抑制しない
    _enable(db, NO_VISIT)
    rows = notices.listing(db, REGISTRY, "2026-12-05")["items"]
    assert {(row["rule"], row["patient_id"]) for row in rows} == {(NO_VISIT, pid), (NO_NEXT, other)}
    row = next(row for row in rows if row["rule"] == NO_VISIT)
    assert row["supersedes"] == NO_NEXT and "記録が見つかりません" in row["detail"]
    with patch.object(pharmacy_notices, "rows", side_effect=sqlite3.OperationalError("synthetic")):
        failed = notices.listing(db, REGISTRY, "2026-12-05")
    assert [row["rule"] for row in failed["items"]] == [NO_NEXT, NO_NEXT]
    assert failed["unavailable"] == [{"module": "pharmacy", "label": "薬局"}]
    _visit(db, actor, pid, "2026-12-03", "pharmacy.delivery")
    assert NO_VISIT not in _rules(db, "2026-12-03")


def test_a_linked_visit_answers_the_prescription_whatever_its_date(world):
    db, actor, pid = world
    rx = _issue(db, actor, pid, "2026-12-05", 14)
    visit = _visit(db, actor, pid, "2026-12-04")
    _enable(db, NO_VISIT)
    assert NO_VISIT in _rules(db, "2026-12-05")
    db.execute("UPDATE visits SET cause='core.cause.rx_change',cause_ref=? WHERE visit_id=?",
               (f"prescription:{rx}", visit["visit_id"]))
    assert NO_VISIT not in _rules(db, "2026-12-05")
    version = prescriptions.prescription(db, rx)["version"]
    db.execute("UPDATE visits SET cause_ref=? WHERE visit_id=?",
               (f"record:pharmacy/prescription/{rx}/{version}", visit["visit_id"]))
    assert NO_VISIT not in _rules(db, "2026-12-05")
    db.execute("UPDATE visits SET cause=NULL,cause_ref=NULL WHERE visit_id=?", (visit["visit_id"],))
    with transaction(db):
        order = pharmacy_dispensing.from_registration_tx(db, prescriptions.prescription(db, rx), actor)
        episode = pharmacy_episodes.create_episode_tx(db, {"visit_id": visit["visit_id"]}, actor=actor)
        db.execute("UPDATE pharmacy_dispensing_orders SET episode_id=? WHERE order_id=?",
                   (episode["episode_id"], order["order_id"]))
    assert NO_VISIT not in _rules(db, "2026-12-05")
    db.execute("UPDATE pharmacy_dispensing_orders SET status='cancelled'")
    assert NO_VISIT in _rules(db, "2026-12-05")


def test_a_module_row_replaces_only_its_own_part_of_the_core_notice(db):
    """With several occupations the core notice is one per occupation; the other one's stays."""
    from types import SimpleNamespace
    actor, pid = staff_and_patient(db)

    def module(name, rows):
        return SimpleNamespace(name=name, label=name, visit_kinds={f"{name}.visit": "合成"}, notices={},
                               api=SimpleNamespace(notices=lambda conn, today: rows))

    row = {"rule": "alpha.rule", "patient_id": pid, "key": "synthetic", "supersedes": NO_NEXT}
    registry = SimpleNamespace(modules=[module("alpha", [row]), module("beta", [])], visit_kinds={})
    for name in ("alpha", "beta"):
        db.execute("INSERT INTO visits(patient_id,kind,visit_date,status,staff_id,created_at,updated_at) "
                   "VALUES(?,?,'2026-01-01','done',?,1,1)", (pid, f"{name}.visit", actor))
    keys = {(row["rule"], row["key"]) for row in notices.compute(db, registry, "2026-12-01")}
    assert keys == {("alpha.rule", "synthetic"), (NO_NEXT, f"patient:{pid}/beta")}


def test_arrivals_count_the_renewed_sources_and_follow_the_patient_scope(world):
    db, actor, pid = world
    waiting = patient(db, actor, name="合成 次郎")["patient_id"]
    for person in (pid, waiting):
        _issue(db, actor, person, "2026-12-01", 14)
    _issue(db, actor, pid, "2026-12-14", 28)
    _enable(db, OVERDUE)
    assert _tallies(db, "2026-12-13") == {}
    for today in ("2026-12-14", "2026-12-15", "2026-12-16"):
        assert _tallies(db, today) == {ARRIVED: (2, 1)}
    assert _tallies(db, "2026-12-15", patients=[waiting]) == {ARRIVED: (1, 0)}
    assert _tallies(db, "2026-12-15", patients=[]) == {}
    listed = notices.listing(db, REGISTRY, "2026-12-15")
    assert len(listed["items"]) == listed["counts"]["high"] == 2  # 件数はお知らせの数に足さない


def test_an_unreadable_setting_is_a_failed_read_not_zero(world):
    db, actor, pid = world
    _issue(db, actor, pid, "2026-12-01", 14)
    _enable(db, OVERDUE, grace=99)
    listed = notices.listing(db, REGISTRY, "2026-12-20")
    assert listed["unavailable"] == [{"module": "pharmacy", "label": "薬局"}]


def test_the_number_of_queries_does_not_grow_with_patients(world):
    db, actor, _pid = world
    _enable(db, OVERDUE, RUNOUT, NO_VISIT)

    def add(count):
        for _ in range(count):
            person = patient(db, actor)["patient_id"]
            _issue(db, actor, person, "2026-12-01", 14)
            _issue(db, actor, person, "2026-12-01", 7, hospital="別の合成医院")
            _receive(db, actor, person, "2026-12-01", "合成医院")
            _visit(db, actor, person, "2026-12-28")

    def queries():
        statements = []
        db.set_trace_callback(statements.append)
        try:
            listed = notices.listing(db, REGISTRY, "2026-12-20")
        finally:
            db.set_trace_callback(None)
        return len(statements), sum(row["rule"] in (OVERDUE, RUNOUT) for row in listed["items"])

    add(50)
    small, rows = queries()
    assert rows == 200
    add(250)
    assert queries() == (small, 1200)


def test_unverified_origins_and_pending_papers_are_not_missing_arrivals(world):
    db, actor, pid = world
    _enable(db, OVERDUE)
    _issue(db, actor, pid, "2026-12-01", 14, hospital="")
    imported, pending, first = [patient(db, actor)["patient_id"] for _ in range(3)]
    rx = _issue(db, actor, imported, "2026-12-01", 14)
    with transaction(db):
        db.execute("UPDATE pharmacy_prescriptions SET entry_method='import' WHERE prescription_id=?", (rx,))
    _issue(db, actor, pending, "2026-12-01", 14)
    _receive(db, actor, pending, "2026-12-14", "合成医院")
    _receive(db, actor, first, "2026-12-14", "合成医院")
    counts = {"処方元を確認できない": (1, 0), "処方の取込状況を確認できない": (1, 0), RECEIVED: (2, 0)}
    for day in ("2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17"):
        assert _tallies(db, day) == counts
        assert OVERDUE not in _rules(db, day)
    assert _tallies(db, "2026-12-15", patients=[first]) == {RECEIVED: (1, 0)}
    _receive(db, actor, imported, "2026-12-16", "合成医院")
    assert _tallies(db, "2026-12-17", patients=[imported]) == {RECEIVED: (1, 0)}


def test_runout_ack_is_bound_to_prescription_version_and_both_dates(world):
    db, actor, pid = world
    today = "2026-12-05"
    key = _issue(db, actor, pid, "2026-12-01", 14)
    _enable(db, RUNOUT)
    visit = _visit(db, actor, pid, "2026-12-17")

    def active():
        return [row["notice_id"] for row in notices.listing(db, REGISTRY, today)["items"] if row["rule"] == RUNOUT]

    def mark():
        notice, = active()
        notices.ack(db, {"notice_id": notice, "note": "合成の理由", "_registry": REGISTRY, "today": today}, actor=actor)
        assert not active()
        return notice

    original = mark()
    later = _visit(db, actor, pid, "2026-12-25")
    visits.update(db, REGISTRY, later["visit_id"], {"visit_date": "2026-12-26"}, expected_version=1, actor=actor)
    assert not active()
    visits.update(db, REGISTRY, visit["visit_id"], {"visit_date": "2026-12-20"}, expected_version=1, actor=actor)
    with pytest.raises(ValueError, match="not_found"):
        notices.ack(db, {"notice_id": original, "note": "合成の遅着", "_registry": REGISTRY, "today": today}, actor=actor)
    moved = mark()
    pharmacy_supply.adjust(db, {"patient_id": pid, "kind": "runout", "adjusted_on": "2026-12-13",
                                "reason": "合成の変更", "basis_prescription_id": key}, actor=actor, registry=REGISTRY)
    corrected = mark()
    prescriptions.void(db, key, "duplicate", "", expected_version=1, actor=actor)
    assert not active()
    prescriptions.restore(db, key, "合成の復元", expected_version=2, actor=actor)
    restored, = active()
    assert len({original, moved, corrected, restored}) == 4


def test_voided_link_suppresses_overdue_until_the_paper_is_reconciled(world):
    db, actor, pid = world
    today = "2026-12-20"
    _enable(db, OVERDUE)
    for source in ("合成A院", "合成B院"):
        _issue(db, actor, pid, "2026-12-01", 14, hospital=source)
    newer = _issue(db, actor, pid, "2026-12-19", 14, hospital="合成A院")
    for _ in range(2):
        paper = _receive(db, actor, pid, "2026-12-19")
        with transaction(db):
            pharmacy_receipts.link_tx(db, paper["receipt_id"], newer, expected_version=1, actor=actor)
    assert _rules(db, today).count(OVERDUE) == 1
    prescriptions.void(db, newer, "duplicate", "", expected_version=2, actor=actor)
    assert OVERDUE not in _rules(db, today)
    assert _tallies(db, today) == {"受取あり・処方元未照合": (1, 0)}
    prescriptions.restore(db, newer, "合成の復元", expected_version=3, actor=actor)
    assert _rules(db, today).count(OVERDUE) == 1
    assert "受取あり・処方元未照合" not in _tallies(db, today)


def test_runout_ack_follows_the_short_course_and_not_the_later_refill_on_the_same_day(world):
    db, actor, pid = world
    long, short = (_issue(db, actor, pid, "2026-12-01", days) for days in (14, 10))
    _visit(db, actor, pid, "2026-12-12")
    _enable(db, RUNOUT)
    today = "2026-12-05"

    def active():
        return [row["notice_id"] for row in notices.listing(db, REGISTRY, today)["items"] if row["rule"] == RUNOUT]

    original, = active()
    notices.ack(db, {"notice_id": original, "note": "合成の理由", "_registry": REGISTRY, "today": today}, actor=actor)
    assert not active()
    for key in (long, short):
        prescriptions.void(db, key, "duplicate", "", expected_version=1, actor=actor)
        assert not active()
        prescriptions.restore(db, key, "合成の復元", expected_version=2, actor=actor)
        if key == long:
            assert not active(), "最長の処方の版が変わっても、薬切れの根拠は変わらない"
    restored, = active()
    assert original != restored
    with pytest.raises(ValueError, match="not_found"):
        notices.ack(db, {"notice_id": original, "note": "合成の遅着", "_registry": REGISTRY, "today": today}, actor=actor)

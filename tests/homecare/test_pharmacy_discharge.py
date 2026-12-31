"""退院の延期・再入院・同名薬の引継ぎ（#929）。記録はすべて合成。"""
from contextlib import closing
from datetime import datetime
import sqlite3
import time
from unittest.mock import patch

import pytest

import homecare_auth
import homecare_links
import homecare_meetings
import homecare_sessions
import homecare_store
import homecare_testkit as kit
import pharmacy_api
import pharmacy_discharge as discharge
import pharmacy_prescriptions
import pharmacy_previsit
from rx_testkit import line
from site_time import JST


def _save(db, actor, patient, previous=None, *, header=None, allowed=None, **values):
    if header:
        values = {"state": "unchecked", "transition_id": header["root_id"], "transition_version": header["version"], **values}
    return pharmacy_api.write(db, "discharge.save", {
        "values": {"patient_id": patient, **values}, "root": previous and previous["root_id"],
        "expected_version": previous["version"] if previous else 0},
        actor=actor, registry=kit.REGISTRY, allowed=allowed)["record"]


def _read(db, patient, **params):
    return pharmacy_api.read(db, "discharge", {"patient": patient, **params}, registry=kit.REGISTRY)


def _at(when):
    return patch("time.time", return_value=datetime.fromisoformat(when).replace(tzinfo=JST).timestamp())


def _visit(db, actor, pid, day, *, kind="pharmacy.home_visit", status="done", **times):
    return kit.visits.create(db, kit.REGISTRY, dict(patient_id=pid, staff_id=actor, kind=kind,
                                                    visit_date=day, status=status, **times), actor=actor)


def _totals(item):
    return item["unchecked"], item["unassigned"], item["unknown"]


def test_d05_first_invalidating_version_before_during_or_after_completion(db):
    with _at("2025-01-01T08:00"):
        actor = kit.first_staff(db)["staff_id"]
    for when, unassigned, unknown in (("09:59:59", 1, 0), ("10:00:00", 0, 1), ("10:00:59", 0, 1), ("10:01:00", 0, 0)):
        with _at("2025-01-01T09:00"):
            pid = kit.patient(db, actor)["patient_id"]
            with homecare_store.transaction(db):
                meeting = homecare_meetings.create_tx(db, kit.REGISTRY, pid, {
                    "kind": "core.discharge_conference", "meeting_date": "2025-01-01"}, actor=actor)
            header = _save(db, actor, pid, hospital="合成病院", discharged_on="2025-01-01",
                           meeting_id=meeting["meeting_id"], meeting_version=1)
            rx = pharmacy_prescriptions.create(db, dict(patient_id=pid, issued_on="2025-01-01",
                                                        lines=[line(days=7)]), actor=actor)
            _save(db, actor, pid, header=header, drug="合成錠", state="confirmed", evidence="合成資料",
                  observed="合成錠", observed_source="合成職員", used="未使用", use_source="本人",
                  prescription_id=rx["prescription_id"], prescription_version=1, position=1)
            _save(db, actor, pid, header=header, drug="合成薬", state="excluded", reason="対象外")
            _visit(db, actor, pid, "2025-01-02", actual_start_time="09:30", actual_end_time="10:00")
        with _at("2025-01-02T" + when):
            pharmacy_prescriptions.void(db, rx["prescription_id"], "duplicate", "", expected_version=1, actor=actor)
        result = _read(db, pid)
        assert result["counts"] == {"pending": 1, "unassigned": 1}
        assert _totals(result["handoff_counts"][0]) == (0, unassigned, unknown)
        with _at("2025-01-02T" + when), homecare_store.transaction(db):
            homecare_meetings.update_tx(db, kit.REGISTRY, meeting["meeting_id"], {"place": "合成会場"},
                                        expected_version=1, actor=actor)
        before = _read(db, pid)
        # The confirmed line has two changed references but is counted just once.
        assert _totals(before["handoff_counts"][0]) == (0, 2 * unassigned, 2 * unknown)
        with _at("2025-01-03T09:00"):
            pharmacy_prescriptions.restore(db, rx["prescription_id"], "合成の取消訂正", expected_version=2, actor=actor)
            with homecare_store.transaction(db):
                homecare_meetings.update_tx(db, kit.REGISTRY, meeting["meeting_id"], {"place": "合成別室"},
                                            expected_version=2, actor=actor)
        after = _read(db, pid)
        assert after["counts"] == discharge.counts(db, pid) == {"pending": 2, "unassigned": 2}
        assert after["handoff_counts"] == before["handoff_counts"]


def test_d05_two_lines_unknown_at_the_first_visit_stay_apart_from_none_outstanding_today(db):
    """今日の未解決が0件でも、初回訪問の終了と同じ分に登録した2件は、当時の状態を確認できない件数として残る。"""
    with _at("2025-01-01T08:00"):
        actor = kit.first_staff(db)["staff_id"]
    for when, unknown in (("10:00:30", 2), ("10:01:00", 0)):
        with _at("2025-01-01T09:00"):
            pid = kit.patient(db, actor)["patient_id"]
            header = _save(db, actor, pid, hospital="合成病院", discharged_on="2025-01-01")
            visit = _visit(db, actor, pid, "2025-01-02", actual_start_time="09:30", actual_end_time="10:00")
        with _at("2025-01-02T" + when):
            for drug in ("合成薬甲", "合成薬乙"):
                _save(db, actor, pid, header=header, drug=drug, state="excluded", reason="合成理由")
        with _at("2025-01-03T09:00"):
            result = _read(db, pid)
        counted, = result["handoff_counts"]
        assert result["counts"] == {"pending": 0, "unassigned": 0}
        assert _totals(counted) == (0, 0, unknown)
        assert (counted["status"], counted["visit_id"], counted["visit_version"]) == ("minute", visit["visit_id"], visit["version"])


def test_d05_rollback_carries_access_end_without_a_dated_staff_change(db):
    with _at("2025-01-01T09:00"):
        actor, pid = kit.staff_and_patient(db)
        owner = kit.staff(db, actor)["staff_id"]
        first = _save(db, actor, pid, hospital="合成病院", discharged_on="2025-01-01", readmitted_on="2025-01-03")
        _save(db, actor, pid, header=first, drug="合成錠", owner_id=owner)
        _visit(db, actor, pid, "2025-01-02", actual_start_time="09:30", actual_end_time="10:00")
    assert _totals(_read(db, pid)["handoff_counts"][0]) == (1, 0, 0)
    with _at("2025-01-02T11:00"), closing(sqlite3.connect(":memory:", isolation_level=None)) as newer:
        db.backup(newer)
        newer.row_factory = sqlite3.Row
        kit.records.update(newer, "staff", owner, {"active": False}, expected_version=1, actor=actor, registry=kit.REGISTRY)
        homecare_sessions.carry_access_ends(db, newer)
    restored = _read(db, pid)
    assert restored["counts"] == {"pending": 1, "unassigned": 1}
    assert _totals(restored["handoff_counts"][0]) == (1, 0, 1)
    with _at("2025-01-04T09:00"):
        kit.records.update(db, "staff", owner, {"active": True}, expected_version=2, actor=actor, registry=kit.REGISTRY)
        second = _save(db, actor, pid, hospital="合成病院", discharged_on="2025-01-04")
        _save(db, actor, pid, header=second, drug="合成錠", owner_id=owner)
        _visit(db, actor, pid, "2025-01-04", actual_start_time="09:30", actual_end_time="10:00")
    assert [_totals(r) for r in _read(db, pid)["handoff_counts"]] == [(1, 0, 1), (1, 0, 0)]
    with _at("2025-01-04T10:00:30"):
        for version, active in ((3, False), (4, True)):
            kit.records.update(db, "staff", owner, {"active": active}, expected_version=version, actor=actor, registry=kit.REGISTRY)
    assert [_totals(r) for r in _read(db, pid)["handoff_counts"]] == [(1, 0, 1), (1, 0, 1)]


def test_d05_inquiry_correction_uses_record_time_and_original_line_after_readmission(db):
    def inquiry(op, **fields):
        return pharmacy_api.write(db, "inquiry." + op, fields, actor=actor, staff_id=actor, registry=kit.REGISTRY)["record"]

    with _at("2025-01-01T09:00"):
        actor, pid = kit.staff_and_patient(db)
        first = _save(db, actor, pid, hospital="合成病院", discharged_on="2025-01-01", readmitted_on="2025-01-03")
        draft = inquiry("save", values=dict(patient_id=pid, kind="inquiry", category="other", target_drug="合成錠",
                        content="合成照会", rationale="合成資料", channel="phone", to_whom="合成病院"))
        ident = draft["inquiry_id"]
        inquiry("send", id=ident, expected_version=1, sent_at="2025-01-01T08:00")
        reply = dict(id=ident, answered_at="2025-01-01T08:30", answer_source="合成病院")
        inquiry("answer", expected_version=2, answer="合成回答", **reply)
        med = _save(db, actor, pid, header=first, drug="合成錠", state="confirmed", instruction="合成指示",
                    evidence="合成資料", observed="合成錠", observed_source="合成職員", used="未使用", use_source="本人",
                    inquiry_id=ident, inquiry_version=3, reflection="合成記録")
        _visit(db, actor, pid, "2025-01-02")
    with _at("2025-01-02T09:00"):
        inquiry("answer", expected_version=3, answer="合成訂正", reason="合成理由", **reply)
    with _at("2025-01-04T09:00"):
        inquiry("withdraw", id=ident, expected_version=4, reason="合成取下げ")
        _save(db, actor, pid, med, header=first, drug="合成錠", state="excluded", reason="合成理由")
        second = _save(db, actor, pid, hospital="合成病院", discharged_on="2025-01-04")
        _save(db, actor, pid, header=second, drug="合成錠")
        _visit(db, actor, pid, "2025-01-05")
    result = _read(db, pid)
    assert result["counts"] == {"pending": 1, "unassigned": 1}
    assert [_totals(r) for r in result["handoff_counts"]] == [(0, 0, 1), (1, 1, 0)]


def test_d05_missing_inquiry_does_not_prove_the_line_was_unassigned(db):
    with _at("2025-01-01T09:00"):
        actor, pid = kit.staff_and_patient(db)
        header = _save(db, actor, pid, hospital="合成病院", discharged_on="2025-01-01")
        draft = pharmacy_api.write(db, "inquiry.save", {"values": dict(
            patient_id=pid, kind="inquiry", category="other", target_drug="合成錠",
            content="合成照会", rationale="合成資料", channel="phone", to_whom="合成病院")},
            actor=actor, staff_id=actor, registry=kit.REGISTRY)["record"]
        _save(db, actor, pid, header=header, drug="合成錠", state="excluded", reason="合成理由",
              inquiry_id=draft["inquiry_id"], inquiry_version=draft["version"])
        _visit(db, actor, pid, "2025-01-02", actual_start_time="09:30", actual_end_time="10:00")
    assert _totals(_read(db, pid)["handoff_counts"][0]) == (0, 0, 0)
    # Simulate a restored file whose linked inquiry could not be recovered.
    db.execute("PRAGMA foreign_keys=OFF")
    try:
        db.execute("DELETE FROM pharmacy_inquiries WHERE inquiry_id=?", (draft["inquiry_id"],))
    finally:
        db.execute("PRAGMA foreign_keys=ON")
    result = _read(db, pid)
    assert _totals(result["handoff_counts"][0]) == (0, 0, 1)
    assert result["counts"]["pending"] == 1


def test_d05_observation_targets_cancellation_and_reopened_visit(db):
    import pharmacy_home_observations
    import pharmacy_visit_tasks

    def observe(visit, key, targets, **changes):
        values = dict(patient_id=pid, visit_id=visit["visit_id"], visit_version=visit["version"])
        if not changes:
            values.update(source="direct", precision="day", observed_at="2025-01-01", place_kind="bag",
                          place="合成薬袋", timing="morning", result="set", targets=targets)
        body = dict(actor=actor, request_key=f"{int(time.time() * 1000)}-synthetic-handoff-{key}",
                    values=values, expected_version=int(bool(changes)), **changes)
        return pharmacy_api.write(db, "home-observation.save", body, actor=actor, staff_id=actor, registry=kit.REGISTRY)["record"]

    with _at("2025-01-01T09:00"):
        actor, pid = kit.staff_and_patient(db)
        header = _save(db, actor, pid, hospital="合成病院", discharged_on="2025-01-01")
        rx = pharmacy_prescriptions.create(db, dict(patient_id=pid, issued_on="2025-01-01", lines=[line(days=7)]), actor=actor)
        residual = pharmacy_api.write(db, "residual.save", dict(values=dict(patient_id=pid, drug_name="合成残薬")),
                                      actor=actor, registry=kit.REGISTRY)["record"]
        targets = pharmacy_api.read(db, "home-observations", {"patient": pid}, registry=kit.REGISTRY)["targets"]
        selected = [{k: t[k] for k in (*pharmacy_home_observations._IDS, "digest")} for t in targets]
        origin = _visit(db, actor, pid, "2025-01-01", status="planned")
        other = _visit(db, actor, pid, "2025-01-01", status="planned")
        saved = []
        for index, links in enumerate(([selected[0]], [selected[1]], [], [], [])):
            observation = observe(other if index == 3 else origin, index, links)
            saved.append(observation["observation_id"])
            _save(db, actor, pid, header=header, drug="合成錠", state="excluded", reason="合成理由",
                  observation_id=saved[-1], observation_version=1)
        _visit(db, actor, pid, "2025-01-02", actual_start_time="09:30", actual_end_time="10:00")
    with _at("2025-01-02T09:59:59"):
        pharmacy_prescriptions.void(db, rx["prescription_id"], "duplicate", "", expected_version=1, actor=actor)
        kit.visits.update(db, kit.REGISTRY, other["visit_id"], {"status": "cancelled"}, expected_version=1, actor=actor)
    with _at("2025-01-02T10:00:00"):
        pharmacy_api.write(db, "residual.remove", dict(item_key=residual["item_key"], expected_version=1, reason="合成理由"),
                           actor=actor, registry=kit.REGISTRY)
        observe(origin, "cancel", [], supersedes=saved[2], cancelled=True, reason="合成理由")
        pharmacy_visit_tasks.save(db, origin["visit_id"], {"paperwork": "done"}, actor=actor, expected_version=1, expected_review=None)
    with _at("2025-01-02T10:01:00"):
        kit.visits.update(db, kit.REGISTRY, other["visit_id"], {"status": "planned"}, expected_version=2, actor=actor)
        kit.visits.update(db, kit.REGISTRY, origin["visit_id"], {"visit_date": "2025-01-03"}, expected_version=2, actor=actor)
    result = _read(db, pid)
    assert result["counts"] == discharge.counts(db, pid) == {"pending": 4, "unassigned": 4}
    assert _totals(result["handoff_counts"][0]) == (0, 2, 2)


def test_d05_batched_reads_do_not_grow_with_the_number_of_links_or_visits(db):
    def read_count(expected):
        reads = []
        db.set_trace_callback(lambda sql: reads.append(1) if sql.lstrip().startswith(("SELECT", "WITH")) else None)
        try:
            result = _read(db, pid)
        finally:
            db.set_trace_callback(None)
        assert [_totals(r) for r in result["handoff_counts"]] == [(0, 0, 0)] * expected
        return len(reads)

    with _at("2025-01-01T08:00"):
        actor, pid = kit.staff_and_patient(db)
        for day in range(1, 9):
            date = f"2025-01-{day:02}"
            header = _save(db, actor, pid, hospital="合成病院", discharged_on=date)
            rx = pharmacy_prescriptions.create(db, dict(patient_id=pid, issued_on=date, lines=[line(days=7)]), actor=actor)
            owner = kit.staff(db, actor)["staff_id"]
            _save(db, actor, pid, header=header, drug="合成錠", state="excluded", reason="合成理由", owner_id=owner,
                  prescription_id=rx["prescription_id"], prescription_version=1, position=1)
            _visit(db, actor, pid, date, actual_start_time="09:30", actual_end_time="10:00")
            with _at("2025-01-09T09:00"):
                pharmacy_prescriptions.void(db, rx["prescription_id"], "duplicate", "", expected_version=1, actor=actor)
                pharmacy_prescriptions.restore(db, rx["prescription_id"], "合成の取消訂正", expected_version=2, actor=actor)
                kit.records.update(db, "staff", owner, {"active": False}, expected_version=1, actor=actor, registry=kit.REGISTRY)
                if day == 1:
                    single = read_count(1)
    assert read_count(8) == single > 0


def test_d05_missing_source_history_does_not_guess_from_the_current_edition(db):
    with _at("2025-01-01T09:00"):
        actor, pid = kit.staff_and_patient(db)
        header = _save(db, actor, pid, hospital="合成病院", discharged_on="2025-01-01")
        rx = pharmacy_prescriptions.create(db, dict(patient_id=pid, issued_on="2025-01-01", lines=[line(days=7)]), actor=actor)
        _save(db, actor, pid, header=header, drug="合成錠", state="excluded", reason="合成理由",
              prescription_id=rx["prescription_id"], prescription_version=1, position=1)
        _visit(db, actor, pid, "2025-01-02", actual_start_time="09:30", actual_end_time="10:00")
    # A legacy ledger may lack the edit that tells us when version 2 replaced version 1.
    with _at("2025-01-03T09:00"):
        db.execute("UPDATE pharmacy_prescriptions SET version=3,updated_at=? WHERE prescription_id=?",
                   (time.time(), rx["prescription_id"]))
    result = _read(db, pid)
    assert result["counts"] == {"pending": 1, "unassigned": 1}
    assert _totals(result["handoff_counts"][0]) == (0, 0, 1)


def test_d05_first_visit_uses_line_and_staff_versions_at_completion(db):
    with _at("2025-01-01T09:00"):
        actor, pid = kit.staff_and_patient(db)
        inactive, active = [kit.staff(db, actor, name=name)["staff_id"] for name in ("合成甲", "合成乙")]
        header = _save(db, actor, pid, hospital="合成病院", discharged_on="2025-01-01")
        line1 = _save(db, actor, pid, header=header, drug="合成錠", owner_id=actor)
        _save(db, actor, pid, header=header, drug="合成錠", owner_id=inactive)
        _save(db, actor, pid, header=header, drug="合成薬", owner_id=active)
        _save(db, actor, pid, header=header, drug="合成薬", state="different", difference="合成差分")
        _save(db, actor, pid, header=header, drug="合成薬", state="excluded", reason="合成理由")
    with _at("2025-01-02T09:50"):
        line2 = _save(db, actor, pid, line1, header=header, drug="合成錠")
        kit.records.update(db, "staff", inactive, {"active": False}, expected_version=1, actor=actor, registry=kit.REGISTRY)
        visit = _visit(db, actor, pid, "2025-01-02", actual_start_time="09:30", actual_end_time="10:00")
    before = _read(db, pid)
    assert before["counts"] == {"pending": 4, "unassigned": 3}
    with _at("2025-01-02T10:01"):
        _save(db, actor, pid, line2, header=header, drug="合成錠", owner_id=actor)
        _save(db, actor, pid, header=header, drug="合成薬", owner_id=actor)
        kit.records.update(db, "staff", inactive, {"active": True}, expected_version=2, actor=actor, registry=kit.REGISTRY)
        kit.records.update(db, "staff", active, {"active": False}, expected_version=1, actor=actor, registry=kit.REGISTRY)
    writes = db.total_changes
    after = _read(db, pid)
    assert after["counts"] == discharge.counts(db, pid) == {"pending": 5, "unassigned": 2}
    assert before["handoff_counts"] == after["handoff_counts"] == [
        dict(transition_id=header["root_id"], transition_version=1, counted_version=1, visit_id=visit["visit_id"], visit_version=1,
             status="minute", unchecked=3, unassigned=3, unknown=0)]
    assert "handoff_counts" not in _read(db, pid, history=header["root_id"])
    assert db.total_changes == writes


def test_d05_patient_actual_discharge_and_corrected_visit_only(db):
    with _at("2025-01-01T09:00"):
        actor, pid = kit.staff_and_patient(db)
        other = kit.patient(db, actor)["patient_id"]
        plan = _save(db, actor, pid, hospital="合成病院", planned_on="2025-01-01")
        _save(db, actor, pid, hospital="合成病院", cancelled_on="2025-01-01")
        assert _read(db, pid)["handoff_counts"] == []
        header = _save(db, actor, pid, plan, hospital="合成病院", discharged_on="2025-01-03")
        _save(db, actor, pid, header=header, drug="合成薬")
        _visit(db, actor, other, "2025-01-03")
        _visit(db, actor, pid, "2025-01-02")
        for kind in ("pharmacy.delivery", "pharmacy.online", "pharmacy.task.collection"):
            _visit(db, actor, pid, "2025-01-03", kind=kind)
        for status in ("planned", "cancelled"):
            _visit(db, actor, pid, "2025-01-03", status=status)
    waiting, = _read(db, pid)["handoff_counts"]
    assert (waiting["status"], waiting["unchecked"], waiting["unassigned"]) == ("awaiting_visit", 1, 1)
    visit = _visit(db, actor, pid, "2025-01-02", kind="pharmacy.emergency_visit")
    kit.visits.update(db, kit.REGISTRY, visit["visit_id"], {"visit_date": "2025-01-04"}, expected_version=1, actor=actor)
    _visit(db, actor, pid, "2025-01-05")
    assert _read(db, pid)["handoff_counts"] == [
        dict(transition_id=header["root_id"], transition_version=2, counted_version=2, visit_id=visit["visit_id"], visit_version=2,
             status="day", unchecked=1, unassigned=1, unknown=0)]
    _visit(db, actor, pid, "2025-01-04")
    assert _read(db, pid)["handoff_counts"][0]["status"] == "ambiguous_visit"


def test_d05_separates_readmission_next_discharge_and_late_registration(db):
    with _at("2025-01-01T09:00"):
        actor, pid = kit.staff_and_patient(db)
        _save(db, actor, pid, hospital="合成病院", discharged_on="2025-01-01", readmitted_on="2025-01-02")
        _save(db, actor, pid, hospital="合成病院", discharged_on="2025-01-03")
        _save(db, actor, pid, hospital="合成病院", discharged_on="2025-01-04")
        _visit(db, actor, pid, "2025-01-05")
    with _at("2025-01-10T10:00"):
        _save(db, actor, pid, hospital="合成病院", discharged_on="2025-01-06")
        _visit(db, actor, pid, "2025-01-07")
    counts = _read(db, pid)["handoff_counts"]
    assert [r["status"] for r in counts] == ["readmitted", "superseded", "day", "not_recorded"]
    assert [r["unchecked"] for r in counts] == [None, None, 0, None]
    _save(db, actor, pid, hospital="合成病院", discharged_on="2025-01-04")
    assert [r["status"] for r in _read(db, pid)["handoff_counts"][2:4]] == ["ambiguous_discharge"] * 2


def test_d05_earliest_actual_visit_precedes_later_header_and_line_revisions(db):
    with _at("2025-01-01T09:00"):
        actor, pid = kit.staff_and_patient(db)
        schedule = dict(hospital="合成病院", discharged_on="2025-01-01")
        header = _save(db, actor, pid, **schedule)
        med = _save(db, actor, pid, header=header, drug="合成錠")
        _visit(db, actor, pid, "2025-01-01", actual_start_time="16:00", actual_end_time="16:30")
        first = _visit(db, actor, pid, "2025-01-01", actual_start_time="10:00", actual_end_time="10:30")
    with _at("2025-01-01T11:00"):
        revised = _save(db, actor, pid, header, **schedule, support="合成支援")
        _save(db, actor, pid, med, header=revised, drug="合成錠", state="excluded", reason="合成理由")
    result = _read(db, pid)
    counted, = result["handoff_counts"]
    assert result["counts"] == {"pending": 0, "unassigned": 0}
    assert counted["visit_id"] == first["visit_id"]
    assert (counted["transition_version"], counted["counted_version"]) == (2, 1)
    assert (counted["unchecked"], counted["unassigned"]) == (1, 1)


def test_d05_unknown_day_order_and_next_day_completion(db):
    with _at("2025-01-01T11:00"):
        actor, pid = kit.staff_and_patient(db)
        header = _save(db, actor, pid, hospital="合成病院", discharged_on="2025-01-01")
        _save(db, actor, pid, header=header, drug="合成薬", state="excluded", reason="合成理由")
        header = _save(db, actor, pid, header, hospital="合成病院", discharged_on="2025-01-01")
        med = _save(db, actor, pid, header=header, drug="合成錠")
        visit = _visit(db, actor, pid, "2025-01-02")
    with _at("2025-01-02T23:55"):
        _save(db, actor, pid, med, header=header, drug="合成錠", owner_id=actor)
    with _at("2025-01-03T00:10:30"):
        _save(db, actor, pid, header=header, drug="合成薬")
    counts, = _read(db, pid)["handoff_counts"]
    assert (counts["unchecked"], counts["unassigned"], counts["unknown"]) == (0, 1, 1)
    kit.visits.update(db, kit.REGISTRY, visit["visit_id"], dict(actual_start_time="23:50", actual_end_time="00:10",
                       actual_end_next_day=True), expected_version=1, actor=actor)
    counts, = _read(db, pid)["handoff_counts"]
    assert (counts["unchecked"], counts["unassigned"], counts["unknown"]) == (1, 1, 1)


def test_d05_waiting_subtotal_never_inherits_prior_episode_or_uncertain_owner(db):
    with _at("2025-01-01T10:00"):
        actor, pid = kit.staff_and_patient(db)
        owner = kit.staff(db, actor)["staff_id"]
        header = _save(db, actor, pid, hospital="合成病院", discharged_on="2025-01-01")
        _save(db, actor, pid, header=header, drug="合成錠", owner_id=owner)
        _visit(db, actor, pid, "2025-01-02")
    with _at("2025-01-02T11:00"):
        kit.records.update(db, "staff", owner, {"active": False}, expected_version=1, actor=actor, registry=kit.REGISTRY)
    with _at("2025-01-03T10:00"):
        next_header = _save(db, actor, pid, hospital="合成病院", discharged_on="2025-01-03")
        _save(db, actor, pid, header=next_header, drug="合成錠", owner_id=actor)
    result = _read(db, pid)
    past, waiting = result["handoff_counts"]
    assert result["counts"] == {"pending": 2, "unassigned": 1}
    assert (past["unchecked"], past["unassigned"], past["unknown"]) == (1, 0, 1)
    assert (waiting["status"], waiting["unchecked"], waiting["unassigned"]) == ("awaiting_visit", 1, 0)
    _visit(db, actor, pid, "2025-01-03")
    uncertain = _read(db, pid)["handoff_counts"][1]
    assert uncertain["status"] == "unknown_time" and uncertain["unchecked"] is None


def test_d01_d03_schedule_is_versioned_and_readmission_is_separate(db):
    actor, pid = kit.staff_and_patient(db)
    values = dict(hospital="合成病院", planned_on="2026-12-22", received_on="2026-12-20", document="合成指示", document_version=1)
    first = _save(db, actor, pid, **values)
    medicine = _save(db, actor, pid, header=first, drug="合成錠", state="excluded", reason="持参していない")
    assert discharge.counts(db, pid)["pending"] == 0
    second = _save(db, actor, pid, first, **(values | dict(document_version=2, planned_on="2026-12-24")))
    with pytest.raises(homecare_store.Conflict):
        _save(db, actor, pid, second, **values)
    with pytest.raises(homecare_store.Conflict):
        _save(db, actor, pid, medicine, header=first, drug="合成錠")
    with pytest.raises(homecare_store.Conflict):
        _save(db, actor, pid, first, **values)
    third = _save(db, actor, pid, second, **(values | dict(document_version=2, planned_on="2026-12-24", readmitted_on="2026-12-25")))
    new = _save(db, actor, pid, hospital="合成病院")
    with pytest.raises(homecare_store.Conflict):
        _save(db, actor, pid, medicine, header=new, drug="合成錠")
    _save(db, actor, pid, header=new, drug="合成錠")
    rows = _read(db, pid)["items"]
    assert {r["transition_id"] for r in rows if r["transition_id"]} == {first["root_id"], new["root_id"]}
    assert [row["stale"] for row in rows if row["transition_id"] == first["root_id"]] == [1]
    assert [r["version"] for r in _read(db, pid, history=third["root_id"])["history"]] == [3, 2, 1]
    assert discharge.counts(db, pid) == {"pending": 2, "unassigned": 2}


def test_d02_d04_d05_unanswered_then_answered_is_not_resolution(db):
    actor, pid = kit.staff_and_patient(db)
    clerk = kit.staff(db, actor)["staff_id"]
    header = _save(db, clerk, pid, hospital="合成病院", family_wish="合成の希望")
    paper = _save(db, clerk, pid, header=header, drug="合成錠")
    values = dict(drug="合成錠", instruction="合成新規格", evidence="合成資料 第2版", observed="合成旧規格",
                  observed_source="合成薬剤師の訪問", used="未使用", use_source="家族の申告", remaining="0", unit="錠",
                  contact="合成病院に電話、不通", difference="規格が異なる", state="inquiring")
    with pytest.raises(ValueError, match="pharmacist_required"):
        _save(db, clerk, pid, paper, header=header, **values)
    query = _save(db, actor, pid, paper, header=header, **values)
    assert pharmacy_previsit.sheet(db, pid)["discharge"] == {"pending": 1, "unassigned": 1}
    values.update(answer="合成の回答", owner_id=actor)
    answered = _save(db, actor, pid, query, header=header, **values)
    assert _read(db, pid)["counts"] == {"pending": 1, "unassigned": 0}
    values.update(state="confirmed")
    with pytest.raises(ValueError, match="invalid_fields"):
        _save(db, actor, pid, answered, header=header, **values)
    values.update(reflection="合成の記録")
    with homecare_auth.bounded("nonclinical_write"), pytest.raises(ValueError, match="auth_required"):
        _save(db, actor, pid, answered, header=header, **values)
    confirmed = _save(db, actor, pid, answered, header=header, **values)
    assert discharge.counts(db, pid) == {"pending": 0, "unassigned": 0}
    history = _read(db, pid, history=confirmed["root_id"])["history"]
    assert history[0]["details"]["remaining"] == "0" and history[-1]["details"]["remaining"] == ""
    assert history[1]["previous_id"] == query["entry_id"]
    with pytest.raises(sqlite3.IntegrityError, match="append_only"):
        db.execute("DELETE FROM pharmacy_discharge_entries")
    assert db.execute("SELECT count(*) FROM audit_events WHERE kind='pharmacy.discharge.save'").fetchone()[0] == 5


def test_discharge_prescription_revisions_scope_and_other_patient(db):
    actor, pid = kit.staff_and_patient(db)
    other = kit.patient(db, actor)["patient_id"]
    homecare_links.link(db, pid, 11, actor=actor)
    homecare_links.link(db, other, 12, actor=actor)
    header = _save(db, actor, pid, hospital="合成病院")
    rx = pharmacy_prescriptions.create(db, {"patient_id": pid, "issued_on": "2026-12-15",
                                             "lines": [line("合成錠", days=14)]}, actor=actor)
    link = dict(prescription_id=rx["prescription_id"], prescription_version=rx["version"], position=1)
    with pytest.raises(ValueError, match="project_not_allowed"):
        _save(db, actor, pid, header=header, drug="合成錠", allowed={12}, **link)
    with pytest.raises(ValueError, match="project_not_allowed"):
        pharmacy_api.read(db, "discharge", {"patient": pid}, allowed={12}, registry=kit.REGISTRY)
    assert not _read(db, other, history=header["root_id"])["history"]
    foreign = _save(db, actor, other, hospital="合成病院")
    with pytest.raises(homecare_store.Conflict):
        _save(db, actor, other, header=foreign, drug="合成錠", **link)
    _save(db, actor, pid, header=header, drug="合成錠", state="excluded", reason="重複", **link)
    assert discharge.counts(db, pid)["pending"] == 0
    pharmacy_prescriptions.void(db, rx["prescription_id"], "duplicate", "", expected_version=rx["version"], actor=actor)
    assert discharge.counts(db, pid)["pending"] == 1
    assert _read(db, pid)["items"][0]["stale"]


def test_discharge_migration_reopen_and_rollback(tmp_path):
    core, module = kit.REGISTRY.modules
    older = kit.through(module, "discharge_entries", tmp_path / "previous", before=True)
    path = tmp_path / "synthetic.db"
    db = homecare_store.connect(path, (core, older))
    actor, pid = kit.staff_and_patient(db)
    db.close()
    cut = kit.through(module, "discharge_entries", tmp_path / "bad")
    migration = cut.migrations / "0053_discharge_entries.sql"
    migration.write_text(migration.read_text() + "\nINSERT INTO nonexistent VALUES(1);\n")
    with pytest.raises(sqlite3.Error):
        homecare_store.connect(path, (core, cut))
    with sqlite3.connect(path) as held:
        assert not held.execute("SELECT 1 FROM sqlite_master WHERE name='pharmacy_discharge_entries'").fetchone()
    db = homecare_store.connect(path, kit.REGISTRY.modules)
    _save(db, actor, pid, hospital="合成病院")
    db.close()
    db = homecare_store.connect(path, kit.REGISTRY.modules)
    assert len(_read(db, pid)["items"]) == 1
    db.close()


def test_conference_and_post_are_version_bound_and_do_not_load_with_sheet(db):
    from types import SimpleNamespace

    actor, pid = kit.staff_and_patient(db)
    with homecare_store.transaction(db):
        meeting = homecare_meetings.create_tx(db, kit.REGISTRY, pid, {
            "kind": "core.discharge_conference", "meeting_date": "2026-12-21",
            "discharge_planned_on": "2026-12-23"}, actor=actor)
    calls = []
    binding = "synthetic-edition"

    def posts(patient, pairs, *, full=False):
        assert patient == pid and pairs in (None, [(11, 7)])
        calls.append(full)
        return {"state": "ok", "posts": [dict(project_id=11, message_id=7, binding=binding, content_hash="synthetic",
                posted_at_ts=1798359000, text="合成の原文" if full else "合成の抜粋")]}

    context = dict(registry=kit.REGISTRY, care_events=SimpleNamespace(patient_posts=posts))

    def save(**values):
        return pharmacy_api.write(db, "discharge.save", dict(values=dict(patient_id=pid, **values),
                                  expected_version=0), actor=actor, **context)["record"]

    def read(**params):
        return pharmacy_api.read(db, "discharge", dict(patient=pid, **params), **context)

    options = read(sources="1")
    assert options["meetings"][0]["meeting_id"] == meeting["meeting_id"]
    source = options["posts"]["items"][0]
    ref = {k: source[k] for k in ("kind", "source_id", "row_key", "source_version")}
    with _at("2026-12-27T09:00"):
        header = save(hospital="合成病院", discharged_on="2026-12-27", meeting_id=meeting["meeting_id"],
                      meeting_version=meeting["version"], post=ref)
        line = dict(transition_id=header["root_id"], transition_version=1, state="excluded", reason="合成対象外", drug="合成薬")
        save(**line)
        _visit(db, actor, pid, "2026-12-27", actual_start_time="10:00", actual_end_time="10:30")
    calls.clear()
    assert pharmacy_previsit.sheet(db, pid)["discharge"] == {"pending": 0, "unassigned": 0, "verify_posts": 1}
    assert not calls
    with _at("2026-12-27T11:00"):
        current = read()
    assert current["counts"]["pending"] == 0
    assert _totals(current["handoff_counts"][0]) == (0, 0, 1)
    assert read(post=header["root_id"], version=1)["text"] == "合成の原文"
    binding = "synthetic-correction"
    with _at("2026-12-27T11:00"):
        revised = read()
    assert revised["counts"]["pending"] == 1
    assert revised["handoff_counts"] == current["handoff_counts"]
    assert "post" not in revised["items"][-1]["details"]
    with pytest.raises(homecare_store.Conflict):
        save(**line)
    with pytest.raises(homecare_store.Conflict):
        read(post=header["root_id"], version=1)
    binding = "synthetic-edition"
    with homecare_store.transaction(db):
        homecare_meetings.update_tx(db, kit.REGISTRY, meeting["meeting_id"], {"discharge_planned_on": "2026-12-27"},
                                    expected_version=meeting["version"], actor=actor)
    assert read()["counts"]["pending"] == discharge.counts(db, pid)["pending"] == 1
    with pytest.raises(homecare_store.Conflict):
        save(**line)
    with pytest.raises(ValueError, match="actor_required"):
        pharmacy_api.write(db, "discharge.save", dict(values=dict(patient_id=pid, hospital="合成病院"),
                           expected_version=0), actor=actor, staff_id=actor + 1, **context)


def test_late_reply_and_cancelled_schedule_do_not_resolve_next_transition(db):
    import homecare_visits

    actor, pid = kit.staff_and_patient(db)

    def inquiry(op, **payload):
        return pharmacy_api.write(db, "inquiry." + op, payload, actor=actor, staff_id=actor,
                                  registry=kit.REGISTRY)["record"]

    hospital = "合成病院"
    initial = _save(db, actor, pid, hospital=hospital, planned_on="2026-12-21")
    draft = inquiry("save", values=dict(patient_id=pid, kind="inquiry", category="other", target_drug="合成錠A",
                     content="旧規格の扱い", rationale="合成の根拠", channel="phone", to_whom="合成の第一病棟"))
    asked = inquiry("send", id=draft["inquiry_id"], expected_version=draft["version"], sent_at="2026-12-20T10:00")
    first = _save(db, actor, pid, header=initial, drug="合成錠A", state="inquiring", difference="旧規格が自宅に残る",
                  inquiry_id=asked["inquiry_id"], inquiry_version=asked["version"])
    postponed = _save(db, actor, pid, initial, hospital=hospital, planned_on="2026-12-23")
    cancelled = _save(db, actor, pid, postponed, hospital=hospital, planned_on="2026-12-23", cancelled_on="2026-12-22")
    with pytest.raises(ValueError, match="invalid_fields"):
        _save(db, actor, pid, cancelled, hospital=hospital, cancelled_on="2026-12-22", discharged_on="2026-12-23")
    later = _save(db, actor, pid, hospital=hospital, discharged_on="2026-12-26")
    homecare_visits.create(db, kit.REGISTRY, dict(patient_id=pid, staff_id=actor, kind="pharmacy.home_visit",
                           visit_date="2026-12-26", status="done"), actor=actor)
    second = _save(db, actor, pid, header=later, drug="合成錠A", state="different",
                   difference="残数が異なる", contact="合成の第二病棟")

    def current():
        return {r["root_id"]: r for r in _read(db, pid)["items"]}

    original = current()
    inquiry("answer", id=asked["inquiry_id"], expected_version=asked["version"], answered_at="2026-12-27T09:00",
            answer="最初の退院への回答", answer_source="合成の第一病棟")
    revised = current()
    old, new = revised[first["root_id"]], revised[second["root_id"]]
    assert old["stale"] and old["inquiry_target"] == "合成の第一病棟" and not old["inquiry_answer"]
    assert old["details"]["difference"] == "旧規格が自宅に残る"
    assert new == original[second["root_id"]] and new["state"] == "different" and not new["inquiry_id"]
    assert discharge.counts(db, pid) == {"pending": 2, "unassigned": 2}
    history = _read(db, pid, history=initial["root_id"])["history"]
    assert [(r["details"]["planned_on"], r["details"]["cancelled_on"]) for r in history] == [
        ("2026-12-23", "2026-12-22"), ("2026-12-23", ""), ("2026-12-21", "")]
    assert _read(db, pid, history=first["root_id"])["history"][0]["inquiry_target"] == "合成の第一病棟"
    confirm = dict(drug="合成錠A", instruction="合成指示", evidence="合成資料", observed="旧規格", observed_source="職員",
                   used="未使用", use_source="家族", reflection="元の記録", state="confirmed",
                   inquiry_id=asked["inquiry_id"], inquiry_version=asked["version"] + 1)
    with pytest.raises(homecare_store.Conflict):
        _save(db, actor, pid, second, header=later, **confirm)
    assert current()[second["root_id"]] == new
    owners = _read(db, pid, observations=later["root_id"], version=1)["inquiry_owners"]
    assert owners == [dict(inquiry_id=asked["inquiry_id"], transition_id=initial["root_id"], root_id=first["root_id"])]
    # A superseded link still belongs to the original row. It cannot be transferred by detaching it.
    _save(db, actor, pid, first, header=cancelled, state="different", drug="合成錠A", difference="退院を延期")
    with pytest.raises(homecare_store.Conflict):
        _save(db, actor, pid, second, header=later, **confirm)
    # A duplicate saved by an earlier build remains in history, without borrowing the other row's answer.
    db.execute("""INSERT INTO pharmacy_discharge_entries(patient_id,original_id,previous_id,version,transition_id,
        transition_version,state,inquiry_id,inquiry_version,details,actor_staff_id,created_at)
        VALUES(?,?,?,2,?,1,'confirmed',?,?,'{}',?,1)""",
        (pid, second["root_id"], second["entry_id"], later["root_id"], asked["inquiry_id"], confirm["inquiry_version"], actor))
    wrong = current()[second["root_id"]]
    assert wrong["inquiry_mismatch"] and wrong["stale"] and not wrong["inquiry_answer"]
    assert discharge.counts(db, pid)["pending"] == 2

"""訪問の実績が後からそろう場合も、各回の確認と全体印を区別する。"""
from contextlib import closing
import sqlite3

import homecare_api
import homecare_carryovers
import homecare_records as records
import homecare_store
from homecare_store import Conflict
import homecare_testkit as kit
import homecare_visits
from test_pharmacy_onsite_checks import _body, _change, _check_use, _context, _read, _reject, _setup, _two_uses, _write


def _later(db, first, day="2026-12-03"):
    visit = homecare_visits.create(db, kit.REGISTRY, dict(
        patient_id=first["patient"], staff_id=first["actor"], kind="pharmacy.home_visit",
        start_time="18:00", visit_date=day), actor=first["actor"])
    return dict(first, visit=visit["visit_id"], version=visit["version"])


def _summary(db, params):
    item, = homecare_carryovers.for_patient(db, params["patient"])
    return item


def _night(db, *, second_first=False, start="00:30"):
    first, _ = _two_uses(db)
    _check_use(db, first, 0)
    second = _later(db, first)
    _check_use(db, second, 1)
    assert _summary(db, second)["state"] == "checked"
    if second_first:
        second = _change(db, second, status="done", actual_start_time=start, actual_end_time="02:00")
    first = _change(db, first, status="done", actual_start_time="23:00",
                    actual_end_time="01:00", actual_end_next_day=True)
    if not second_first:
        second = _change(db, second, status="done", actual_start_time=start, actual_end_time="02:00")
    return first, second


def test_first_overnight_completion_invalidates_overlap_once(db):
    first, second = _night(db)
    item = _summary(db, second)
    assert item["state"] == "open" and item["recheck"]
    noon, evening = _read(db, second)["items"]
    assert not noon.get("action") and noon["recheck"] and evening["action"] == "checked"
    _change(db, first, actual_end_time="00:15")
    assert _summary(db, second)["recheck"] and not _read(db, second)["items"][0].get("action")
    assert db.execute("SELECT COUNT(*) FROM visit_carryover_rechecks").fetchone()[0] == 1


def test_overnight_end_must_be_strictly_earlier(db):
    _, second = _night(db, second_first=True, start="01:00")
    assert _summary(db, second)["recheck"]


def test_proven_overnight_order_retains_the_mark(db):
    _, second = _night(db, second_first=True, start="01:01")
    assert _summary(db, second)["state"] == "checked" and not _read(db, second)["items"]


def _same_day(db):
    first, _ = _two_uses(db)
    noon = _check_use(db, first, 0)
    first = _change(db, first, status="done", actual_start_time="09:00", actual_end_time="09:30")
    second = _later(db, first, "2026-12-02")
    evening = _check_use(db, second, 1)
    rows = _read(db, second)["items"]
    assert not any(r.get("can_complete") for r in rows)
    with _reject(Conflict):
        _write(db, second, _body(second, rows[1], action="complete", note="まだ順序が不明"))
    second = _change(db, second, status="done", actual_start_time="18:00", actual_end_time="18:45")
    eligible, = (r for r in _read(db, second)["items"] if r.get("can_complete"))
    assert eligible["check_id"] == evening["check_id"] and _summary(db, second)["state"] == "open"
    return first, second, eligible, {noon["check_id"], evening["check_id"]}


def test_same_day_explicit_closure_replays_without_repeating_checks(db):
    first, second, row, ids = _same_day(db)
    count = db.execute("SELECT COUNT(*) FROM pharmacy_onsite_checks").fetchone()[0]
    with _reject(records.InvalidFields):
        _write(db, second, _body(second, row, action="complete", note=""))
    body = _body(second, row, action="complete", note="昼と夕を確認")
    db.execute("""CREATE TEMP TRIGGER fail_link BEFORE INSERT ON pharmacy_onsite_mark_checks
                  BEGIN SELECT RAISE(ABORT,'synthetic'); END""")
    with _reject(sqlite3.IntegrityError):
        _write(db, second, body)
    assert not _summary(db, second)["marks"]
    db.execute("DROP TRIGGER fail_link")
    record = _write(db, second, body)["record"]
    assert record["action"] == "complete" and record["version"] == row["version"]
    assert record["check_id"] == row["check_id"] and _write(db, second, body)["record"] == record
    with _reject(Conflict):
        _write(db, second, _body(second, row, action="complete", note="二重操作"))
    assert _summary(db, second)["state"] == "checked" and not _read(db, second)["items"]
    assert db.execute("SELECT COUNT(*) FROM pharmacy_onsite_checks").fetchone()[0] == count
    assert {r[0] for r in db.execute("SELECT check_id FROM pharmacy_onsite_mark_checks WHERE mark_id=?",
                                     (record["mark_id"],))} == ids
    _change(db, first, actual_end_time="09:35")
    assert _summary(db, second)["recheck"]


def test_another_check_reopened_before_closure_conflicts(db):
    first, second, row, _ = _same_day(db)
    prior = _read(db, first)["items"][0]
    _write(db, first, _body(first, prior, action="reopen", note="昼を再確認"))
    with _reject(Conflict):
        _write(db, second, _body(second, row, action="complete", note="前の表示"))
    assert not _summary(db, second)["marks"] and not db.execute("SELECT 1 FROM pharmacy_onsite_mark_checks").fetchone()


def test_task_and_completion_preserve_checks_but_time_correction_does_not(db):
    first, _ = _two_uses(db)
    _check_use(db, first, 0)
    saved = homecare_api.write(db, "pharmacy/visit-tasks.save", dict(
        id=first["visit"], actor=first["actor"], expected_version=first["version"],
        values={"paperwork": "done"}), **_context(first))["record"]
    first = _change(db, dict(first, version=saved["version"]), status="done",
                    actual_start_time="11:00", actual_end_time="11:30")
    second = _later(db, first)
    for params in (first, second):
        noon, evening = _read(db, params)["items"]
        assert noon["action"] == "checked" and noon["note"] == "昼を確認" and not evening.get("action")
    first = _change(db, first, actual_end_time="11:35")
    first = _change(db, first, actual_end_time="11:30")
    for params in (first, second):
        assert not _read(db, params)["items"][0].get("action")


def test_upgrade_rechecks_existing_overlap_once_and_preserves_backup(tmp_path):
    core, pharmacy = kit.REGISTRY.modules
    old = kit.through(pharmacy, "onsite_visit_order", tmp_path / "old", before=True)
    path, backup = tmp_path / "upgrade.db", tmp_path / "before.db"
    with closing(homecare_store.connect(path, (core, old))) as db:
        _, second = _night(db)
        assert _summary(db, second)["state"] == "checked"
        with closing(sqlite3.connect(backup)) as copy:
            db.backup(copy)
    for _ in range(2):
        with closing(homecare_store.connect(path, kit.REGISTRY.modules)) as db:
            assert _summary(db, second)["recheck"]
            assert db.execute("SELECT count(*) FROM visit_carryover_rechecks").fetchone()[0] == 1
            assert not db.execute("PRAGMA foreign_key_check").fetchall()
    with _reject(RuntimeError):
        homecare_store.connect(path, (core, old)).close()
    with closing(homecare_store.connect(backup, (core, old))) as db:
        assert _summary(db, second)["state"] == "checked"
        assert not db.execute("SELECT 1 FROM visit_carryover_rechecks").fetchone()


def _planned_second_visit(db, methods, reason=""):
    first, _ = _two_uses(db)
    second = _later(db, first, "2026-12-02")
    row = _read(db, second)["items"][0]
    plan = _write(db, second, _body(second, row, action="plan", methods=methods, reason=reason))["record"]
    noon = _check_use(db, first, 0)
    evening = _check_use(db, second, 1)
    first = _change(db, first, status="done", actual_start_time="09:00", actual_end_time="09:30")
    pending, checked = _read(db, second)["items"]
    assert pending["action"] == "plan" and not checked.get("can_complete")
    second = _change(db, second, status="done", actual_start_time="18:00", actual_end_time="18:45")
    return first, second, plan, noon, evening


def test_earlier_confirmation_covers_the_matching_preplanned_use(db):
    first, second, plan, noon, evening = _planned_second_visit(db, ["self"])
    a, b = _read(db, second)["items"]
    assert a["action"] == "checked" and a["previous_day"] == "2026-12-02" and a["version"] == plan["version"]
    assert b["can_complete"] and b["check_id"] == evening["check_id"]
    assert _summary(db, second)["state"] == "open"
    body = _body(second, b, action="complete", note="昼と夕を確認")
    record = _write(db, second, body)["record"]
    assert _write(db, second, body)["record"] == record
    assert {r[0] for r in db.execute("SELECT check_id FROM pharmacy_onsite_mark_checks WHERE mark_id=?",
                                     (record["mark_id"],))} == {noon["check_id"], evening["check_id"]}
    _change(db, first, actual_end_time="09:35")
    assert _summary(db, second)["recheck"]
    a, b = _read(db, second)["items"]
    assert a["action"] == "plan" and a["recheck"] and not b.get("can_complete")


def test_preplanned_use_does_not_replace_a_different_method_or_later_decision(db):
    _, second, *_ = _planned_second_visit(db, ["self", "present"], "家族の同席が必要")
    a, b = _read(db, second)["items"]
    assert a["action"] == "plan" and a["methods"] == ["self", "present"] and not b.get("can_complete")
    _write(db, second, _body(second, a, action="plan", methods=["self"]))
    a, b = _read(db, second)["items"]
    assert a["action"] == "plan" and not b.get("can_complete")
    with _reject(Conflict):
        _write(db, second, _body(second, b, action="complete", note="未確認のまま"))


def test_reopened_proof_leaves_the_second_visit_plan_unresolved(db):
    first, second, *_ = _planned_second_visit(db, ["self"])
    _, eligible = _read(db, second)["items"]
    assert eligible["can_complete"]
    row = _read(db, first)["items"][0]
    _write(db, first, _body(first, row, action="reopen", note="昼を再確認"))
    with _reject(Conflict):
        _write(db, second, _body(second, eligible, action="complete", note="旧画面"))
    a, b = _read(db, second)["items"]
    assert a["action"] == "plan" and not b.get("can_complete") and not _summary(db, second)["marks"]


def _paperwork(db, params, field="paperwork"):
    saved = homecare_api.write(db, "pharmacy/visit-tasks.save", dict(
        id=params["visit"], actor=params["actor"], expected_version=params["version"],
        values={field: "done"}), **_context(params))["record"]
    return dict(params, version=saved["version"])


def test_task_only_keeps_single_handover_and_review_methods_separate(db):
    params, _ = _two_uses(db)
    first = _read(db, params)["items"][0]["reviews"][0]
    values = dict(kind="use", result="used", source_kind="direct", observed_at="2026-12-01T12:00",
                  precision="minute", informant="本人", evidence="合成の使用記録", position=1,
                  prescription_id=first["prescription_id"], review_on="2026-12-02", reason="確認予定日の訂正")
    body = dict(actor=params["actor"], id=first["inquiry_id"], patient=params["patient"], inquiry_version=3,
                target_version=1, reflection_version=None, expected_version=2, supersedes=first["outcome_id"], values=values)
    homecare_api.write(db, "pharmacy/outcome.record", body, **_context(params))
    initial = {row["source"]: row for row in _read(db, params)["items"]}
    assert set(initial) == {"carryover", "outcome"} and not initial["carryover"]["multiple"]
    for kind, row in initial.items():
        methods = ["present"] if kind == "carryover" else ["self"]
        _write(db, params, _body(params, row, action="plan", methods=methods, reason="合成の個別確認"))
    params = _paperwork(db, params)
    current = {row["source"]: row for row in _read(db, params)["items"]}
    carry, review = current["carryover"], current["outcome"]
    assert carry["methods"] == ["present"] and carry["version"] == 0
    assert review["methods"] == ["self"] and review["version"] == 1
    _write(db, params, _body(params, carry, action="plan", methods=["remote"]))
    params = _paperwork(db, params, "prescription")
    current = {row["source"]: row for row in _read(db, params)["items"]}
    assert current["carryover"]["methods"] == ["remote"] and current["outcome"]["methods"] == ["self"]
    params = _change(db, params, start_time="13:00")
    assert all(not row.get("action") for row in _read(db, params)["items"])


def test_single_method_only_survives_proven_task_edits(db):
    params = _setup(db)
    row, = _read(db, params)["items"]
    _write(db, params, _body(params, row, action="plan", methods=["present"], reason="家族同席"))
    old, = _read(db, params)["items"]
    changed = _paperwork(db, params)
    with _reject(Conflict):
        _write(db, changed, _body(changed, old, action="checked", note="旧表示"))
    inherited, = _read(db, changed)["items"]
    assert inherited["methods"] == ["present"] and inherited["reason"] == "家族同席"
    assert inherited["key"] != old["key"] and inherited["version"] == 0
    done = _change(db, changed, status="done", actual_start_time="12:00", actual_end_time="12:30")
    assert not _read(db, done)["items"][0].get("action")

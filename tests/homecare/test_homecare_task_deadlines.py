"""Exercise the task list, patient tab, and handover counters with one synthetic site clock."""
from contextlib import closing
from unittest.mock import patch

import homecare_api
import homecare_links
import homecare_tasks
import homecare_testkit as kit


DAY = "2026-12-20"


def _read(db, actor, resource, **params):
    return homecare_api.read(db, resource, {"actor": str(actor), **params}, registry=kit.REGISTRY,
                             allowed={101}, mcs_patients=list)


def _create(db, actor, patient, day=DAY, stamp=""):
    return homecare_tasks.create(db, {
        "title": "合成の確認", "patient_id": patient, "assignee_staff_id": actor,
        "due_date": day, "due_time": stamp,
    }, actor=actor)


def test_patient_and_handover_rank_overdue_before_cutoff_and_follow_reassignment(tmp_path):
    with closing(kit.connect(tmp_path / "homecare.db")) as db, patch.object(
            homecare_tasks, "_site_observation", return_value=(DAY, "12:00")):
        actor = kit.first_staff(db)["staff_id"]
        other = kit.staff(db, actor)["staff_id"]
        pid = kit.patient(db, actor)["patient_id"]
        hidden = kit.patient(db, actor, name="合成患者別室")["patient_id"]
        homecare_links.link(db, pid, 101, actor=actor)
        homecare_links.link(db, hidden, 102, actor=actor)
        _create(db, actor, hidden, "2026-12-19")
        late = _create(db, actor, pid, stamp="11:59")
        for _ in range(10):
            _create(db, actor, pid, stamp="12:00")

        brief = _read(db, actor, "patient-collab", patient=str(pid))
        shift = _read(db, actor, "handover")
        mine = _read(db, actor, "tasks", view="mine")
        assert brief["more_tasks"] and len(brief["tasks"]) == 10
        for rows in (brief["tasks"], shift["tasks"], mine["items"]):
            assert rows[0]["task_id"] == late["task_id"]
            assert rows[0]["overdue"] and not rows[0]["due_today"]
            assert all(row["due_today"] and not row["overdue"] for row in rows[1:])
            assert all("sort_rank" not in row for row in rows)
        for counts in (shift["counts"], _read(db, actor, "handover", overview="1")["counts"]):
            assert counts["open_tasks"] == mine["counts"]["total_open"] == 11
            assert counts["overdue_tasks"] == mine["counts"]["overdue"] == 1
            assert counts["due_today_tasks"] == mine["counts"]["due_today"] == 10

        tid = late["task_id"]
        moved = homecare_tasks.update(db, tid, {"version": late["version"], "status": "in_progress",
                                               "assignee_staff_id": other}, actor=actor)
        assert _read(db, actor, "tasks", view="mine")["counts"]["mine_open"] == 10
        assert _read(db, other, "tasks", view="mine")["items"][0]["task_id"] == tid
        assert _read(db, actor, "handover")["tasks"][0]["assignee_staff_id"] == other
        homecare_tasks.update(db, tid, {"version": moved["version"], "status": "done"}, actor=other)
        assert _read(db, actor, "handover", overview="1")["counts"]["overdue_tasks"] == 0
        assert not _read(db, actor, "patient-collab", patient=str(pid))["more_tasks"]
        assert not _read(db, other, "tasks", view="mine")["items"]


def test_summary_uses_one_clock_for_counts_and_rows_across_midnight(tmp_path):
    with closing(kit.connect(tmp_path / "homecare.db")) as db:
        actor = kit.first_staff(db)["staff_id"]
        pid = kit.patient(db, actor)["patient_id"]
        homecare_links.link(db, pid, 101, actor=actor)
        tomorrow = "2026-12-21"
        _create(db, actor, pid, "2026-12-19")
        _create(db, actor, pid, stamp="23:58")
        _create(db, actor, pid, stamp="23:59")
        _create(db, actor, pid)
        _create(db, actor, pid, tomorrow, "00:00")
        _create(db, actor, pid, None)

        for day, clock, late, today in [(DAY, "23:59", 2, 2), (tomorrow, "00:00", 4, 1)]:
            with patch.object(homecare_tasks, "_site_observation", side_effect=[(day, clock)]):
                shift = _read(db, actor, "handover")
            with patch.object(homecare_tasks, "_site_observation", return_value=(day, clock)):
                brief = _read(db, actor, "patient-collab", patient=str(pid))
                tasks = _read(db, actor, "tasks", view="all")
            assert shift["today"] == day
            assert shift["counts"]["open_tasks"] == 6
            assert shift["counts"]["overdue_tasks"] == tasks["counts"]["overdue"] == late
            assert shift["counts"]["due_today_tasks"] == tasks["counts"]["due_today"] == today
            for rows in (shift["tasks"], brief["tasks"]):
                assert [(r["task_id"], r["overdue"], r["due_today"]) for r in rows] == [
                    (r["task_id"], r["overdue"], r["due_today"]) for r in tasks["items"]]

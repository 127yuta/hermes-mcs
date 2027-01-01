"""次の訪問が未定になった申し送りは元の記録へ戻れる（#1951）— 完全合成の一時台帳で固定する。"""
from contextlib import closing

import pytest

from contact_topic_testkit import Calls
import homecare_carryovers
import homecare_testkit as kit
import homecare_visits
from test_pharmacy_change_worklist import DAY, work


@pytest.fixture
def calls(tmp_path):
    with closing(kit.connect(tmp_path / "u.db")) as db:
        yield Calls(db)


def _visit(c, day, start, status, patient=None):
    return homecare_visits.create(c.db, kit.REGISTRY, {
        "patient_id": patient or c.patient, "staff_id": c.actor, "kind": "pharmacy.home_visit",
        "visit_date": day, "start_time": start, "status": status}, actor=c.actor)


def _carryover(c, patient=None):
    source = _visit(c, "2026-12-19", "10:00", "done", patient)
    homecare_carryovers.add(c.db, source["visit_id"], {"body": "合成の申し送り"}, actor=c.actor)
    return source


def test_no_visit_today_and_none_planned_surfaces_with_a_path_back(calls):
    c = calls
    source = _carryover(c)
    page = work(c.db, c.actor)
    rows = [r for r in page["items"] if r["kind"] == "handover"]
    assert len(rows) == 1
    row = rows[0]
    assert row["no_next_visit"] is True and row["label"] == "次回未定の申し送りを見直す"
    assert row["from_visit_id"] == source["visit_id"] and row["from_visit_date"] == "2026-12-19"
    # 未割当は自分に含めず、期限を今日に補完しない
    assert row["staff_id"] is None and row["due"] == ""
    assert "visit_id" not in row


def test_a_planned_future_visit_keeps_the_note_on_the_normal_path(calls):
    c = calls
    _carryover(c)
    _visit(c, "2026-12-30", "10:00", "planned")
    assert [r for r in work(c.db, c.actor)["items"] if r["kind"] == "handover"] == []


def test_a_visit_today_shows_the_note_normally_without_the_unscheduled_mark(calls):
    c = calls
    _carryover(c)
    _visit(c, DAY, "10:00", "planned")
    rows = [r for r in work(c.db, c.actor)["items"] if r["kind"] == "handover"]
    assert len(rows) == 1 and "no_next_visit" not in rows[0] and rows[0]["label"] == "申し送りを確認"


def test_cancelling_the_only_future_visit_makes_the_note_unscheduled(calls):
    c = calls
    _carryover(c)
    future = _visit(c, "2026-12-30", "10:00", "planned")
    assert not [r for r in work(c.db, c.actor)["items"] if r["kind"] == "handover"]
    c.write("visit.update", id=future["visit_id"], expected_version=1,
            values={"status": "cancelled"})
    rows = [r for r in work(c.db, c.actor)["items"] if r["kind"] == "handover"]
    assert len(rows) == 1 and rows[0]["no_next_visit"] is True
    # 予定ができれば通常の条件へ戻る
    _visit(c, "2027-01-06", "10:00", "planned")
    assert not [r for r in work(c.db, c.actor)["items"] if r["kind"] == "handover"]


def test_unscheduled_filter_keeps_only_unscheduled_rows(calls):
    c = calls
    _carryover(c)
    c.start(due_date=DAY, due_time="14:00")  # an ordinary contact row of the same patient
    page = work(c.db, c.actor, unscheduled="1")
    assert page["items"] and all(r.get("no_next_visit") for r in page["items"])
    assert any(r["kind"] == "contact" for r in work(c.db, c.actor)["items"])


def test_a_checked_note_never_turns_up(calls):
    c = calls
    _carryover(c)
    target = _visit(c, "2026-12-20", "09:00", "done")
    key = c.db.execute("SELECT carryover_id FROM visit_carryovers").fetchone()["carryover_id"]
    homecare_carryovers.mark(c.db, key, target["visit_id"], {"action": "checked", "note": "合成"}, actor=c.actor)
    assert [r for r in work(c.db, c.actor)["items"] if r["kind"] == "handover"] == []


def test_other_scope_stays_invisible(calls):
    c = calls
    _carryover(c, patient=c.other)
    assert work(c.db, c.actor, allowed={11})["items"] == []
    rows = [r for r in work(c.db, c.actor, allowed={12})["items"] if r["kind"] == "handover"]
    assert len(rows) == 1 and rows[0]["no_next_visit"] is True


def test_same_day_planned_visit_counts_as_a_target(calls):
    """当日の予定があれば未定ではない: 通常表示が担う。"""
    c = calls
    _carryover(c)
    _visit(c, DAY, "14:00", "planned")
    rows = [r for r in work(c.db, c.actor)["items"] if r["kind"] == "handover"]
    assert len(rows) == 1 and "no_next_visit" not in rows[0]

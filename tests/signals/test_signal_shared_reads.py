"""Pin that one evaluation shares its repeated reads without changing any candidate (synthetic data only)."""
import sqlite3
from datetime import datetime, timedelta

import pytest

import mcs_signals
import signal_detectors
import signal_evidence_queries
import signal_policy
from mcs_queries import JST
from ops_testkit import DAY, NOW, _extract_v1, _msg
from signal_detector_testkit import (
    _ev as _ev,
    _extract_doc as _extract_doc,
    _states as _states,
    led as led,
)

OWN = "合成薬局"
CFG = {"signals": {"self_organizations": [OWN], "self_professions": ["薬剤師"]}}


def _day(offset):
    return (datetime.fromtimestamp(NOW, JST).date() + timedelta(days=offset)).isoformat()


def _seed(db):
    """Rooms 1-6: med windows, an invalidated extraction, transitions and periods."""
    # 45 days old: inside the 90-day med window, outside the 30-day adherence one
    _msg(db, 1, pid=1, ts=NOW - 45 * DAY)
    _extract_doc(db, 1, "h1", meds=[{"name": "薬A", "action": "stop"},
                                    {"name": "薬B", "action": "none", "negated": True}])
    _msg(db, 2, pid=2, ts=NOW - 5 * DAY, chash="h2")
    _extract_doc(db, 2, "h2", meds=[{"name": "薬B", "action": "none", "negated": True}])
    _msg(db, 3, pid=3, ts=NOW - 20 * DAY, chash="h3")
    _extract_doc(db, 3, "h3", meds=[{"name": "薬C", "action": "start"},
                                    {"name": "薬C", "action": "none", "negated": True}])
    db.execute("UPDATE artifacts SET meta=json_set(meta,'$.invalidated',1) WHERE message_id=3")
    # the same discharge beside a med change, by a visitor (4) and by our own office (5)
    for pid, org in ((4, "org"), (5, OWN)):
        _msg(db, pid * 10, pid=pid, ts=NOW - 5 * DAY, chash=f"d{pid}", body="退院しました。", org=org)
        _extract_doc(db, pid * 10, f"d{pid}", events=["discharge"])
        _msg(db, pid * 10 + 1, pid=pid, ts=NOW - 4 * DAY, chash=f"m{pid}", body="薬Dを開始。")
        _extract_doc(db, pid * 10 + 1, f"m{pid}", meds=[{"name": "薬D", "action": "start"}])
    _msg(db, 60, pid=6, ts=NOW - 5 * DAY, chash="h60")
    _extract_doc(db, 60, "h60", events=["transfer"])
    _extract_v1(db, 60, "h60", [{"raw": "期間1", "start": _day(-20), "end": _day(2)}])
    _msg(db, 70, pid=7, ts=NOW - 5 * DAY, chash="h70")
    _extract_v1(db, 70, "h70", [{"raw": "期間2", "start": _day(-20), "end": _day(-3)}])
    db.commit()


EXPECTED = {
    "med_change_no_followup:1:薬A",
    "adherence_concern:2:2",
    "transition_reconciliation:4:40",
    "discharge_notice:6:60",
    "rx_period_expiry:6:60:期間1",
    f"rx_period_lapsed:7:70:{_day(-3)}",
}


def test_shared_evaluation_keeps_each_detectors_window_author_and_validity(led):
    _seed(led.db)
    result = _ev(led, CFG)
    assert result["errors"] == []
    assert {key for key in _states(led.db) if not key.startswith("posting_silence")} == EXPECTED


def test_one_evaluation_runs_each_shared_read_once(led, monkeypatch):
    _seed(led.db)
    calls = []
    for name in ("_patient_fact_keys", "_patient_period_ends", "transition_cooccurrences"):
        real = getattr(signal_evidence_queries, name)
        monkeypatch.setattr(signal_evidence_queries, name,
                            lambda *a, _name=name, _real=real, **k: calls.append(_name) or _real(*a, **k))
    assert _ev(led, CFG)["errors"] == []
    assert sorted(calls) == ["_patient_fact_keys", "_patient_period_ends", "transition_cooccurrences"]


@pytest.mark.parametrize("same_connection", [True, False])
def test_a_write_between_detectors_is_seen_by_the_next_one(led, same_connection):
    """A kept read never outlives a write: an extraction replaced while the
    evaluation runs must not make its signal disappear (and resolve)."""
    _seed(led.db)
    th = signal_policy.resolved_thresholds(led.db)
    reads = signal_evidence_queries.SharedReads(led.db, NOW, th)
    assert list(signal_detectors._med_followup(led.db, NOW, th, {}, reads))
    writer = led.db if same_connection else sqlite3.connect(
        led.db.execute("PRAGMA database_list").fetchone()[2])
    try:
        with writer:
            writer.execute("INSERT INTO artifacts(kind,message_id,content,meta) "
                           "SELECT kind,message_id,content,meta FROM artifacts WHERE message_id=2")
            writer.execute("DELETE FROM artifacts WHERE artifact_id="
                           "(SELECT MIN(artifact_id) FROM artifacts WHERE message_id=2)")
    finally:
        if not same_connection:
            writer.close()
    found = dict(signal_detectors._adherence_concern(led.db, NOW, th, {}, reads))
    assert list(found) == ["adherence_concern:2:2"]


def _work(db, name, th):
    """SQLite virtual-machine steps of one detector run, in units of 100."""
    ticks = [0]

    def tick():
        ticks[0] += 1

    db.set_progress_handler(tick, 100)
    try:
        list(getattr(signal_detectors, name)(db, NOW, th, CFG["signals"]))
    finally:
        db.set_progress_handler(None, 0)
    return ticks[0]


def _add_posts(db, first, count, age_d):
    for mid in range(first, first + count):
        _msg(db, mid, pid=1 + mid % 7, ts=NOW - age_d * DAY, chash=f"h{mid}", body="特記事項なし。")
        _extract_doc(db, mid, f"h{mid}", meds=[], symptoms=[], requests=[], events=[])
    db.commit()


@pytest.mark.parametrize("name", ["_med_followup", "_rx_request_visibility", "_adherence_concern",
                                  "_discharge_notice", "_symptom_after_med"])
def test_extractions_outside_the_window_add_little_work(led, name):
    """The same number of posts costs far less outside a detector's window than inside it."""
    th = signal_policy.resolved_thresholds(led.db)
    _seed(led.db)
    empty = _work(led.db, name, th)
    _add_posts(led.db, 10000, 300, 400)
    outside = _work(led.db, name, th) - empty
    _add_posts(led.db, 20000, 300, 10)
    inside = _work(led.db, name, th) - empty - outside
    assert outside * 10 < inside, (empty, outside, inside)


@pytest.mark.parametrize("null_project", [None, 0, 1])
@pytest.mark.parametrize("created", [(1, 2), (2, 1)])
def test_two_current_extractions_of_one_post_have_a_fixed_order(led, null_project, created):
    """Evidence follows the artifact id, not the index the planner happens to use."""
    db = led.db
    _msg(db, 1, ts=NOW - 10 * DAY, body="薬Aを開始しました。発熱があります。")
    for index, (med, symptom, action) in enumerate((
            ("薬B", "発熱", "処方の調整"), ("薬C", "浮腫", "薬の変更"))):
        _extract_doc(db, 1, "h1",
                     meds=[{"name": "薬A", "action": "start"},
                           {"name": med, "action": "none", "negated": True}],
                     symptoms=[{"text": symptom, "status": "new"}],
                     requests=[{"to": "医師", "action": action}, {"to": "薬剤師", "action": action},
                               {"to": "医師", "action": action + "2"}, {"to": "薬剤師", "action": action + "2"}])
        db.execute("UPDATE artifacts SET project_id=?,created_at=? WHERE artifact_id=last_insert_rowid()",
                   (None if index == null_project else 1, NOW + created[index]))
    db.commit()
    th = signal_policy.resolved_thresholds(db)

    def evidence(name):
        # the unanswered detectors are assembled from the occupation declarations in mcs_signals (#1974)
        source = mcs_signals if name in ("_pharmacist_request", "_pharmacist_inquiry") else signal_detectors
        found = dict(getattr(source, name)(db, NOW, th, {}))
        assert len(found) == 1
        return next(iter(found.values()))["evidence"]

    actions = ["処方の調整", "処方の調整2", "薬の変更", "薬の変更2"]
    assert evidence("_rx_request_visibility")["request_actions"] == actions
    assert evidence("_pharmacist_request")["request_actions"] == actions
    assert evidence("_adherence_concern")["mentions"] == ["薬B", "薬C"]
    assert evidence("_symptom_after_med")["symptoms"] == ["浮腫"]


def test_unreadable_row_fails_only_the_detector_whose_window_covers_it(led):
    _seed(led.db)
    # 45 days old: med_change_no_followup covers it, adherence_concern does not
    led.db.execute("UPDATE messages SET body_text=CAST(x'ff' AS TEXT) WHERE message_id=1")
    led.db.commit()
    result = _ev(led, CFG)
    assert result["errors"] == ["med_change_no_followup:OperationalError"]
    assert _states(led.db)["adherence_concern:2:2"] == "open"

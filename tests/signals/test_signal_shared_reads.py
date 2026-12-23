"""Pin that one evaluation shares its repeated reads without changing any candidate (synthetic data only)."""
import json
import sqlite3
from datetime import datetime, timedelta

import pytest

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


@pytest.mark.parametrize("name", ["_med_followup", "_rx_request_visibility", "_adherence_concern",
                                  "_discharge_notice", "_symptom_after_med"])
def test_window_reads_start_from_the_windows_messages(led, name):
    """An open upper bound must not make the planner walk every stored extraction."""
    _seed(led.db)
    statements = []
    led.db.set_trace_callback(statements.append)
    try:
        list(getattr(signal_detectors, name)(
            led.db, NOW, signal_policy.resolved_thresholds(led.db), CFG["signals"]))
    finally:
        led.db.set_trace_callback(None)
    windowed = [sql for sql in statements if "posted_at_ts" in sql and "artifacts" in sql]
    assert windowed
    for sql in windowed:
        plan = [row[3] for row in led.db.execute("EXPLAIN QUERY PLAN " + sql)]
        first = next(step for step in plan if step.startswith(("SCAN", "SEARCH")))
        assert first.split()[1] in ("m", "p", "d"), json.dumps(plan, ensure_ascii=False)

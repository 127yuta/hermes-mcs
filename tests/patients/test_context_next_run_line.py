"""The care board's patient-context status names when the next overview may be made (P-4, #901); fully synthetic."""
from datetime import datetime
import json
import sqlite3
from types import SimpleNamespace

import pytest

import local_chat_view
import notify_views
import patient_context_quota as quota
from ledger import Ledger
from site_time import JST

# 2026-03-10 12:00 at the site
NOW = datetime(2026, 3, 10, 12, 0, tzinfo=JST).timestamp()
HOUR = 3600.0
EV = {"coverage": {}, "as_of": NOW - 2 * HOUR}


@pytest.fixture
def db(tmp_path):
    ledger = Ledger(str(tmp_path / "ledger.db"))
    yield ledger.db
    ledger.close()


def generation(db, *, at, state="complete", key="a"):
    """One synthetic generation record reserved at ``at`` (patient_context_quota's stored shape)."""
    finished = None if state in ("reserved", "started") else at + 60
    doc = {"version": 1, "input_key": key * 64, "token": "0" * 32, "state": state, "reserved_at": at,
           "lease_until": at + 600, "started_at": None if state == "reserved" else at + 1,
           "finished_at": finished, "resumes": 0}
    with db:
        db.execute("INSERT INTO artifacts(kind,project_id,message_id,content,model,meta,created_at) "
                   "VALUES(?,1,NULL,?,'','{}',?)", (quota.KIND, json.dumps(doc, sort_keys=True, separators=(",", ":")), at))


def lines(db, **kwargs):
    return notify_views.context_status_lines(db, 1, EV, now=NOW, history=False, **kwargs)


def next_line(db):
    found = [line for line in lines(db, next_run=True) if line.startswith("次の作成予定")]
    assert len(found) == 1
    return found[0]


def test_the_next_run_line_is_off_by_default_so_the_notification_lines_stay_the_same(db):
    generation(db, at=NOW - HOUR)
    plain = lines(db)
    assert not any(line.startswith("次の作成予定") for line in plain)
    assert lines(db, next_run=False) == plain
    with_line = lines(db, next_run=True)
    # The care board adds the next-run line and the stored record times (test_context_record_lines.py).
    assert [line for line in with_line
            if not line.startswith(("次の作成予定", "最終取込", "直近の", "順番待ち"))] == plain


def interval_line(stamp):
    return (f"次の作成予定: 通常は {stamp} 以降（作成の間隔）。"
            "全資料がそろった後の初回更新や、同じ内容での再開は早まることがあります。")


def test_the_next_run_follows_the_interval_and_the_daily_limit(db):
    assert next_line(db) == "次の作成予定: 新しい記録があれば次の順番で作成します"
    generation(db, at=NOW - HOUR, state="failed")
    assert not quota.inspect(db, 1, "e" * 64, now=NOW)["allowed"]
    assert quota.inspect(db, 1, "e" * 64, now=NOW, catchup=True)["allowed"]
    assert quota.inspect(db, 1, "a" * 64, now=NOW)["resume"]
    assert next_line(db) == interval_line("03/10 14:00")
    for hours, key in ((4, "b"), (7, "c"), (10, "d")):
        generation(db, at=NOW - hours * HOUR, key=key)
    assert not quota.inspect(db, 1, "e" * 64, now=NOW, catchup=True)["allowed"]
    assert quota.inspect(db, 1, "a" * 64, now=NOW)["resume"]
    assert next_line(db) == ("次の作成予定: 通常は 03/11 00:00 以降（1日の作成回数の上限）。"
                             "同じ内容での再開は早まることがあります。")


def test_late_fourth_generation_keeps_its_interval_across_midnight(db):
    midnight = NOW + 12 * HOUR
    for hours, key in ((10, "a"), (7, "b"), (4, "c"), (1, "d")):
        generation(db, at=midnight - hours * HOUR, key=key)
    for now in (midnight - 1, midnight):
        view = notify_views.context_status_lines(db, 1, EV, now=now, history=False, next_run=True)
        assert interval_line("03/11 02:00") in view
    assert quota.next_generation(db, 1, now=midnight + 2 * HOUR)["state"] == "open"


def test_next_run_does_not_promise_an_earlier_slot_after_clock_rollback(db):
    generation(db, at=NOW + 300)
    generation(db, at=NOW - 300, key="b")
    provisional = NOW - 300 + quota.INTERVAL
    actual = NOW + 300 + quota.INTERVAL
    assert quota.inspect(db, 1, "e" * 64, now=NOW)["next_at"] == provisional
    assert quota.inspect(db, 1, "e" * 64, now=provisional)["next_at"] == actual
    assert next_line(db) == "次の作成予定: 不明"
    assert quota.next_generation(db, 1, now=NOW + 360) == {"state": "interval", "at": actual}
    assert quota.inspect(db, 1, "e" * 64, now=actual)["allowed"]


def test_next_run_rounds_up_the_display_only_even_across_new_year(db):
    midnight = datetime(2027, 1, 1, tzinfo=JST).timestamp()
    until = midnight - 0.25
    generation(db, at=until - quota.INTERVAL)
    now = midnight - HOUR
    assert quota.next_generation(db, 1, now=now) == {"state": "interval", "at": until}
    result = notify_views.context_status_lines(db, 1, EV, now=now, history=False, next_run=True)
    assert interval_line("2027/01/01 00:00") in result
    assert quota.next_generation(db, 1, now=until)["state"] == "open"


def test_next_run_rounds_the_interval_after_the_daily_cap_resets(db):
    midnight = NOW + 12 * HOUR
    for hours, key in ((12, "a"), (9, "b"), (6, "c"), (3, "d")):
        generation(db, at=midnight - hours * HOUR + 0.5, key=key)
    for now in (midnight - 1, midnight):
        result = notify_views.context_status_lines(db, 1, EV, now=now, history=False, next_run=True)
        assert interval_line("03/11 00:01") in result


def test_next_run_is_unknown_when_rounding_would_overflow_the_calendar(db):
    last = datetime(9999, 12, 31, 23, 59, 59, tzinfo=JST).timestamp()
    generation(db, at=last - quota.INTERVAL)
    result = notify_views.context_status_lines(db, 1, EV, now=last - HOUR, history=False, next_run=True)
    assert "次の作成予定: 不明" in result


def test_next_run_is_absent_only_for_explicitly_disabled_or_out_of_scope_patients(db):
    for state, reason in (("off", "患者コンテキストの作成は無効です"),
                          ("out_of_scope", "患者コンテキストの作成対象外です")):
        ev = {"coverage": {"inference": {"status": state, "complete": False}}}
        result = notify_views.context_status_lines(db, 1, ev, now=NOW, history=False, next_run=True)
        assert [line for line in result if line.startswith("次の作成予定")] == ["次の作成予定: なし"]
        assert reason in result
    ev = {"coverage": {"inference": {"status": "unacquired", "complete": False}}}
    generation(db, at=NOW - HOUR)
    result = notify_views.context_status_lines(db, 1, ev, now=NOW, history=False, next_run=True)
    assert interval_line("03/10 14:00") in result


def test_a_running_generation_and_an_unreadable_history_are_shown_as_such(db, monkeypatch):
    generation(db, at=NOW - 60, state="started")
    assert next_line(db) == "次の作成予定: 作成中"

    def unreadable(*args, **kwargs):
        raise sqlite3.OperationalError("synthetic")
    monkeypatch.setattr(quota, "_history", unreadable)
    assert next_line(db) == "次の作成予定: 不明"


def test_only_the_care_board_asks_for_the_next_run_line(monkeypatch):
    calls = []

    def status(db, project_id, ev, **kwargs):
        calls.append(kwargs)
        return []
    monkeypatch.setattr(notify_views, "context_status_lines", status)
    monkeypatch.setattr(notify_views, "karte_summary_status", lambda db, project: None)
    view = SimpleNamespace(db=None, meta={"generated_at": NOW})
    local_chat_view._context(view, 1, {"sections": [], "coverage": {}})
    assert calls == [{"now": NOW, "next_run": True}]

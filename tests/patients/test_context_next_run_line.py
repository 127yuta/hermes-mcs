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
    assert [line for line in with_line if not line.startswith("次の作成予定")] == plain


def test_the_next_run_follows_the_interval_and_the_daily_limit(db):
    assert next_line(db) == "次の作成予定: 新しい記録があれば次の順番で作成します"
    generation(db, at=NOW - HOUR)
    assert next_line(db) == "次の作成予定: 03/10 14:00 以降（作成の間隔）"
    for hours, key in ((4, "b"), (7, "c"), (10, "d")):
        generation(db, at=NOW - hours * HOUR, key=key)
    assert next_line(db) == "次の作成予定: 03/11 00:00 以降（1日の作成回数の上限）"


def test_late_fourth_generation_keeps_its_interval_across_midnight(db):
    midnight = NOW + 12 * HOUR
    for hours, key in ((10, "a"), (7, "b"), (4, "c"), (1, "d")):
        generation(db, at=midnight - hours * HOUR, key=key)
    for now in (midnight - 1, midnight):
        view = notify_views.context_status_lines(db, 1, EV, now=now, history=False, next_run=True)
        assert "次の作成予定: 03/11 02:00 以降（作成の間隔）" in view
    assert quota.next_generation(db, 1, now=midnight + 2 * HOUR)["state"] == "open"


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

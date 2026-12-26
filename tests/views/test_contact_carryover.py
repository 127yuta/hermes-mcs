"""不通の連絡の持越し（#515）: 反応あり → 引受 → 不通 → 締め → 翌日の締め。完全合成。"""
from contextlib import closing
from datetime import datetime, timedelta
import json
import sqlite3
import time

import pytest

import closing_view
import homecare_contacts
import homecare_keypersons
import homecare_links
import homecare_records
import homecare_store
import homecare_visits
import mcs_operations
from local_chat_ops_testkit import call
from local_chat_ops_testkit import env as env  # noqa: F401


@pytest.fixture
def day(env):
    """Yesterday, with post 100 first seen on it and carrying a colleague's reaction."""
    value = datetime.now(closing_view.JST).date() - timedelta(days=1)
    seen = closing_view._day_bounds(value.isoformat())[0] + 1
    with closing(sqlite3.connect(env.live)) as db, db:
        db.execute("UPDATE messages SET first_seen=?,posted_at_ts=?", (seen, int(seen)))
        db.execute("INSERT INTO message_metadata(message_id,source,content,checked_at) VALUES(100,'capture',?,?)",
                   (json.dumps({"reactions": {"value": [{"type": "understood", "count": 1, "self_reacted": False}],
                                              "observed_at": seen}}), seen))
    return value.isoformat()


@pytest.fixture
def world(env):
    """A patient linked to room 1, one key person, and the colleague who follows up."""
    actor, registry = env.staff["staff_id"], env.server.homecare_registry
    with closing(homecare_store.connect(env.server.homecare, registry.modules)) as db:
        patient = homecare_records.create(db, "patient", {"name": "合成 花子", "kana": "ゴウセイ ハナコ", "phone": "0"},
                                          actor=actor, registry=registry)["patient_id"]
        colleague = homecare_records.create(db, "staff", {"name": "合成 担当", "qualifications": ["core.clerk"]},
                                            actor=actor, registry=registry)["staff_id"]
        homecare_links.link(db, patient, 1, actor=actor)
        family = homecare_keypersons.create(db, patient, {"name": "合成 家族", "relation": "長女", "phone": "001"},
                                            actor=actor)["keyperson_id"]
    return patient, colleague, family


def _post(env, path, body):
    status, raw = call(env.server, "POST", path, body, cookie=env.cookie)
    assert status == 200, raw
    return json.loads(raw)


def _contact(env, patient, family, *, after=None, **values):
    values = {"recipient_kind": "keyperson", "recipient_id": family, "channel": "phone", "direction": "out",
              "result": "absent", "contacted_at": homecare_visits.site_now().strftime("%Y-%m-%dT%H:%M"),
              **({} if after else {"purpose": "core.other"}), **values}
    return _post(env, "/api/hc/contact.record", {"patient": patient, "values": values,
                                                 **({"after": after} if after else {})})["record"]["contact_id"]


def _apply(env, apply, payload):
    with closing(sqlite3.connect(env.live)) as db, db:
        db.row_factory = sqlite3.Row
        return apply(db, payload, time.time())


def _closing(env, close_date):
    return _post(env, "/api/ops/closing.preview", {"close_date": close_date})


def test_an_unanswered_call_stays_in_the_next_closing_with_its_assignee(env, day, world):
    patient, colleague, family = world
    today = (datetime.fromisoformat(day) + timedelta(days=1)).date().isoformat()
    assert _closing(env, day)["closing"]["counts"]["unconfirmed"] == 1  # 反応だけでは確認にならない
    assigned = _post(env, "/api/ops/round.preview", {"project_id": 1, "message_id": 100, "state": "assigned"})["payload"]
    assert _apply(env, mcs_operations._apply_round_confirmation_tx, assigned)[0] is None
    first = _contact(env, patient, family, next_staff_id=colleague)

    answer = _closing(env, day)
    waiting = {"total": 1, "by_staff": [{"staff_id": colleague, "count": 1}]}
    assert answer["closing"]["contacts"] == waiting
    # 投稿は引受済みでも、連絡は残る。取得が終わっていない部屋は0件と別に数える。
    assert answer["closing"]["counts"]["assigned"] == 1 and answer["closing"]["uncounted_count"] == 1
    # 書込み側は在宅の台帳を読まない。連絡が締めの照合値を変えると、ここで拒まれる。
    assert _apply(env, mcs_operations._apply_daily_close_tx, answer["payload"])[0] is None

    assert _closing(env, today)["closing"]["contacts"] == waiting
    second = _contact(env, patient, family, after=first, result="voicemail")
    assert _closing(env, today)["closing"]["contacts"] == waiting
    _contact(env, patient, family, after=second, direction="in", result="replied")
    assert _closing(env, today)["closing"]["contacts"] == {"total": 0, "by_staff": []}


def test_a_closing_counts_only_contacts_in_its_scope_and_never_calls_an_unread_ledger_zero(env, day, world):
    patient, _colleague, family = world
    _contact(env, patient, family)
    unassigned = {"total": 1, "by_staff": [{"staff_id": None, "count": 1}]}
    for allowed, expected in ((None, unassigned), ({1}, unassigned), ({2}, {"total": 0, "by_staff": []})):
        env.server.allowed = allowed
        assert _closing(env, day)["closing"]["contacts"] == expected
    env.server.allowed = None
    with closing(sqlite3.connect(env.server.homecare)) as db, db:
        db.execute("ALTER TABLE contact_logs RENAME TO contact_logs_unreadable")
    answer = _closing(env, day)["closing"]
    assert answer["contacts"] == {"total": None, "by_staff": []} and answer["counts"]["unconfirmed"] == 1


def test_each_staff_member_count_includes_the_contacts_beyond_the_list_limit(env, day, world, monkeypatch):
    patient, colleague, family = world
    monkeypatch.setattr(homecare_contacts, "FOLLOWUPS_SHOWN", 1)
    for staff in (colleague, None, colleague):
        _contact(env, patient, family, **({"next_staff_id": staff} if staff else {}))
    contacts = _closing(env, day)["closing"]["contacts"]
    assert contacts["total"] == 3
    assert {row["staff_id"]: row["count"] for row in contacts["by_staff"]} == {colleague: 2, None: 1}


def test_rows_beyond_the_reader_limit_are_counted_and_no_ledger_adds_nothing(env, day):
    item = dict.fromkeys(("contact_id", "thread_id", "patient_id", "result", "contacted_at", "next_staff_id",
                          "next_staff_name", "due_date", "due_time", "overdue"))
    with closing(sqlite3.connect(env.live)) as db:
        db.row_factory = sqlite3.Row
        shown = closing_view.closing_input(
            db, day, contacts=lambda: {"state": "ok", "items": [{**item, "memo": "合成のメモ"}], "omitted": 4,
                                      "by_staff": {None: 5}})
        plain = closing_view.closing_input(db, day)
    assert shown["contacts"] == {"rows": [item], "total": 5, "by_staff": {None: 5}}
    assert "contacts" not in plain and plain["input_hash"] == shown["input_hash"]

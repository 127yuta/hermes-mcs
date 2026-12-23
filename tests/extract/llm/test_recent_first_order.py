"""Rebuild order: every patient's last 30 days first, then patient by patient (fully synthetic).

Only the order moves: each case also pins that no post is skipped or selected twice."""
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

import extract_llm_qc
import extract_llm_selection as selection
from ledger import Ledger
from mcs_contract import Message

NOW = 1_800_000_000.0
DAY = 86400
EDGE = NOW - 30 * DAY
# (message, patient, posted): patient 1 is the most recently active, patient 3 is archived.
POSTS = [(1, 1, NOW - DAY), (2, 1, EDGE), (3, 1, EDGE - 1), (4, 1, NOW - 200 * DAY), (5, 1, None),
         (6, 2, NOW - 2 * DAY), (7, 2, NOW - 100 * DAY), (8, 2, None),
         (9, 3, NOW - 3 * DAY), (10, 3, NOW - 90 * DAY)]
CLOUD_ORDER = [1, 2, 6, 9, 3, 4, 5, 7, 8, 10]
OLDEST_ORDER = [5, 4, 3, 2, 1, 8, 7, 6, 10, 9]


@pytest.fixture
def env(tmp_path, monkeypatch):
    clock = SimpleNamespace(now=NOW, mono=1000.0, receipts=[], cost=lambda count: 0.0)
    fake_time = SimpleNamespace(time=lambda: clock.now, monotonic=lambda: clock.mono)

    def receipt(_pid, mid):
        clock.receipts.append(mid)
        clock.mono += clock.cost(len(clock.receipts))
        return True

    settings = {"mode": "on", "routes": ["reextract"], "project_ids": None, "exclude_project_ids": None}
    for target, attr, value in (
            (selection, "time", fake_time),
            (extract_llm_qc, "time", fake_time),
            (selection.upgrade_scope, "live", lambda: selection.upgrade_scope.resolve({})),
            (selection, "load_config", lambda: {}),
            (selection.cloud_inference, "resolve_cloud_settings", lambda cfg: settings),
            (selection.cloud_profile_contract, "resolve_runtime_profile", lambda *a, **kw: ({}, [])),
            (selection.cloud_inference, "cloud_provider_contract", lambda **kw: {}),
            (selection.cloud_policy, "route_open", lambda *a: True),
            (selection.cloud_policy, "history_selection_check", lambda db: nullcontext(receipt)),
            (selection.cloud_policy, "history_target_ready", lambda *a: True)):
        monkeypatch.setattr(target, attr, value)
    led = Ledger(str(tmp_path / "synthetic.db"))
    led.save_messages([Message(
        message_id=mid, project_id=pid, parent_id=None, sender_id=1, sender_name="synthetic",
        sender_type="user", profession="", organization="", posted_at="2026-01-01T00:00:00+09:00",
        body_html="完全合成の経過報告。", body_state="full", is_unread=False, reply_count=0)
        for mid, pid, _posted in POSTS])
    with led.db:
        for mid, _pid, posted in POSTS:
            led.db.execute("UPDATE messages SET posted_at_ts=? WHERE message_id=?", (posted, mid))
        for pid in (1, 2, 3):
            led.db.execute("INSERT OR IGNORE INTO patients(project_id) VALUES(?)", (pid,))
        led.db.execute("UPDATE patients SET is_archived=1 WHERE project_id=3")
    yield led, clock
    led.close()


def _local(led, *, limit=50, oldest_first=False):
    rows, _fresh = selection._select_pending(led, limit, None, None, oldest_first, prioritize_patients=True)
    return [row["message_id"] for row in rows]


def _cloud(led, clock, *, limit=50, oldest_first=False, budget=600):
    rows, _fresh = selection._select_pending(led, limit, None, None, oldest_first, cloud_only=True,
                                             prioritize_patients=True, deadline=clock.mono + budget)
    return [row["message_id"] for row in rows]


def _drain(led, clock, *, budget=600, between=lambda: None):
    """Consume the walk one unit per pass, as the cloud worker does -> (order, expired passes)."""
    order, expired = [], 0
    for _ in range(100):
        try:
            picked = _cloud(led, clock, limit=1, budget=budget)
        except selection._CloudSelectionIncomplete as error:
            assert str(error) == "deadline"
            expired += 1
            continue
        for mid in picked:
            order.append(mid)
            selection._cloud_priority_discard(led, mid)
        if not picked:
            assert led._cloud_priority_progress is None      # every phase ended
            return order, expired
        between()
    pytest.fail("the walk did not end")


def test_local_selection_takes_every_patients_recent_posts_before_any_history(env):
    led, _clock = env
    # the edge itself is recent; undated posts stay behind their own patient's history,
    # and an archived patient still waits behind every active one
    assert _local(led) == [1, 2, 6, 3, 4, 5, 7, 8, 9, 10]
    assert _local(led, limit=3) == [1, 2, 6]


@pytest.mark.parametrize("page", [1, 2, 128])
def test_cloud_walk_takes_every_patients_recent_posts_before_any_history(env, monkeypatch, page):
    led, clock = env
    monkeypatch.setattr(selection, "_CLOUD_PRIORITY_PAGE", page)
    assert _cloud(led, clock) == CLOUD_ORDER
    assert clock.receipts == CLOUD_ORDER                     # each post is checked once


def test_oldest_first_turn_has_no_recent_band(env):
    led, clock = env
    assert _local(led, oldest_first=True) == OLDEST_ORDER
    assert _cloud(led, clock, oldest_first=True) == OLDEST_ORDER


def test_interrupted_cloud_walk_resumes_without_skipping_or_repeating(env, monkeypatch):
    led, clock = env
    monkeypatch.setattr(selection, "_CLOUD_PRIORITY_PAGE", 2)
    # every third receipt check outlasts its pass, in the recent band and in the history alike
    clock.cost = lambda count: 10.0 if count % 3 == 0 else 0.0
    order, expired = _drain(led, clock, budget=5)
    assert order == CLOUD_ORDER and expired >= 3


def test_the_recent_edge_stays_fixed_while_one_walk_runs(env):
    led, clock = env

    def two_days_pass():
        clock.now += 2 * DAY

    assert _drain(led, clock, between=two_days_pass)[0] == CLOUD_ORDER


def test_a_saved_walk_without_the_recent_edge_is_rebuilt(env):
    led, clock = env
    assert _cloud(led, clock, limit=1) == [1]
    old = led._cloud_priority_progress
    del old["recent_since"]
    old.update(phase=3, ready=[])
    assert _cloud(led, clock) == CLOUD_ORDER
    assert led._cloud_priority_progress is not old

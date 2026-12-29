"""Selection order: every patient's last 30 days first, then patient by patient (fully synthetic).

The archive and released-hold classes stay outside that band, on the local query and the cloud walk
alike. Only the order moves: each case also pins that no post is skipped or selected twice."""
from contextlib import nullcontext
import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import extract_llm_qc
import extract_llm_selection as selection
from extract_llm_source_contract import UPGRADE_KIND
from inference_version import CURRENT_VERSION, VERSION_KEY
from ledger import Ledger
from mcs_contract import Message

NOW = 1_800_000_000.0
DAY = 86400
EDGE = NOW - 30 * DAY
# (message, patient, posted): patient 1 is the most recently active, patient 3 is archived.
POSTS = [(1, 1, NOW - DAY), (2, 1, EDGE), (3, 1, EDGE - 1), (4, 1, NOW - 200 * DAY), (5, 1, None),
         (6, 2, NOW - 2 * DAY), (7, 2, NOW - 100 * DAY), (8, 2, None),
         (9, 3, NOW - 3 * DAY), (10, 3, NOW - 90 * DAY),
         (11, 2, NOW - 5 * DAY), (12, 1, NOW - 50 * DAY), (13, 3, NOW - 4 * DAY)]
RELEASED = (11, 12, 13)     # automatic holds of older code, released by an update
# active (recent, history), active released holds (recent, history), then the archived patient's
ACTIVE, ARCHIVED = [1, 2, 6, 3, 4, 5, 7, 8, 11, 12], [9, 10, 13]
ORDER = ACTIVE + ARCHIVED
OLDEST_ACTIVE, OLDEST_ARCHIVED = [5, 4, 3, 2, 1, 8, 7, 6, 12, 11], [10, 9, 13]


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
    patients = {mid: pid for mid, pid, _posted in POSTS}
    for mid in RELEASED:
        chash = led.db.execute("SELECT content_hash FROM messages WHERE message_id=?", (mid,)).fetchone()[0]
        prior = led.artifact_add(selection.KIND, "{}", project_id=patients[mid], message_id=mid,
                                 meta={"hash": chash, "extract_version": selection.EXTRACT_VERSION - 1})
        led.artifact_add(UPGRADE_KIND, json.dumps({
            "state": "held_prior", "reason": "protected_loss", "hash": chash, "prior_artifact_id": prior,
            "target_version": selection.EXTRACT_VERSION, "contract": "older-code"}),
            project_id=patients[mid], message_id=mid, meta={VERSION_KEY: CURRENT_VERSION})
    yield led, clock
    led.close()


def _local(led, *, limit=50, oldest_first=False, archived_first=False):
    rows, _fresh = selection._select_pending(
        led, limit, None, None, oldest_first, prioritize_patients=True, archived_first=archived_first)
    return [row["message_id"] for row in rows]


def _cloud(led, clock, *, limit=50, oldest_first=False, archived_first=False, budget=600):
    # without a budget the same selection runs as one query instead of the resumable walk
    rows, _fresh = selection._select_pending(
        led, limit, None, None, oldest_first, archived_first=archived_first, cloud_only=True,
        prioritize_patients=True, **({} if budget is None else {"deadline": clock.mono + budget}))
    return [row["message_id"] for row in rows]


def _drain(led, clock, *, budget=600, between=lambda: None):
    """Select one post per pass and drop it from the walk -> (order, expired passes).

    The cloud runner selects up to 64 posts per unit; one at a time puts a pass boundary,
    and so a resume, after every post."""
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
    led, clock = env
    # the edge itself is recent; undated posts stay behind their own patient's history;
    # released holds and archived patients still wait behind the classes ahead of them
    assert _local(led) == ORDER
    assert _local(led, limit=3) == [1, 2, 6]

    # Only post 1 remains recent, exactly at the cutoff. A full sort would return it too.
    clock.now += 29 * DAY
    with patch.object(selection, "_selection_sql", wraps=selection._selection_sql) as build:
        assert _local(led, limit=1) == [1]
    assert [call.kwargs.get("prioritize_patients", False) for call in build.call_args_list] == [False]


def test_local_activity_ties_keep_a_missing_patient_in_active_id_order(env):
    led, _clock = env
    with led.db:
        led.db.execute("DELETE FROM patients WHERE project_id=1")
        led.db.execute("UPDATE messages SET posted_at_ts=? WHERE message_id=6", (NOW - DAY,))
    # Patients 1 and 2 tie. The post at the 30-day boundary stays with patient 1.
    assert _local(led, limit=1) == [1]
    assert _local(led, limit=8) == [1, 2, 6, 3, 4, 5, 7, 8]
    assert _local(led, limit=8, archived_first=True) == ARCHIVED + [1, 2, 6, 3, 4]


@pytest.mark.parametrize("page", [1, 2, 128])
def test_cloud_walk_takes_every_patients_recent_posts_before_any_history(env, monkeypatch, page):
    led, clock = env
    monkeypatch.setattr(selection, "_CLOUD_PRIORITY_PAGE", page)
    assert _cloud(led, clock) == ORDER
    assert clock.receipts == ORDER                           # each post is checked once


@pytest.mark.parametrize("archived_first", [False, True])
@pytest.mark.parametrize("oldest_first", [False, True])
def test_the_cloud_walk_and_the_single_query_agree(env, oldest_first, archived_first):
    led, clock = env
    active, archived = (OLDEST_ACTIVE, OLDEST_ARCHIVED) if oldest_first else (ACTIVE, ARCHIVED)
    expected = archived + active if archived_first else active + archived
    turn = {"oldest_first": oldest_first, "archived_first": archived_first}
    assert _cloud(led, clock, **turn) == expected
    assert _cloud(led, clock, **turn, budget=None) == expected


def test_oldest_first_turn_has_no_recent_band(env):
    led, clock = env
    assert _local(led, oldest_first=True) == OLDEST_ACTIVE + OLDEST_ARCHIVED
    assert _cloud(led, clock, oldest_first=True) == OLDEST_ACTIVE + OLDEST_ARCHIVED


def test_resident_fair_turn_reaches_a_quiet_patient_without_bypassing_admission(env):
    led, _ = env
    def select(ids, **kw):
        rows, _ = selection._select_pending(
            led, 1, ids, None, True, prioritize_patients=True, **kw)
        return [r["message_id"] for r in rows]

    ids = {3, 7, 10, 12}
    assert select(ids) == [3]  # latest patient first for ordinary callers
    assert select(ids, fair_oldest=True) == [7]
    assert select(ids, fair_oldest=True, archived_first=True) == [10]
    assert select({3, 12}, fair_oldest=True) == [3]  # released hold still last
    assert select(set(), fair_oldest=True) == []


def test_interrupted_cloud_walk_resumes_without_skipping_or_repeating(env, monkeypatch):
    led, clock = env
    monkeypatch.setattr(selection, "_CLOUD_PRIORITY_PAGE", 2)
    # every third receipt check outlasts its pass, in the recent band and in the history alike
    clock.cost = lambda count: 10.0 if count % 3 == 0 else 0.0
    order, expired = _drain(led, clock, budget=5)
    assert order == ORDER and expired >= 3


def test_the_recent_edge_stays_fixed_while_one_walk_runs(env):
    led, clock = env

    def two_days_pass():
        clock.now += 2 * DAY

    assert _drain(led, clock, between=two_days_pass)[0] == ORDER

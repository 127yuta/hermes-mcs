"""Synthetic announcements about updates: who sees which type, one bell per event, and nothing read about patients."""
import json
import os
import sqlite3
import time
from contextlib import closing
from types import SimpleNamespace

import pytest

import homecare_notifications
import ledger
import local_chat_homecare
import local_chat_news
import mcs_util
import update_journal
import update_offer
import update_reservation
from homecare_notification_testkit import _setup_tenant
from homecare_notification_testkit import db as db  # noqa: F401

NOW = 1_800_000_000.0
HEAD = "a" * 40
CHANGELOG = """## [1.5.2]
**合成の要約2。**
### 新機能
- 合成の機能2

## [1.5.1]
### 更新時の注意
- 合成の注意1
"""


@pytest.fixture
def data(tmp_path, monkeypatch):
    root = tmp_path / "data"
    root.mkdir()
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git/HEAD").write_text(HEAD)
    (tmp_path / "CHANGELOG.md").write_text(CHANGELOG)
    monkeypatch.setattr(mcs_util, "_load_config", lambda *_a, **_k: {})
    return root


def _offer(data, tag="v1.6.0", **changes):
    update_offer.write(data, update_offer.build(
        {"tag": "v1.5.2", "sha": HEAD}, target={"tag": tag, "sha": "b" * 40},
        plan={"route": "apply", "blockers": [], "reinstall": [], "restarts": [], "rollback": "program"},
        versions=[{"version": "1.6.0", "summary": "合成の要約3。", "before": "", "features": "", "fixes": "",
                   "notes": "", "cut": []}], now=NOW, **changes))


def _journal(data, applied=(), attempts=None):
    update_journal.save_state(str(data / "update_state.json"), {
        **update_journal.default_state(), "applied": list(applied), "attempts": attempts or {}})


def _server(data):
    return SimpleNamespace(live_ledger=None, homecare=data / "homecare.db", status_path=data / "status.json",
                           allowed=None, tailnet_host="synthetic.invalid")


def _titles(db, staff):
    return sorted(item["title"] for item in homecare_notifications.listing(db, actor=staff, category="system_notice")["items"])


def test_each_type_reaches_its_readers_once(db, data):
    admin, member, _other, _patient = _setup_tenant(db)
    _offer(data)
    _journal(data, applied=[{"tag": "v1.5.1", "at": NOW - 60}, {"tag": "v1.5.2", "at": NOW - 50}],
             attempts={"v1.5.8": {"result": "failed", "at": NOW - 40},
                       "v1.5.9": {"result": "rolled_back", "at": NOW - 30}})
    server = _server(data)
    assert local_chat_news.sync(db, server, now=NOW) > 0
    assert local_chat_news.sync(db, server, now=NOW + 60) == 0
    everyone = ["v1.5.2 に更新しました", "v1.5.9 から元の版へ戻しました"]
    assert _titles(db, member) == sorted(everyone)
    assert _titles(db, admin) == sorted([*everyone, "v1.5.8 への更新を行えませんでした", "新しい版 v1.6.0 があります"])


def _unreadable_provider_settings(monkeypatch):
    def refuse(*_a, **_k):
        raise mcs_util.ProviderSettingsUnreadable("provider_settings_unreadable")
    monkeypatch.setattr(mcs_util, "_load_config", refuse)
    monkeypatch.setattr(mcs_util, "load_config", refuse)


def test_unreadable_provider_settings_stop_neither_the_news_nor_the_posts_after_it(db, data, tmp_path, monkeypatch):
    _admin, member, _other, _patient = _setup_tenant(db)
    _journal(data, applied=[{"tag": "v1.5.2", "at": time.time() - 50}])
    store = ledger.Ledger(str(tmp_path / "posts.db"))
    try:
        store.ensure_patient(101)
        with store.db:
            store.db.execute(
                "INSERT INTO messages(message_id,project_id,sender_id,sender_name,profession,organization,"
                "posted_at_ts,first_seen,body_text,body_state,content_hash,reply_count) "
                "VALUES(10,101,71,'合成投稿者','','',100,200.0,'合成投稿','full',?,0)", ("a" * 64,))
        snapshot = ledger.publish_snapshot(str(tmp_path / "posts.db"), str(tmp_path / "snaps"))
    finally:
        store.close()
    _unreadable_provider_settings(monkeypatch)
    monkeypatch.setattr(local_chat_homecare, "_SYNC_MEMO", {})
    # A fresh runner's uptime can be below the system-alert interval, so the clock is pinned above it.
    monkeypatch.setattr(time, "monotonic", lambda: 100_000.0)
    local_chat_homecare.sync_notifications(db, snapshot, None, homecare_path=data / "homecare.db", server=_server(data))
    assert _titles(db, member) == ["v1.5.2 に更新しました"]
    [memo] = local_chat_homecare._SYNC_MEMO.values()
    assert memo["sysalert_at"] == 100_000.0
    assert homecare_notifications.project_sync_cursors(db) == {101: (200.0, 10)}


def test_a_room_restricted_launch_rings_no_bell_it_cannot_open(db, data):
    _setup_tenant(db)
    _offer(data)
    server = _server(data)
    server.allowed = {101}
    assert local_chat_news.sync(db, server, now=NOW) == 0


def test_a_staff_developer_is_told_what_an_administrator_is(db, data, monkeypatch):
    _admin, member, other, _patient = _setup_tenant(db)
    monkeypatch.setattr(local_chat_news, "developer_staff", lambda _cfg, _path: [member])
    _offer(data)
    local_chat_news.sync(db, _server(data), now=NOW)
    assert _titles(db, member) == ["新しい版 v1.6.0 があります"] and _titles(db, other) == []


def test_old_events_stay_history_without_a_bell(db, data):
    _admin, member, _other, _patient = _setup_tenant(db)
    _journal(data, applied=[{"tag": "v1.5.2", "at": NOW - local_chat_news.NOTIFY_WITHIN_S - 1}])
    assert local_chat_news.sync(db, _server(data), now=NOW) == 0 and _titles(db, member) == []
    assert [item["kind"] for item in local_chat_news.items(data, now=NOW)["items"]] == ["updated"]


def _approve(data, status, monkeypatch, start="morning", undo=False):
    begin, end = update_reservation.window(start, NOW)
    monkeypatch.setattr(update_reservation, "read", lambda *_a, **_k: {
        "tag": "v1.6.0", "status": status, "start": start, "at": NOW - 5, "undo": undo, "not_before": begin, "not_after": end})


@pytest.mark.parametrize("start, when", [("morning", "日の朝5時から7時の間"), ("now", "まもなく")])
def test_everyone_learns_of_a_planned_update_and_of_its_withdrawal(db, data, monkeypatch, start, when):
    _admin, member, _other, _patient = _setup_tenant(db)
    _journal(data)
    _approve(data, "waiting", monkeypatch, start)
    local_chat_news.sync(db, _server(data), now=NOW)
    assert _titles(db, member) == ["v1.6.0 への更新を予定しています"]
    [item] = local_chat_news.items(data, now=NOW)["items"]
    assert when in item["summary"]
    if start == "now":
        assert item["summary"].startswith("まもなく、")
    _approve(data, "cancelled", monkeypatch, start)
    kinds = [item["kind"] for item in local_chat_news.items(data, now=NOW)["items"]]
    assert kinds == (["cancelled"] if start == "morning" else [])
    _approve(data, "expired", monkeypatch, start)
    local_chat_news.sync(db, _server(data), now=NOW)
    assert ("v1.6.0 への更新は予定の時間に行われませんでした" in _titles(db, member)) is (start == "morning")


def test_a_missed_morning_is_told_after_a_long_absence_and_apart_from_a_failure(db, data, monkeypatch):
    _admin, member, _other, _patient = _setup_tenant(db)
    _journal(data)
    begin, end = update_reservation.window("morning", NOW)
    row = {"command_id": "c", "tag": "v1.6.0", "start": "morning", "undo": False, "not_before": begin, "not_after": end}
    monkeypatch.setattr(update_reservation, "read", lambda *_a, **_k: {**row, "at": NOW, "status": "failed", "detail": detail})
    for detail, kinds in (("reservation_expired", ["missed"]), ("reservation_expired restart:x", ["missed"]),
                          ("tree_dirty_after_lock", []), (None, [])):
        assert [item["kind"] for item in local_chat_news.items(data, now=end + 60)["items"]] == kinds
    monkeypatch.undo()
    receipt = {"scheduled": True, "cmd": update_reservation.SCHEDULE, "command_id": "11111111-1111-4111-8111-111111111111",
               "tag": "v1.6.0", "target_sha": "b" * 40, "base_sha": HEAD, "actor": "staff:1", "reason": "synthetic",
               "start": "morning", "not_before": begin, "not_after": end}
    with closing(sqlite3.connect(data / "ledger.db")) as runtime, runtime:
        runtime.execute("CREATE TABLE command_receipts(command_id TEXT,receipt_json TEXT,outcome TEXT,processed_at REAL)")
        runtime.execute("INSERT INTO command_receipts VALUES(?,?,'applied',?)", (receipt["command_id"], json.dumps(receipt), NOW))
    back = NOW + 5 * 86400
    assert update_reservation.read(data / "ledger.db", {}, now=back) is None        # nothing that old can be run or cancelled
    local_chat_news.sync(db, _server(data), now=back)
    assert _titles(db, member) == ["v1.6.0 への更新は予定の時間に行われませんでした"]
    assert local_chat_news.items(data, now=back)["items"][0]["at"] == end


def test_an_undo_is_announced_and_its_failure_reaches_the_developers(db, data, monkeypatch):
    _admin, member, _other, _patient = _setup_tenant(db)
    _journal(data)
    _approve(data, "starting", monkeypatch, "now", undo=True)
    local_chat_news.sync(db, _server(data), now=NOW)
    assert _titles(db, member) == ["v1.6.0 を元の版へ戻します"]
    for status, expected in (("rollback_failed", ["undo_failed"]), ("expired", ["undo_failed"]), ("interrupted_recovered", ["undo_failed"]),
                             ("developer_not_registered", ["undo_failed"]), ("rolled_back", [])):
        _approve(data, status, monkeypatch, "now", undo=True)
        found = local_chat_news.items(data, now=NOW)["items"]
        assert [item["kind"] for item in found] == expected and not any(item["everyone"] for item in found)


@pytest.mark.parametrize("result", ["merge_aborted", "interrupted_pre_merge", "mixed_tree_reset", "post_merge_reverted"])
def test_an_interrupted_update_that_was_put_back_is_news_but_an_interrupted_undo_is_no_failed_update(db, data, monkeypatch, result):
    admin, member, _other, _patient = _setup_tenant(db)
    _journal(data, attempts={"v1.6.0": {"result": result, "at": NOW - 5}})
    _approve(data, "interrupted_recovered", monkeypatch)
    local_chat_news.sync(db, _server(data), now=NOW)
    assert _titles(db, admin) == ["v1.6.0 への更新を行えませんでした"] and _titles(db, member) == []
    _journal(data, applied=[{"tag": "v1.6.0", "at": NOW - 50}], attempts={"rollback:v1.6.0": {"result": result, "at": NOW - 5}})
    _approve(data, "interrupted_recovered", monkeypatch, "now", undo=True)
    assert [item["kind"] for item in local_chat_news.items(data, now=NOW)["items"]] == ["undo_failed", "updated"]


def test_everyone_learns_that_a_removed_developers_planned_update_is_off(db, data, monkeypatch):
    _admin, member, _other, _patient = _setup_tenant(db)
    _journal(data)
    _approve(data, "developer_not_registered", monkeypatch)
    local_chat_news.sync(db, _server(data), now=NOW)
    assert _titles(db, member) == ["v1.6.0 への更新の予定を取り消しました"]


@pytest.mark.parametrize("reason", ["developer_not_registered", "developer_not_registered restart:x", "update_disabled"])
def test_withdrawal_at_the_last_check_still_reaches_everyone(db, data, monkeypatch, reason):
    admin, member, _other, _patient = _setup_tenant(db)
    _journal(data, attempts={"v1.6.0": {"result": "failed", "at": NOW, "detail": reason}})
    monkeypatch.setattr(update_reservation, "read", lambda *_a, **_k: {
        "tag": "v1.6.0", "status": "failed", "detail": reason, "start": "morning", "at": NOW - 5, "undo": False})
    local_chat_news.sync(db, _server(data), now=NOW)
    withdrawn = "v1.6.0 への更新の予定を取り消しました"
    assert _titles(db, member) == [withdrawn]
    assert _titles(db, admin) == sorted([withdrawn, "v1.6.0 への更新を行えませんでした"])


def test_a_later_success_replaces_the_failure_of_the_same_version(data):
    _journal(data, applied=[{"tag": "v1.5.2", "at": NOW}], attempts={"v1.5.2": {"result": "failed", "at": NOW - 10}})
    assert [item["kind"] for item in local_chat_news.items(data, now=NOW)["items"]] == ["updated"]


def test_a_failed_retry_keeps_the_rollback_until_the_version_is_applied_again(db, data):
    admin, member, _other, _patient = _setup_tenant(db)
    server = _server(data)
    attempts = {"v1.5.2": {"result": "failed", "at": NOW - 10, "returned_at": NOW - 20}}
    _journal(data, attempts=attempts)
    local_chat_news.sync(db, server, now=NOW)
    returned = "v1.5.2 から元の版へ戻しました"
    assert _titles(db, member) == [returned]
    assert _titles(db, admin) == sorted([returned, "v1.5.2 への更新を行えませんでした"])
    assert local_chat_news.sync(db, server, now=NOW + 10) == 0
    _journal(data, applied=[{"tag": "v1.5.2", "at": NOW}], attempts=attempts)
    assert [item["kind"] for item in local_chat_news.items(data, now=NOW)["items"]] == ["updated"]


def test_an_unreadable_journal_is_not_reported_as_no_news(data):
    (data / "update_state.json").write_text("not json")
    assert local_chat_news.items(data, now=NOW) == {"offer": "none", "checked_at": None, "readable": False, "items": []}


def _read(data, user, monkeypatch, query="", allowed=None):
    monkeypatch.setattr(update_offer.time, "time", lambda: NOW)
    server, sent = _server(data), []
    server.allowed = allowed
    handler = SimpleNamespace(server=server, user=user, _audit=lambda *a, **k: True,
                              _json=lambda status, body: sent.append((status, json.loads(json.dumps(body)))),
                              _send=lambda status: sent.append((status, None)),
                              _error=lambda status, code: sent.append((status, code)))
    local_chat_news.read(handler, query)
    [answer] = sent
    return answer


def test_the_page_shows_a_member_only_what_concerns_everyone(data, monkeypatch):
    _offer(data, rolled_back=True)
    _journal(data, applied=[{"tag": "v1.5.1", "at": NOW - 60}, {"tag": "v1.5.2", "at": NOW - 50}],
             attempts={"v1.5.8": {"result": "failed", "at": NOW - 40}})
    status, seen = _read(data, {"staff_id": 2, "admin": 0}, monkeypatch)
    assert status == 200 and seen["offer"] is None
    assert [item["kind"] for item in seen["items"]] == ["updated", "updated"]
    assert [version["features"] for version in seen["items"][0]["versions"]] == ["- 合成の機能2"]
    assert [version["notes"] for version in seen["items"][1]["versions"]] == ["- 合成の注意1"]
    _status, all_of_it = _read(data, {"staff_id": 1, "admin": 1}, monkeypatch)
    assert [item["kind"] for item in all_of_it["items"]] == ["available", "failed", "updated", "updated"]
    first = all_of_it["items"][0]
    assert first["rolled_back"] is True and first["versions"][0]["summary"] == "合成の要約3。"
    assert first["url"] == "https://github.com/127yuta/hermes-mcs/releases/tag/v1.6.0"


def test_a_version_left_since_the_last_check_is_offered_with_its_warning(data, monkeypatch):
    _offer(data)
    for attempts, warned in (({}, False), ({"v1.6.0": {"result": "failed", "at": NOW - 10, "returned_at": NOW - 40}}, True)):
        _journal(data, attempts=attempts)
        _status, seen = _read(data, {"staff_id": 1, "admin": 1}, monkeypatch)
        assert [item["rolled_back"] for item in seen["items"] if item["kind"] == "available"] == [warned]


def test_news_only_managers_see_takes_no_place_from_everyones(db, data, monkeypatch):
    admin, member, _other, _patient = _setup_tenant(db)
    many = local_chat_news.HISTORY + 2
    _journal(data, applied=[{"tag": "v1.5.2", "at": NOW - 500}],
             attempts={f"v1.6.{n}": {"result": "failed", "at": NOW - n} for n in range(many)})
    _status, seen = _read(data, {"staff_id": 2, "admin": 0}, monkeypatch)
    assert [item["kind"] for item in seen["items"]] == ["updated"]
    _status, managed = _read(data, {"staff_id": 1, "admin": 1}, monkeypatch)
    assert [item["kind"] for item in managed["items"]] == ["failed"] * local_chat_news.HISTORY + ["updated"]
    local_chat_news.sync(db, _server(data), now=NOW)
    assert _titles(db, member) == ["v1.5.2 に更新しました"]
    assert sorted(_titles(db, admin)) == sorted(item["title"] for item in managed["items"])


def test_the_page_answers_without_developer_rights_while_provider_settings_are_unreadable(data, monkeypatch):
    _offer(data)
    _unreadable_provider_settings(monkeypatch)
    status, seen = _read(data, {"staff_id": 1, "admin": 1}, monkeypatch)
    assert status == 200 and [(item["kind"], item["manage"]) for item in seen["items"]] == [("available", False)]
    assert _read(data, {"staff_id": 2, "admin": 0}, monkeypatch)[0] == 200


def test_the_page_refuses_restricted_and_unidentified_readers(data, monkeypatch):
    assert _read(data, None, monkeypatch)[0] == 403
    assert _read(data, {"staff_id": 1, "admin": 1}, monkeypatch, allowed={1})[0] == 403
    assert _read(data, {"staff_id": 1, "admin": 1}, monkeypatch, query="x=1") == (400, "bad_request")


def test_a_missing_changelog_leaves_the_link_and_the_fixed_summary(data, monkeypatch):
    (data.parent / "CHANGELOG.md").unlink()
    _journal(data, applied=[{"tag": "v1.5.2", "at": NOW}])
    _status, seen = _read(data, {"staff_id": 2, "admin": 0}, monkeypatch)
    [item] = seen["items"]
    assert item["versions"] == [] and item["summary"] and item["url"].endswith("/v1.5.2")


def test_history_reads_once_and_keeps_each_update_window(data, monkeypatch):
    log = data.parent / "CHANGELOG.md"
    text = "## [1.5.3]\n### 改善\n- 合成の改善3\n\n" + CHANGELOG
    log.write_text(text)
    _journal(data, applied=[{"tag": "v1.5.1", "at": NOW - 60}, {"tag": "v1.5.3", "at": NOW - 30}])
    original = local_chat_news.safe_io.read_regular_nofollow
    sizes = []

    def track(path, size, *args, **kwargs):
        if os.fspath(path) == str(log):
            sizes.append(size)
        return original(path, size, *args, **kwargs)

    monkeypatch.setattr(local_chat_news.safe_io, "read_regular_nofollow", track)
    for _ in range(2):
        status, result = _read(data, {"staff_id": 2, "admin": 0}, monkeypatch)
        assert status == 200
        new, old = result["items"]
        assert [v["version"] for v in new["versions"]] == ["1.5.2", "1.5.3"]
        assert new["versions"][1]["improvements"] == "- 合成の改善3"
        assert [v["version"] for v in old["versions"]] == ["1.5.1"]
    assert sizes == [log.stat().st_size]
    # Do not reuse text from an atomic replacement of the same length and mtime.
    replacement = log.with_suffix(".tmp")
    replacement.write_text(text.replace("改善3", "改善4"))
    os.utime(replacement, ns=(log.stat().st_atime_ns, log.stat().st_mtime_ns))
    replacement.replace(log)
    _, changed = _read(data, {"staff_id": 2, "admin": 0}, monkeypatch)
    assert changed["items"][0]["versions"][-1]["improvements"] == "- 合成の改善4"
    assert len(sizes) == 2


def test_first_install_never_names_an_older_release_as_the_current_one(data, monkeypatch):
    _journal(data, applied=[{"tag": "v1.5.3", "at": NOW}])
    status, answer = _read(data, {"staff_id": 2, "admin": 0}, monkeypatch)
    [item] = answer["items"]
    assert status == 200 and item["tag"] == "v1.5.3" and item["versions"] == []
    assert item["summary"] and item["url"].endswith("/v1.5.3")


def test_changed_or_oversized_history_does_not_replace_the_offered_version(data, monkeypatch):
    _journal(data, applied=[{"tag": "v1.5.2", "at": NOW - 60}])
    _offer(data)
    log = data.parent / "CHANGELOG.md"
    original = local_chat_news.safe_io.read_regular_nofollow

    def grow(path, *args, **kwargs):
        if os.fspath(path) == str(log):
            log.write_text(CHANGELOG + "x")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(local_chat_news.safe_io, "read_regular_nofollow", grow)
    for size in (log.stat().st_size - 1, log.stat().st_size + 10):
        monkeypatch.setattr(local_chat_news, "CHANGELOG_LIMIT", size)
        status, answer = _read(data, {"staff_id": 1, "admin": 1}, monkeypatch)
        offer, past = answer["items"]
        assert status == 200 and offer["versions"][0]["summary"] == "合成の要約3。"
        assert past["versions"] == []


def test_a_candidate_build_announces_the_newest_release_it_contains(db, data, monkeypatch):
    """Agent-run upgrades apply fixed candidate commits instead of release tags: the newest notice
    must not stall at the last release the tag lane applied."""
    _admin, member, _other, _patient = _setup_tenant(db)
    sha = "c" * 40
    monkeypatch.setattr(local_chat_news, "_contained_release", lambda _checkout, s: "v1.5.2" if s == sha else None)
    _journal(data, applied=[{"tag": "v1.5.1", "at": NOW - 600}, {"tag": f"candidate:{sha}", "at": NOW - 60}])
    assert local_chat_news.sync(db, _server(data), now=NOW) > 0
    assert _titles(db, member) == ["v1.5.2 に更新しました"]
    found = local_chat_news.items(data, now=NOW)["items"]
    assert [(item["kind"], item["tag"], item.get("latest")) for item in found] == [
        ("updated", "v1.5.2", True), ("updated", "v1.5.1", False)]
    assert found[0]["since"] == "v1.5.1"
    [versions, _rest] = list(local_chat_news._versions(found, data))[:2]
    assert [version["version"] for version in versions] == ["1.5.2"]
    assert _rest and [version["version"] for version in _rest] == ["1.5.1"]


def test_no_notice_is_synthesized_when_the_candidate_contains_only_the_release_already_applied(db, data, monkeypatch):
    _setup_tenant(db)
    sha = "c" * 40
    monkeypatch.setattr(local_chat_news, "_contained_release", lambda _checkout, s: "v1.5.1")
    _journal(data, applied=[{"tag": "v1.5.1", "at": NOW - 600}, {"tag": f"candidate:{sha}", "at": NOW - 60}])
    found = local_chat_news.items(data, now=NOW)["items"]
    assert [(item["kind"], item["tag"]) for item in found] == [("updated", "v1.5.1")]
    assert found[0].get("latest") is True


def test_an_unreadable_candidate_commit_synthesizes_nothing(db, data, monkeypatch):
    _setup_tenant(db)
    monkeypatch.setattr(local_chat_news, "_contained_release", lambda *_a: None)
    _journal(data, applied=[{"tag": "v1.5.1", "at": NOW - 600}, {"tag": "candidate:" + "c" * 40, "at": NOW - 60}])
    found = local_chat_news.items(data, now=NOW)["items"]
    assert [(item["kind"], item["tag"]) for item in found] == [("updated", "v1.5.1")]
    assert found[0].get("latest") is True


def test_a_release_row_newer_than_every_candidate_synthesizes_nothing(db, data, monkeypatch):
    _setup_tenant(db)
    monkeypatch.setattr(local_chat_news, "_contained_release", lambda *_a: "v1.5.2")
    _journal(data, applied=[{"tag": "candidate:" + "c" * 40, "at": NOW - 600}, {"tag": "v1.5.1", "at": NOW - 60}])
    found = local_chat_news.items(data, now=NOW)["items"]
    assert [(item["kind"], item["tag"]) for item in found] == [("updated", "v1.5.1")]


def test_contained_release_reads_the_newest_merged_release_tag(tmp_path):
    """The git seam itself: synthetic tags in a throwaway repository, newest first."""
    import subprocess
    repo = tmp_path / "repo"
    repo.mkdir()
    env = {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "PATH": "/usr/bin:/bin",
           "GIT_AUTHOR_NAME": "s", "GIT_AUTHOR_EMAIL": "s@s", "GIT_COMMITTER_NAME": "s", "GIT_COMMITTER_EMAIL": "s@s"}
    def git(*args):
        subprocess.run(["/usr/bin/git", "-C", str(repo), *args], check=True, env=env,
                       capture_output=True)
    git("init", "-q")
    (repo / "f").write_text("1")
    git("add", "f")
    git("commit", "-qm", "one")
    git("tag", "v1.4.0")
    git("tag", "-a", "v1.5.1", "-m", "annotated")
    (repo / "f").write_text("2")
    git("commit", "-qam", "two")
    sha = subprocess.run(["/usr/bin/git", "-C", str(repo), "rev-parse", "HEAD"],
                         check=True, env=env, capture_output=True, text=True).stdout.strip()
    assert local_chat_news._contained_release(str(repo), sha) == "v1.5.1"
    assert local_chat_news._contained_release(str(repo), "0" * 40) is None


def test_the_synthesized_notice_rings_once_however_often_the_candidate_line_moves(db, data, monkeypatch):
    _admin, member, _other, _patient = _setup_tenant(db)
    first, second = "c" * 40, "d" * 40
    monkeypatch.setattr(local_chat_news, "_contained_release", lambda _checkout, _s: "v1.5.2")
    _journal(data, applied=[{"tag": "v1.5.1", "at": NOW - 600}, {"tag": f"candidate:{first}", "at": NOW - 60}])
    assert local_chat_news.sync(db, _server(data), now=NOW) > 0
    assert _titles(db, member) == ["v1.5.2 に更新しました"]
    _journal(data, applied=[{"tag": "v1.5.1", "at": NOW - 600}, {"tag": f"candidate:{first}", "at": NOW - 60},
                            {"tag": f"candidate:{second}", "at": NOW - 10}])
    assert local_chat_news.sync(db, _server(data), now=NOW) == 0
    assert _titles(db, member) == ["v1.5.2 に更新しました"]

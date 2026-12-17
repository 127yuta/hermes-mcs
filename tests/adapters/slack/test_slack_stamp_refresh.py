"""Refresh already delivered Slack cards through a temporary ledger and the fake worker."""

import asyncio
import hashlib
import json
from types import SimpleNamespace
import time

import pytest

import collection_stages
import notify_cards
import notify_cmds
import slack_testkit
import stamp_write
from adapters.slack.actions import Actions
from adapters.slack.cards import STAMP_MENU_ACTION, render
from mcs_payload import normalize_message
from notify_testkit import NOW, _card, _dispatch, _intent, _latest_render, _seed_thread
from self_identity import record_station_staff
from slack_actions_testkit import App, ack, click, command
from slack_testkit import SLACK, _granted_card, _mkworld, _updates, isolated_slack_ledger as led

__all__ = ["led"]


def _post(kind=None, *, own=True):
    reactions = [] if kind is None else [{"type": kind, "count": 1, "self_reacted": own}]
    return normalize_message({"id": 100, "comment": "合成の連絡", "user": {"id": 11},
                              "created_at": "2026-09-21T09:00:00+09:00", "reactions": reactions}, 1)


def _refresh(led, post):
    adapter = SimpleNamespace(set_deadline=lambda deadline: None, fetch_message_metadata=lambda pid, mid: post)
    result = {}
    collection_stages.stage_metadata_shadow(adapter, led, result, time.monotonic() + 60,
                                             publish=True, cfg=SLACK)
    return result["metadata_shadow"]


def _deliver(world, led):
    asyncio.run(_granted_card(world.worker, led, world.root))


@pytest.mark.parametrize("expired", [False, True])
def test_self_only_stamp_changes_the_existing_menu_and_undo_clears_it(led, monkeypatch, expired):
    clock = [NOW]
    monkeypatch.setattr(time, "time", lambda: clock[0])
    monkeypatch.setattr(stamp_write, "enabled", lambda cfg, actor=None: True)
    _seed_thread(led, mids=(100,))
    with led.db:
        record_station_staff(led.db, [{"staff_id": 11, "is_self": True}])
        led.db.execute("UPDATE messages SET sender_id=11,posted_at_ts=?", (NOW - 300,))
    led.save_metadata_shadow(_post(), publish=True)
    assert _dispatch(led, _intent(led, payload={"message_ids": [100]}), SLACK)["dispatched"]
    w = _mkworld(led)
    _deliver(w, led)
    original = _card(led)
    assert original["delivery_state"] == "delivered"
    if expired:
        clock[0] += 8 * 86400
        with led.db:
            led.db.execute("DELETE FROM notification_action_tokens WHERE expires_at<?", (clock[0],))
    # Expiry, maintenance and an unchanged stamp must not produce an edit.
    assert notify_cards.rerender_message_cards(led, SLACK, 1, 100) == []
    for index, (kind, label) in enumerate([("viewed", "👀見ました"), ("good", "👍いいね"), (None, None)], 1):
        clock[0] += 86400 if expired else 600
        stats = _refresh(led, _post(kind))
        assert stats["reactions_changed"] == stats["card_updates"] == 1
        assert _latest_render(led)["op"] == "update"
        _deliver(w, led)
        assert len(_updates(w)) == index
        edit = _updates(w)[-1]
        assert edit["ts"] == original["message_id"]
        menu, = [e for b in edit["blocks"] if b["type"] == "actions"
                 for e in b["elements"] if e.get("action_id") == STAMP_MENU_ACTION]
        if label:
            assert menu["initial_option"]["text"]["text"] == label + "✓（押印済み）"
            assert any(o["text"]["text"] == label + "✓（取消）" for o in menu["options"])
        else:
            assert "initial_option" not in menu
        assert not any("スタンプ" in e.get("text", "") for b in edit["blocks"]
                       if b["type"] == "context" for e in b["elements"])
        assert _card(led)["source_generation"] == original["source_generation"]
        assert notify_cards.rerender_message_cards(led, SLACK, 1, 100) == []
    assert sum(method == "create" for method, _ in w.client.calls) == 1


@pytest.mark.parametrize("account,seconds,expected", [
    (77, 90, "MCSで確認済み"), (None, 210, "本人IDを取得できません"),
    (78, 300, "設定と異なります"), (78, 301, "設定と異なります"), (77, 2150, "有効期限が切れました"),
    (77, 1201, "有効期限が切れました"),
])
def test_press_follows_the_approved_command_past_the_card_edit(led, monkeypatch, account, seconds, expected):
    """Real notification intake, receipt and menu renewal. No I/O outside the fake worker."""
    clock = [NOW]
    monkeypatch.setattr(time, "time", lambda: clock[0])
    cfg = {**SLACK, "stamps": {"operators": ["slack:T_SYNTHETIC:U_OPERATOR"]}, "mcs_account_user_id": 77}
    monkeypatch.setattr(slack_testkit, "SLACK", cfg)
    _seed_thread(led, mids=(100,))
    post = _post()
    with led.db:
        record_station_staff(led.db, [{"staff_id": 11, "is_self": True}])
        led.db.execute("UPDATE messages SET sender_id=11,posted_at_ts=?,content_hash=?",
                       (NOW - 300, hashlib.sha256(post.body_html.encode()).hexdigest()))
    led.save_metadata_shadow(post, publish=True)
    assert _dispatch(led, _intent(led, payload={"message_ids": [100]}), cfg)["dispatched"]
    w = _mkworld(led)
    _deliver(w, led)
    original = _card(led)
    app = App()
    app.client = w.client
    settings = {**slack_testkit.SCOPE, "route_epoch": 1, "allowed_user_ids": {"U_OPERATOR"},
                "project_ids": {1}, "data_root": str(w.root)}
    actions = Actions(app, settings, w.dirs, w.reg, w.sender, lambda *a, **kw: None)
    actions.register()
    blocks = render(json.loads(_latest_render(led)["spec_json"]))[1]
    choices, = [e["options"] for b in blocks if b["type"] == "actions"
                for e in b["elements"] if e.get("action_id") == STAMP_MENU_ACTION]
    token, = [o["value"] for o in choices if o["text"]["text"] == "👀見ました"]
    body, _ = click(ts=original["message_id"])
    clock[0] += 1
    asyncio.run(actions._action(ack, body, {"type": "static_select", "action_id": STAMP_MENU_ACTION,
                                           "selected_option": {"value": token}}))
    env = command(w.dirs)
    expired_on_arrival = seconds == 1201
    if expired_on_arrival:
        clock[0] += seconds
    result = {"errors": []}
    notify_cmds.drain_int_commands(led, result, cfg, str(w.root))
    assert not result["errors"]
    asyncio.run(actions.sweep_followups())
    assert (w.reg.followup(env["command_id"]) is None) is expired_on_arrival
    assert len(w.client.ephemeral_calls) == (2 if expired_on_arrival else 1)
    assert "確認中" in w.client.ephemeral_calls[0]["text"]
    calls = []

    def fetch(pid, mid, *, parent_id):
        assert (pid, mid, parent_id) == (1, 100, None)
        calls.append("get")
        return _post("viewed" if "add" in calls else None)

    def write(mid, reaction_type=None, *, cancel=False):
        assert (mid, reaction_type, cancel) == (100, "viewed", False)
        calls.append("add")

    api = SimpleNamespace(self_profile=lambda: {"sender_id": account},
                          fetch_message_metadata=fetch, write_reaction=write)
    if not expired_on_arrival:
        clock[0] += seconds
    held = seconds == 301
    if held:
        with led.db:
            led.db.execute(
                "INSERT INTO notification_render_parts(delivery_id,part_id,kind,idx,state,payload_sha256,updated_at) "
                "VALUES(?, 'synthetic-hold', 'body_part', 201, 'pending', ?, ?)",
                (_latest_render(led)["delivery_id"], "b" * 64, clock[0]))
    outcomes = stamp_write.drain(led, api, cfg, str(w.root), time.monotonic() + 60)
    success = account == 77 and seconds <= stamp_write.INTENT_MAX_AGE_S
    assert outcomes["confirmed" if success else "rejected"] == (0 if expired_on_arrival else 1)
    assert calls == (["get", "add", "get"] if success else [])
    if not success and not expired_on_arrival:
        reason = "intent_expired" if account == 77 else "account_mismatch" if account else "account_unverified"
        assert outcomes[reason] == 1
    if held:
        notify_cards.sweep(led, cfg, now=clock[0])
        assert _card(led)["desired_render_rev"] == original["applied_render_rev"]
        with led.db:
            led.db.execute("UPDATE notification_render_parts SET state='not_sent' WHERE part_id='synthetic-hold'")
        notify_cards.sweep(led, cfg, now=clock[0] + 1)
        assert _card(led)["desired_render_rev"] == original["applied_render_rev"] + 1
        assert not calls
    clock[0] += 1
    _deliver(w, led)
    assert w.reg.token(token) is None
    assert len(_updates(w)) == 1 and _updates(w)[0]["ts"] == original["message_id"]
    menu, = [e for b in _updates(w)[0]["blocks"] if b["type"] == "actions"
             for e in b["elements"] if e.get("action_id") == STAMP_MENU_ACTION]
    assert ("initial_option" in menu) is success
    assert all(option["value"] != token for option in menu["options"])
    assert not notify_cards.rerender_message_cards(led, cfg, 1, 100, spent_stamp_token=token)
    for _ in range(2):
        asyncio.run(actions.sweep_followups())
    assert len(w.client.ephemeral_calls) == 2
    answer = w.client.ephemeral_calls[-1]
    assert answer["user"] == "U_OPERATOR" and answer["channel"] == "C_SYNTHETIC"
    assert expected in answer["text"]
    assert not w.reg.followups()

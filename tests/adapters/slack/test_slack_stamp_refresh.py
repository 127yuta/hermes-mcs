"""Refresh already delivered Slack cards through a temporary ledger and the fake worker."""

import asyncio
from types import SimpleNamespace
import time

import pytest

import collection_stages
import notify_cards
import stamp_write
from adapters.slack.cards import STAMP_MENU_ACTION
from mcs_payload import normalize_message
from notify_testkit import NOW, _card, _dispatch, _intent, _latest_render, _seed_thread
from self_identity import record_station_staff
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

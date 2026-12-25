"""Card sweep publishes each newly issued render once while still republishing stale unpublished renders."""
from __future__ import annotations

import os

import notify_card_maintenance
import notify_spool
from notify_testkit import (
    CFG, NOW, _begin, _dispatch, _intent, _latest_render, _msg, _patient,
    _receipt, _settle_bodies, led,
)

__all__ = ["led"]


def _deliver_card(led, pid: int, mid: int, idx: int) -> int:
    _patient(led, pid, name=f"患者{idx}")
    _msg(led, mid, pid, body=f"合成本文{idx}")
    _dispatch(led, _intent(led, pid=pid, payload={"message_ids": [mid]}), CFG, now=NOW)
    card_id = led.db.execute(
        "SELECT card_id FROM notification_cards WHERE project_id=? AND root_message_id=?",
        (pid, mid),
    ).fetchone()["card_id"]
    render = _latest_render(led, card_id)
    _begin(led, render, n=idx)
    _receipt(led, render, f"{idx:016x}", message_id=f"m-{idx}", n=10 + idx)
    _settle_bodies(led, render)
    return card_id


def test_sweep_publishes_newly_issued_renders_once(led, monkeypatch):
    card1 = _deliver_card(led, pid=1, mid=100, idx=1)
    card2 = _deliver_card(led, pid=2, mid=200, idx=2)
    led.db.execute(
        "UPDATE messages SET body_text=?, content_hash=? WHERE message_id=100",
        ("合成本文1 更新", f"{1100:064x}"),
    )
    led.db.execute(
        "UPDATE messages SET body_text=?, content_hash=? WHERE message_id=200",
        ("合成本文2 更新", f"{1200:064x}"),
    )
    led.db.commit()

    published: list[str] = []
    real_publish = notify_spool.publish_file

    def spy_publish(directory, name, raw):
        published.append(name)
        return real_publish(directory, name, raw)

    monkeypatch.setattr(notify_spool, "publish_file", spy_publish)
    out = notify_card_maintenance.sweep(led, CFG, now=NOW + 10)

    r1 = _latest_render(led, card1)
    r2 = _latest_render(led, card2)
    assert out == {"scanned": 2, "updated": 2, "republished": 2}
    assert published == [f"{r1['delivery_id']}.json", f"{r2['delivery_id']}.json"]
    assert r1["spec_published"] == 1 and r2["spec_published"] == 1


def test_sweep_still_republishes_stale_unpublished_render(led, monkeypatch):
    card1 = _deliver_card(led, pid=1, mid=100, idx=1)
    card2 = _deliver_card(led, pid=2, mid=200, idx=2)

    # Seed an older queued render whose spec file never published.
    _patient(led, 3, name="患者3")
    _msg(led, 300, 3, body="合成本文3")
    _dispatch(led, _intent(led, pid=3, payload={"message_ids": [300]}), CFG, now=NOW)
    stale_card = led.db.execute(
        "SELECT card_id FROM notification_cards WHERE project_id=3 AND root_message_id=300"
    ).fetchone()["card_id"]
    stale_render = _latest_render(led, stale_card)
    stale_did = stale_render["delivery_id"]
    led.db.execute(
        "UPDATE notification_renders SET spec_published=0 WHERE delivery_id=?",
        (stale_did,),
    )
    led.db.commit()
    dirs = notify_spool.notify_dirs(notify_spool.data_root(led))
    stale_path = os.path.join(dirs["discord_render"], f"{stale_did}.json")
    if os.path.exists(stale_path):
        os.unlink(stale_path)

    led.db.execute(
        "UPDATE messages SET body_text=?, content_hash=? WHERE message_id=100",
        ("合成本文1 更新", f"{1100:064x}"),
    )
    led.db.execute(
        "UPDATE messages SET body_text=?, content_hash=? WHERE message_id=200",
        ("合成本文2 更新", f"{1200:064x}"),
    )
    led.db.commit()

    published: list[str] = []
    real_publish = notify_spool.publish_file

    def spy_publish(directory, name, raw):
        published.append(name)
        return real_publish(directory, name, raw)

    monkeypatch.setattr(notify_spool, "publish_file", spy_publish)
    out = notify_card_maintenance.sweep(led, CFG, now=NOW + 10)

    r1 = _latest_render(led, card1)
    r2 = _latest_render(led, card2)
    refreshed_stale = _latest_render(led, stale_card)
    assert out == {"scanned": 3, "updated": 2, "republished": 3}
    assert published == [
        f"{r1['delivery_id']}.json",
        f"{r2['delivery_id']}.json",
        f"{stale_did}.json",
    ]
    assert os.path.isfile(stale_path)
    assert r1["spec_published"] == 1
    assert r2["spec_published"] == 1
    assert refreshed_stale["delivery_id"] == stale_did
    assert refreshed_stale["spec_published"] == 1

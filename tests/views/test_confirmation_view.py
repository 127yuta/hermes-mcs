"""Synthetic per-message confirmation read: every source, withdrawal timing and unknown acquisition."""
import json

import confirmation_view
import notify_render
from self_identity import record_station_staff
from notify_testkit import NOW, _msg, _patient, led

__all__ = ["led"]


def _card(store, mid=100, shown=(100,), at=NOW):
    store.db.execute(
        """INSERT INTO notification_cards(card_key,kind,project_id,root_message_id,anchor_key,
                                          profile,application_id,guild_id,channel_id,created_at,updated_at)
           VALUES('card-test','thread',1,?, 'anchor','profile','app','guild','channel',?,?)""",
        (mid, at, at))
    card_id = store.db.execute("SELECT card_id FROM notification_cards WHERE card_key='card-test'").fetchone()[0]
    store.db.execute(
        """INSERT INTO notification_view_manifests(card_id,render_rev,source_generation,presentation_generation,
                                                    digest,shown,invalidated,created_at)
           VALUES(?,1,1,1,0,?,0,?)""", (card_id, json.dumps(list(shown)), at))
    manifest_id = store.db.execute("SELECT manifest_id FROM notification_view_manifests WHERE card_id=?",
                                   (card_id,)).fetchone()[0]
    card = dict(store.db.execute("SELECT * FROM notification_cards WHERE card_id=?", (card_id,)).fetchone())
    store.db.execute("UPDATE notification_cards SET source_fp=? WHERE card_id=?",
                     (notify_render.source_fingerprint(store.db, card), card_id))
    store.db.commit()
    return card_id, manifest_id


def test_confirmation_read_collects_all_sources_and_applies_withdrawal_times(led):
    _patient(led)
    _msg(led, 100, ts=NOW - 100)
    _msg(led, 101, parent=100, ts=NOW - 10)
    led.db.execute("UPDATE messages SET sender_id=8 WHERE message_id IN (100,101)")
    record_station_staff(led.db, [{"staff_id": 7, "is_self": False}, {"staff_id": 8, "is_self": True}])
    card_id, manifest_id = _card(led, at=NOW - 60)

    led.db.execute(
        """INSERT INTO notification_acknowledgements(card_id,manifest_id,actor,command_id,receipt_ref,created_at,withdrawn_at)
           VALUES(?,?,?,?,?,?,?)""",
        (card_id, manifest_id, "slack:team:user", "cmd-ack", "cmd-ack", NOW - 20, NOW + 20))
    led.db.execute(
        """INSERT INTO notification_triage(card_id,owner,state,revision,last_actor,updated_at)
           VALUES(?,'slack:team:owner','assigned',1,'slack:team:owner',?)""",
        (card_id, NOW - 30))
    led.db.execute(
        """INSERT INTO message_reaction_actors(message_id,actor_id,reaction_type,profession,observed_at,actor_name,organization,removed_at)
           VALUES(100,7,'done','薬剤師',?, '合成 薬剤師','自事業所',?)""",
        (NOW - 15, NOW + 30))
    led.db.execute(
        """INSERT INTO message_reaction_actors(message_id,actor_id,reaction_type,profession,observed_at,actor_name,organization,removed_at)
           VALUES(100,9,'done','医師',?, '他機関 医師','他事業所',NULL)""", (NOW - 14,))
    led.db.execute(
        """INSERT INTO message_reaction_actor_fetch(message_id,complete_at,checked_at,last_error)
           VALUES(100,?,?,NULL)""", (NOW, NOW))
    led.db.execute(
        """INSERT INTO artifacts(kind,project_id,message_id,content,model,meta,created_at)
           VALUES('signal_v1',1,100,?, 'human',?,?)""",
        (json.dumps({"state": "dismissed", "dismissed_by": "slack:team:user", "dismissed_at": NOW - 5}),
         json.dumps({"key": "signal-key", "type": "med_followup"}), NOW - 5))
    led.db.commit()

    found = confirmation_view.confirmations(led.db, [100], as_of=NOW)[100]
    sources = {row["source"] for row in found}
    assert {"card_ack", "card_assign", "mcs_stamp", "mcs_reply", "outside"} <= sources
    assert sum(row["source"] == "mcs_stamp" for row in found) == 1

    later = confirmation_view.confirmations(led.db, [100], as_of=NOW + 40)[100]
    assert "card_ack" not in {row["source"] for row in later}
    assert "mcs_stamp" not in {row["source"] for row in later}
    assert "mcs_reply" in {row["source"] for row in later}


def test_confirmation_states_separate_unfetched_from_absent_records(led):
    _patient(led)
    _msg(led, 200, ts=NOW - 100)
    _msg(led, 201, ts=NOW - 100)
    led.db.execute(
        "INSERT INTO message_reaction_actor_fetch(message_id,complete_at,checked_at,last_error) VALUES(200,?,?,NULL)",
        (NOW, NOW))
    led.db.commit()
    states = confirmation_view.confirmation_states(led.db, [200, 201], as_of=NOW)
    assert states[200]["confirmations"] == [] and states[200]["indeterminate"] is False
    assert states[201]["confirmations"] == [] and states[201]["indeterminate"] is True
    assert states[201]["stamp_observation"] == "not_fetched"


def test_stamp_observation_states_reads_all_posts_in_one_batch(led, monkeypatch):
    import stamp_read
    _patient(led)
    for mid in (300, 301, 302):
        _msg(led, mid, ts=NOW - 100)
    led.db.execute(
        "INSERT INTO message_reaction_actor_fetch(message_id,complete_at,checked_at,last_error) VALUES(300,?,?,NULL)",
        (NOW, NOW))
    led.db.commit()
    calls = []
    batch = stamp_read.reaction_actor_summaries

    def counted(db, ids, *, now=None):
        calls.append(list(ids))
        return batch(db, ids, now=now)

    monkeypatch.setattr(stamp_read, "reaction_actor_summaries", counted)
    states = confirmation_view.stamp_observation_states(led.db, [300, 301, 302], now=NOW)
    assert states == {300: "complete", 301: "not_fetched", 302: "not_fetched"}
    assert calls == [[300, 301, 302]]


def test_card_cannot_confirm_posts_first_displayed_after_the_action(led):
    _patient(led)
    _msg(led, 100, ts=NOW - 100)
    card, view = _card(led, at=NOW - 10)
    with led.db:
        led.db.execute("INSERT INTO notification_triage(card_id,state,owner,updated_at) VALUES(?,'assigned','owner',?)",
                       (card, NOW - 20))
        led.db.execute(
            """INSERT INTO notification_acknowledgements(card_id,manifest_id,actor,command_id,receipt_ref,created_at)
               VALUES(?,?,'owner','cmd-early','cmd-early',?)""", (card, view, NOW - 15))
    assert confirmation_view.confirmations(led.db, [100], as_of=NOW)[100] == []


def test_card_acknowledgements_are_read_in_batches_below_the_sqlite_variable_limit(led, monkeypatch):
    """有効なカードが多くても、カードの確認の照会は SQLite の変数上限を超えない。"""
    _patient(led)
    mids = (400, 401, 402)
    for mid in mids:
        _msg(led, mid, ts=NOW - 100)
    for mid in mids:
        card_id, manifest_id = _card(led, mid=mid, shown=(mid,), at=NOW - 40)
        led.db.execute("UPDATE notification_cards SET card_key=? WHERE card_id=?", (f"card-{mid}", card_id))
        led.db.execute(
            """INSERT INTO notification_acknowledgements(card_id,manifest_id,actor,command_id,receipt_ref,created_at)
               VALUES(?,?,?,?,?,?)""",
            (card_id, manifest_id, f"slack:team:user{mid}", f"cmd-{mid}", f"cmd-{mid}", NOW - 20))
    led.db.commit()
    monkeypatch.setattr(confirmation_view, "_BATCH", 2)
    # Other reads on this path bind more variables, so lowering the SQLite limit would
    # fail them first. Count the acknowledgement reads instead: three cards, two batches.
    statements = []
    led.db.set_trace_callback(statements.append)
    try:
        found = confirmation_view.confirmations(led.db, list(mids), as_of=NOW)
    finally:
        led.db.set_trace_callback(None)
    ack_reads = [sql for sql in statements if "FROM notification_acknowledgements" in sql]
    assert len(ack_reads) == 2
    assert {mid: [row["actor_ref"] for row in found[mid] if row["source"] == "card_ack"] for mid in mids} == {
        mid: [f"slack:team:user{mid}"] for mid in mids}


def test_only_active_acknowledgements_need_a_fingerprint_across_rooms(led, monkeypatch):
    for pid in (1, 2, 3):
        _patient(led, pid=pid)
    _msg(led, 501, ts=NOW - 100)
    _msg(led, 502, pid=2, ts=NOW - 100)
    _msg(led, 503, ts=NOW - 100)
    card, manifest = _card(led, mid=501, shown=(501, 502), at=NOW - 60)
    anchor = {"batch_message_ids": [501, 502], "batch_groups": {"1": [501], "2": [502]}}
    with led.db:
        led.db.execute("UPDATE notification_cards SET card_key='batch',anchor_key=? WHERE card_id=?",
                       (json.dumps(anchor), card))
        row = led.db.execute("SELECT * FROM notification_cards WHERE card_id=?", (card,)).fetchone()
        led.db.execute("UPDATE notification_cards SET source_fp=? WHERE card_id=?",
                       (notify_render.source_fingerprint(led.db, row), card))
        led.db.executemany(
            "INSERT INTO notification_acknowledgements(card_id,manifest_id,actor,command_id,created_at,withdrawn_at) "
            "VALUES(?,?,?,?,?,?)",
            [(card, manifest, actor, actor, NOW - 20, NOW + 10) for actor in ("first", "second")])
        led.db.execute("INSERT INTO notification_triage(card_id,state,owner,updated_at) VALUES(?,'assigned','owner',?)",
                       (card, NOW - 30))
    _card(led, mid=503, shown=(503,), at=NOW - 60)
    calls = []
    original = notify_render.source_fingerprint

    def counted(db, card):
        calls.append(card["card_id"])
        return original(db, card)

    monkeypatch.setattr(notify_render, "source_fingerprint", counted)

    def sources(at):
        calls.clear()
        rows = confirmation_view.confirmations(led.db, [502, 503], as_of=at)
        assert not rows[503]
        return [(r["source"], r["actor_ref"]) for r in rows[502]]

    assigned = [("card_assign", "owner")]
    assert sources(NOW - 21) == assigned
    assert calls == []
    assert sources(NOW) == assigned + [("card_ack", "first"), ("card_ack", "second")]
    assert calls == [card]
    assert sources(NOW + 10) == assigned
    assert calls == []
    # The moved post is no longer covered by the original source fingerprint.
    # Its assignment still belongs to the manifest that was visible when claimed.
    with led.db:
        led.db.execute("UPDATE messages SET project_id=3 WHERE message_id=502")
    assert sources(NOW) == assigned
    assert calls == [card]


def test_a_new_card_generation_cannot_validate_an_older_acknowledgement(led, monkeypatch):
    _patient(led)
    _msg(led, 601, ts=NOW - 100)
    card, manifest = _card(led, mid=601, shown=(601,), at=NOW - 60)
    with led.db:
        led.db.execute(
            "INSERT INTO notification_acknowledgements(card_id,manifest_id,actor,command_id,created_at) "
            "VALUES(?,?,'owner','cmd',?)", (card, manifest, NOW - 30))
    read = confirmation_view._by_card

    def replace_before_read(db, table, columns, card_ids):
        with db:
            db.execute("UPDATE notification_cards SET source_generation=source_generation+1 WHERE card_id=?", (card,))
        return read(db, table, columns, card_ids)

    monkeypatch.setattr(confirmation_view, "_by_card", replace_before_read)
    assert confirmation_view.confirmations(led.db, [601], as_of=NOW)[601] == []

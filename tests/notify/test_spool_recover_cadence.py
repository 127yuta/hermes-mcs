"""recover() cadence: the scan cost must not be paid every commands pass,
and the interval state must survive a restart (it lives in the ledger).
All fixtures synthetic."""
from __future__ import annotations

import json
import os
import time

import pytest

import notify_spool
from notify_testkit import (
    CFG,
    _dispatch,
    _intent,
    _latest_render,
    _seed_thread,
    led as led,  # noqa: F401  (fixture)
)


def _last_run(led):
    row = led.db.execute(
        "SELECT last_run_at FROM notify_recovery_state WHERE singleton=1").fetchone()
    return row[0] if row else None


def test_first_recover_run_records_the_cadence_row(led):
    assert _last_run(led) is None
    fixed = notify_spool.recover(led, CFG, {})
    assert "deferred" not in fixed
    assert _last_run(led) is not None


def test_immediate_second_run_is_deferred_without_scanning(led):
    notify_spool.recover(led, CFG, {})
    fixed = notify_spool.recover(led, CFG, {})
    assert fixed["deferred"] == "interval"
    assert fixed["republished"] == 0


def test_cadence_state_survives_a_restart(led):
    notify_spool.recover(led, CFG, {})
    path = led.db.execute("PRAGMA database_list").fetchone()[2]
    led.close()
    import ledger as ledger_mod
    reopened = ledger_mod.Ledger(path)
    try:
        fixed = notify_spool.recover(reopened, CFG, {})
        assert fixed["deferred"] == "interval"
    finally:
        reopened.close()


def test_deferred_run_still_publishes_the_send_policy_and_restore_holds(led):
    notify_spool.recover(led, CFG, {})
    flags = notify_spool.notify_dirs(notify_spool.data_root(led))["flags"]

    def published(name):
        with open(os.path.join(flags, name), encoding="utf-8") as f:
            return json.load(f)

    before = published("notify.json")
    with led.db:
        led.db.execute("INSERT INTO notification_restore_holds(delivery_id,reason,held_at) "
                       "VALUES ('syn-delivery','synthetic',?)", (time.time(),))
    killed = {**CFG, "notify": {**CFG["notify"], "interactive": None}}
    fixed = notify_spool.recover(led, killed, {})
    assert fixed["deferred"] == "interval"
    assert {k: v for k, v in published("notify.json").items() if k != "at"} \
        != {k: v for k, v in before.items() if k != "at"}
    assert published("restore_holds.json")["held_delivery_ids"] == ["syn-delivery"]


@pytest.mark.parametrize("offset", [-1, 1])
def test_timestamp_outside_cadence_window_executes_again(led, offset):
    notify_spool.recover(led, CFG, {})
    with led.db:
        led.db.execute(
            "UPDATE notify_recovery_state SET last_run_at=? WHERE singleton=1",
            (time.time() + offset * (notify_spool.RECOVER_INTERVAL_S + 1),))
    fixed = notify_spool.recover(led, CFG, {})
    assert "deferred" not in fixed


def test_noop_recover_skips_write_transaction_and_spec_json_read(led):
    _seed_thread(led)
    _dispatch(led, _intent(led))
    notify_spool.recover(led, CFG, {})
    with led.db:
        led.db.execute(
            "UPDATE notify_recovery_state SET last_run_at=? WHERE singleton=1",
            (time.time() - notify_spool.RECOVER_INTERVAL_S - 1,))

    sqls = []
    led.db.set_trace_callback(sqls.append)
    before_changes = led.db.total_changes
    try:
        fixed = notify_spool.recover(led, CFG, {})
    finally:
        led.db.set_trace_callback(None)

    assert "deferred" not in fixed
    assert fixed["republished"] == 0
    assert not any("BEGIN IMMEDIATE" in s.upper() for s in sqls)
    assert not any("UPDATE notification_renders" in s for s in sqls)
    assert not any("spec_json" in s for s in sqls)
    assert led.db.total_changes - before_changes == 1


def test_recover_republishes_missing_file_and_repairs_unpublished_flag(led):
    renders = []
    for i in (1, 2, 3):
        root = i * 100
        _seed_thread(led, pid=i, root=root, mids=(root, root + 1))
        _dispatch(led, _intent(led, pid=i, payload={"message_ids": [root, root + 1]}))
        row = led.db.execute(
            "SELECT r.* FROM notification_renders r "
            "JOIN notification_cards c ON c.card_id=r.card_id "
            "WHERE c.project_id=? ORDER BY r.render_rev DESC LIMIT 1",
            (i,)).fetchone()
        assert row is not None
        renders.append(row)

    missing, unmarked, healthy = renders
    render_dir = notify_spool.notify_dirs(notify_spool.data_root(led))["discord_render"]
    missing_path = os.path.join(render_dir, missing["delivery_id"] + ".json")
    os.unlink(missing_path)
    with led.db:
        led.db.execute(
            "UPDATE notification_renders SET spec_published=0 WHERE delivery_id=?",
            (unmarked["delivery_id"],))

    sqls = []
    led.db.set_trace_callback(sqls.append)
    try:
        fixed = notify_spool.recover(led, CFG, {})
    finally:
        led.db.set_trace_callback(None)

    assert fixed["republished"] == 1
    assert os.path.isfile(missing_path)
    for r in (missing, unmarked, healthy):
        row = led.db.execute(
            "SELECT spec_published FROM notification_renders WHERE delivery_id=?",
            (r["delivery_id"],)).fetchone()
        assert row["spec_published"] == 1
    spec_reads = [s for s in sqls if "SELECT spec_json" in s]
    assert len(spec_reads) == 1
    assert "WHERE delivery_id=" in spec_reads[0] and "AND state=" in spec_reads[0]
    render_updates = [s for s in sqls if s.lstrip().startswith("UPDATE notification_renders")]
    assert len(render_updates) == 2


def test_recover_skips_republish_when_row_state_changes_before_spec_json_read(led, monkeypatch):
    _seed_thread(led)
    _dispatch(led, _intent(led))
    render = _latest_render(led)
    render_dir = notify_spool.notify_dirs(notify_spool.data_root(led))["discord_render"]
    missing_path = os.path.join(render_dir, render["delivery_id"] + ".json")
    os.unlink(missing_path)

    real_isfile = os.path.isfile

    def fake_isfile(path):
        if path == missing_path:
            with led.db:
                led.db.execute(
                    "UPDATE notification_renders SET state='cancelled' WHERE delivery_id=?",
                    (render["delivery_id"],))
            return False
        return real_isfile(path)

    monkeypatch.setattr(os.path, "isfile", fake_isfile)
    sqls = []
    led.db.set_trace_callback(sqls.append)
    try:
        fixed = notify_spool.recover(led, CFG, {})
    finally:
        led.db.set_trace_callback(None)

    assert fixed["republished"] == 0
    assert not os.path.exists(missing_path)
    assert not any("BEGIN IMMEDIATE" in s.upper() for s in sqls)

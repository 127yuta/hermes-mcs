"""#942: a twenty-post approved stamp batch survives stop/restart without duplicate sends."""
from __future__ import annotations

import hashlib
import json
import time

import pytest

from mcs_payload import normalize_message
from mcs_requests import apply_command
from notify_testkit import _msg
import stamp_write
from test_stamp_write import (
    _batch_cancel_req, _batch_req, _local_cfg, led, pinned_clock, scene,
)

__all__ = ["led", "pinned_clock", "scene"]
pytestmark = pytest.mark.usefixtures("pinned_clock")


def _bind_posts(scene, mids):
    ledger, _, _, api, _ = scene
    for mid in mids:
        if mid not in (100, 101):
            _msg(ledger, mid, 1, parent=100)
        message = api.message(mid)
        ledger.db.execute("UPDATE messages SET content_hash=? WHERE message_id=?",
                          (hashlib.sha256(message.body_html.encode()).hexdigest(), mid))
        ledger.save_metadata_shadow(message, publish=True)
    ledger.db.commit()


def _controlled_posts(api, monkeypatch, *, corrections=(), failures=(), stop_after=None):
    owns = {}

    def fetch(pid, mid, *, parent_id):
        own = owns.get(mid)
        comment = "synthetic correction" if mid in corrections else f"synthetic post {mid}"
        raw = {"id": mid, "comment": comment, "created_at": "2026-09-24T08:00:00+09:00",
               "user": {"id": 8}, "reactions": ([] if own is None else
                                                [{"type": own, "count": 1, "self_reacted": True}])}
        return normalize_message(raw, pid, parent_id=parent_id)

    def write(mid, reaction_type=None, *, cancel=False):
        api.posts.append((mid, reaction_type, cancel))
        if stop_after is not None and mid == stop_after[0]:
            stop_after[1]()
        if mid in failures:
            raise TimeoutError("synthetic ambiguous response")
        owns[mid] = None if cancel else reaction_type

    monkeypatch.setattr(api, "fetch_message_metadata", fetch)
    monkeypatch.setattr(api, "write_reaction", write)
    return owns


def test_twenty_post_batch_stop_restart_correction_unknown_and_internal_replay(scene, monkeypatch):
    """成功1・訂正1・応答不明1・未送信17で止め、再開しても成功/不明/旧承認を送り直さない。"""
    monkeypatch.setattr(stamp_write, "MIN_WIRE_INTERVAL_S", 0)
    ledger, cfg, root, api, _ = scene
    cfg = _local_cfg(cfg)
    mids = tuple(range(100, 120))
    _bind_posts(scene, mids)
    req = _batch_req(scene, mids=mids)
    assert apply_command(ledger, req, cfg=cfg, data_dir=root)["outcome"] == "applied"
    assert len(req["entries"]) == stamp_write.MAX_BATCH_ENTRIES == 20

    cancel = _batch_cancel_req(req["command_id"])

    def publish_stop():
        import notify_spool
        notify_spool.ensure_dirs(str(root))
        notify_spool.publish_file(str(root / "cmd_int"), cancel["command_id"] + ".json",
                                  json.dumps(cancel, ensure_ascii=False).encode())

    # Order fixes the mixed state: 100 succeeds, 101 is corrected before send,
    # 102 loses the answer after its POST, and the stop is visible before 103.
    owns = _controlled_posts(api, monkeypatch, corrections={101}, failures={102},
                             stop_after=(102, publish_stop))
    counts = stamp_write.drain(ledger, api, cfg, root, time.monotonic() + 60)
    assert (counts["confirmed"], counts["rejected"], counts["unknown"], counts["held"]) == (1, 1, 1, 17)
    assert api.posts == [(100, "accepted", False), (102, "accepted", False)]

    (root / "cmd_int" / (cancel["command_id"] + ".json")).unlink()
    out = apply_command(ledger, cancel, cfg=cfg, data_dir=root)
    assert out["outcome"] == "applied" and out["stopped_entries"] == 17

    # A later worker/runner restart does not treat the stop's release as approval to resend.
    stamp_write.drain(ledger, api, cfg, root, time.monotonic() + 60)
    assert api.posts == [(100, "accepted", False), (102, "accepted", False)]
    states = {}
    for entry in req["entries"]:
        receipt = json.loads(ledger.db.execute(
            "SELECT receipt_json FROM command_receipts WHERE command_id=?",
            (entry["entry_command_id"],)).fetchone()[0])
        states[entry["message_id"]] = (receipt["stamp_state"], receipt.get("stamp_error"))
    assert states[100] == ("confirmed", None)
    assert states[101] == ("rejected", "stamp_target_changed")
    assert states[102] == ("unknown", None)
    for mid in range(103, 120):
        assert states[mid] == ("rejected", "stamp_batch_stopped")

    # The unknown post is reconciled by read-only evidence, never by a second POST.
    owns[102] = "accepted"
    counts = stamp_write.drain(ledger, api, cfg, root, time.monotonic() + 60)
    assert counts["confirmed"] == 1
    assert api.posts == [(100, "accepted", False), (102, "accepted", False)]

    # Internal replay of the same approved batch is receipt replay only: no expansion and no wire write.
    before = ledger.db.execute("SELECT COUNT(*) FROM artifacts WHERE kind=?", (stamp_write.KIND,)).fetchone()[0]
    replay = apply_command(ledger, req, cfg=cfg, data_dir=root)
    assert replay["outcome"] == "applied"
    assert ledger.db.execute("SELECT COUNT(*) FROM artifacts WHERE kind=?", (stamp_write.KIND,)).fetchone()[0] == before
    stamp_write.drain(ledger, api, cfg, root, time.monotonic() + 60)
    assert api.posts == [(100, "accepted", False), (102, "accepted", False)]

"""Lossless whitespace handling and explicit holds for impossible empty posts."""
import json

import pytest

import notify_parts
import notify_part_chunks
from notify_testkit import CFG, _card, _dispatch, _intent, _latest_render, _seed_thread, led

__all__ = ["led"]


def test_superseded_body_parts_follow_planned_post_order_then_receipt_order():
    groups = [("m:10", [10]), ("m:1", [1])]
    lengths = {"m:10": 1, "m:10:header": 0, "m:1": 1, "m:1:header": 1}
    verified = {
        "m:1#3": ("remote-1", "a" * 64),
        "m:10:header#2": ("remote-2", "b" * 64),
        "m:1:header#1": ("remote-3", "c" * 64),
        "m:10#2": ("remote-4", "d" * 64),
        "m:10#3": ("remote-5", notify_parts.text_sha256(notify_parts._THREAD_BODY_COLLECTED)),
        "m:1#２": ("remote-6", "e" * 64),
    }
    assert notify_parts._obsolete_chunks(verified, lengths, groups) == [
        ("m:10:header#2", "remote-2"), ("m:10#2", "remote-4"), ("m:1#3", "remote-1")]


@pytest.mark.parametrize("text", [
    "a" + " " * 10 + "b",
    "a" + "\n" * 30 + "b",
    "a" + "　" * 30,
    " " * 30 + "b",
    " " * 30,
    "ab\n\n\nc",
])
def test_blank_runs_never_discard_source_characters(text):
    chunks = notify_part_chunks.split_body_chunks(text, limit=4)
    assert "".join(chunks) == text
    assert all(0 < len(chunk) <= 4 for chunk in chunks)


def test_impossible_blank_run_requires_hold_and_keeps_original_parts(led):
    _seed_thread(led)
    text = "合成本文" + " " * 6000 + "末尾"
    led.db.execute("UPDATE messages SET body_text=? WHERE message_id=100", (text,))
    led.db.commit()
    _dispatch(led, _intent(led))
    spec = json.loads(_latest_render(led)["spec_json"])
    parts, hold = notify_parts.build_manifest(
        led.db, _card(led), spec, {"shown": [100, 101]}, True, cfg=CFG)
    assert hold == "blank_part_unrepresentable"
    assert text in "".join(parts["thread_body_parts"])
    assert any(not chunk.strip() for chunk in parts["thread_body_parts"])


def test_representable_blank_run_still_avoids_empty_posts():
    text = "ab" + " " * 5 + "cd"
    chunks = notify_part_chunks.split_body_chunks(text, limit=4)
    assert "".join(chunks) == text
    assert all(chunk.strip() for chunk in chunks)


@pytest.mark.parametrize("limit", [2, 4, notify_part_chunks.THREAD_PART_LIMIT])
def test_trailing_spaces_can_require_moving_an_earlier_boundary(limit):
    text = "a" * limit + " b" + " " * (limit - 1)
    chunks = notify_part_chunks.split_body_chunks(text, limit)
    assert "".join(chunks) == text
    assert len(chunks) == 3 and all(chunk.strip() and len(chunk) <= limit for chunk in chunks)


def test_blank_rebalancing_obeys_encoded_size_too():
    text = "aaaa あ   "
    def size(value):
        return len(value.encode("utf-8"))

    chunks = notify_part_chunks.split_body_chunks(text, limit=8, wire_limit=6, wire_size=size)
    assert "".join(chunks) == text
    assert all(chunk.strip() and len(chunk) <= 8 and size(chunk) <= 6 for chunk in chunks)


@pytest.mark.parametrize("limit", [0, -1, True, 1.5])
def test_invalid_character_limit_is_rejected_before_splitting(limit):
    with pytest.raises(ValueError, match="chunk_limit_must_be_positive"):
        notify_part_chunks.split_body_chunks("abc", limit)

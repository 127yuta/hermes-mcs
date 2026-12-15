"""The footer's stamp aggregate gives way to per-post stamp rows by presenter
capability (STAMP_DETAILS), not by transport name (synthetic fixtures only)."""
import pytest

import notify_render
import notify_card_footer
import notify_card_identity
import present_discord
import present_lineworks
import present_slack
from notify_lineworks_testkit import LINEWORKS
from notify_testkit import CFG, _card, _dispatch, _intent, _seed_thread, led, pinned_clock
from slack_testkit import SLACK

__all__ = ["led", "pinned_clock"]
pytestmark = pytest.mark.usefixtures("pinned_clock")
AGGREGATE = "スタンプ 合成集計"


def test_presenter_capabilities():
    assert present_slack.STAMP_DETAILS and present_slack.BODY_ON_FACE
    assert not hasattr(present_slack, "FACE_STAMPS")      # its face posts carry originals
    assert present_discord.STAMP_DETAILS and present_discord.FACE_STAMPS
    assert not present_discord.BODY_ON_FACE              # no folded original on Discord
    assert not getattr(present_lineworks, "STAMP_DETAILS", False)
    assert present_lineworks.QUIET_STAMPS          # layout 7 drops it instead
    assert not hasattr(present_slack, "QUIET_STAMPS") and not hasattr(present_discord, "QUIET_STAMPS")


@pytest.mark.parametrize("cfg, kept, kept_when_off", [
    (SLACK, False, False), (CFG, False, True), (LINEWORKS, True, True),
])
def test_thread_card_footer_drops_the_aggregate_only_with_the_capability(led, monkeypatch, cfg, kept,
                                                                       kept_when_off):
    monkeypatch.setattr(notify_card_footer, "card_reaction_lines", lambda _r: [AGGREGATE])
    _seed_thread(led, mids=(100,))
    _dispatch(led, _intent(led, payload={"message_ids": [100]}), cfg)
    card = _card(led)
    if kept:
        # LINE WORKS before layout 7; layout 7 is test_layout7_lineworks_footer_has_no_stamp_aggregate
        card = dict(card) | {"layout": 3}

    def footer(c, row=card):
        return "\n".join(i["text"] for i in notify_render.card_content(led.db, row, cfg=c)["footer"])

    def thread(on):
        return {**cfg, "notify": {**cfg["notify"], "card_thread": on}}
    assert kept or card["layout"] >= 3   # Slack/Discord: a layout that can drop it
    assert (AGGREGATE in footer(thread(True))) is kept
    # A Slack post still has its full per-post details with the switch off.
    assert (AGGREGATE in footer(thread(False))) is kept_when_off
    for on in (True, False):
        for state in ("failed", "deleted"):
            assert AGGREGATE in footer(thread(on), dict(card) | {"thread_state": state})


def test_layout7_lineworks_footer_has_no_stamp_aggregate(led, monkeypatch):
    monkeypatch.setattr(notify_card_footer, "card_reaction_lines", lambda _r: [AGGREGATE])
    _seed_thread(led, mids=(100,))
    _dispatch(led, _intent(led, payload={"message_ids": [100]}), LINEWORKS)
    card = _card(led)
    assert notify_card_identity.quiet_stamp_layout(card["layout"])
    for on in (True, False):
        cfg = {**LINEWORKS, "notify": {**LINEWORKS["notify"], "card_thread": on}}
        footer = notify_render.card_content(led.db, card, cfg=cfg)["footer"]
        assert AGGREGATE not in "\n".join(i["text"] for i in footer)

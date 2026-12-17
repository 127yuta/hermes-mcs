"""Shared registry: a consumed confirm reads busy until its TTL and a
followup drop names exactly one winner (no double delivery)."""
from adapters.common import registry


def test_consumed_confirm_is_busy_not_gone(tmp_path):
    reg = registry.Registry(str(tmp_path))
    reg.put_confirm("c1", {"origin": {}, "actor": "a", "payload": {}, "token": "t"})
    assert reg.take_confirm("c1", False) == "taken"
    reg.consume_confirm("c1")
    assert reg.take_confirm("c1", False) == "busy"      # a second 確定
    assert reg.take_confirm("c1", True) == "busy"       # a late 取消
    assert reg.confirm("c1")["consumed"] is True
    reg._data["pending_confirms"]["c1"]["expires"] = 0
    assert reg.take_confirm("c1", False) == "gone"      # TTL still bounds it


def test_followup_drop_names_one_winner(tmp_path):
    reg = registry.Registry(str(tmp_path))
    reg.put_followup("cmd", {"kind": "human"})
    assert reg.drop_followup("cmd") is True
    assert reg.drop_followup("cmd") is False


def test_delayed_followup_claim_must_still_match_a_live_click(tmp_path, monkeypatch):
    reg = registry.Registry(str(tmp_path))
    now = 100.0
    monkeypatch.setattr(registry.time, "time", lambda: now)
    reg.put_followup("cmd", {"request_id": "first"}, expires=110)
    first = reg.followups()["cmd"]
    reg.put_followup("cmd", {"request_id": "second"}, expires=112)
    assert not reg.drop_followup("cmd", expected=first)
    second = reg.followup("cmd")
    assert second["request_id"] == "second"
    now = 112.0
    assert not reg.drop_followup("cmd", expected=second)
    assert not reg.followups()

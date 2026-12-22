"""A chat operator who is not a registered developer cannot approve updates, whatever the payload says (#1306)."""
import json

import mcs_requests
import mcs_util
from plugin_testkit import _context
from test_update_ops import _call, _handler

APPLY = {"op": "control", "phase": "preview", "action": "update_apply", "tag": "v1.2.3", "reason": "go"}
USER = "900000000000000001"         # a chat ID in the shape the registration accepts
ASKER = _context(user_id=USER)


def _actor(handler, monkeypatch):
    monkeypatch.setattr(mcs_util, "load_config_marked", lambda *_a: {})
    denied = _call(handler, APPLY, ASKER)
    assert denied["ok"] is False and denied["error"] == "developer_not_registered"
    return denied["actor"]


def test_the_denial_names_the_id_to_register_and_registering_it_opens_the_preview(tmp_path, monkeypatch):
    handler = _handler(tmp_path, USER)
    actor = _actor(handler, monkeypatch)
    monkeypatch.setattr(mcs_util, "load_config_marked", lambda *_a: {"update": {"developers": [{"actor": actor}]}})
    preview = _call(handler, APPLY, ASKER)
    assert preview["ok"] is True and preview["payload"]["actor"] == actor
    # removed between the preview and the confirmation
    monkeypatch.setattr(mcs_util, "load_config_marked", lambda *_a: {})
    denied = _call(handler, {"op": "control", "phase": "confirm", "payload": preview["payload"],
                             "payload_hash": preview["payload_hash"], "origin": preview["origin"]}, ASKER)
    assert denied["error"] == "developer_not_registered" and not list((tmp_path / "cmd").iterdir())


def test_a_handmade_terminal_restore_approval_is_refused(tmp_path, monkeypatch):
    """The confirmation hash is not a secret, so a chat user can compute one for any payload."""
    handler = _handler(tmp_path, USER)
    actor = _actor(handler, monkeypatch)
    payload = {"version": 1, "cmd": "ops.restore_approve", "command_id": "00000000-0000-4000-8000-000000001306",
               "actor": actor, "human_confirmed": True, "project_id": None, "report_id": "a" * 64,
               "backup_sha256": "b" * 64, "backup_schema": 1, "reason": "x", "origin": "terminal"}
    assert mcs_requests.validate(payload) is None
    monkeypatch.setattr(mcs_util, "load_config_marked", lambda *_a: {"update": {"developers": [{"actor": actor}]}})
    origin = _call(handler, APPLY, ASKER)["origin"]
    monkeypatch.setattr(mcs_util, "load_config_marked", lambda *_a: {})
    denied = json.loads(handler(json.dumps({
        "op": "control", "phase": "confirm", "payload": payload, "origin": origin,
        "payload_hash": mcs_requests.payload_hash({"payload": payload, "origin": origin})}),
        command_context=ASKER))
    assert denied["error"] == "developer_not_registered" and not list((tmp_path / "cmd").iterdir())


def test_an_unreadable_registration_is_distinct_from_refusing_an_unknown_actor(tmp_path, monkeypatch):
    handler = _handler(tmp_path, USER)
    actor = _actor(handler, monkeypatch)
    monkeypatch.setattr(mcs_util, "load_config_marked", lambda: {"update": {"developers": [{"actor": actor}]}})
    preview = _call(handler, APPLY, ASKER)

    def unavailable():
        raise mcs_util.ProviderSettingsUnreadable("synthetic")

    for reader in (mcs_util.UnreadableConfig, unavailable):
        monkeypatch.setattr(mcs_util, "load_config_marked", reader)
        assert _call(handler, APPLY, ASKER) == {"ok": False, "error": "developer_unverified"}
        denied = _call(handler, {"op": "control", "phase": "confirm", "payload": preview["payload"],
                                 "payload_hash": preview["payload_hash"], "origin": preview["origin"]}, ASKER)
        assert denied == {"ok": False, "error": "developer_unverified"}
    assert not list((tmp_path / "cmd").iterdir())

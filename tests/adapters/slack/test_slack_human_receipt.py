"""Synthetic: a confirmed human command's receipt survives its card re-render."""

import asyncio
import json
from pathlib import Path

import pytest

from adapters.common import paths
from adapters.common.text import RECEIPT_TEXT
from adapters.slack.actions import STAMP_CHECKING
from slack_actions_testkit import TOKEN, _to_confirm, ack, click, command, fixture, result
from slack_actions_testkit import _no_modal_wait  # noqa: F401  (used via usefixtures)

pytestmark = pytest.mark.usefixtures("_no_modal_wait")


def _flags(dirs, **extra):
    Path(dirs["flags"]).mkdir(exist_ok=True)
    (Path(dirs["flags"]) / "notify.json").write_text(json.dumps(
        {"interactive": True, "transport": "slack", **extra}), encoding="utf-8")


def _receipt(tmp_path, spoil, legacy=False):
    async def scenario():
        actions, app, reg, dirs = fixture(tmp_path, kind="request")
        actions._settings["route_epoch"] = 3
        _flags(dirs, route_epoch=3)
        body, (confirm_action, _) = await _to_confirm(actions, app, dirs, 123)
        await actions._confirm(ack, body, confirm_action)
        human = next(json.loads(p.read_text()) for p in Path(dirs["cmd_int"]).glob("*.json")
                     if json.loads(p.read_text()).get("cmd") == "request.create")
        result(dirs, human["command_id"], outcome="applied")
        if legacy:
            # saved by a worker predating route_epoch/project_id
            for rec in reg._data["followups"].values():
                rec.pop("route_epoch"), rec.pop("project_id")
        else:
            # the runner's card re-render pruned the confirmed button's token
            del reg._data["tokens"][TOKEN]
        spoil(actions, dirs)
        before = len(app.client.messages)
        await actions.sweep_followups()
        await actions.sweep_followups()
        return [m["text"] for m in app.client.messages[before:]], reg.followups()
    return asyncio.run(scenario())


def test_applied_receipt_reaches_user_after_card_token_is_pruned(tmp_path):
    texts, pending = _receipt(tmp_path, lambda *_: None)
    assert texts == ["反映しました。"]
    assert pending == {}


@pytest.mark.parametrize("spoil", [
    lambda actions, _: actions._settings.update(allowed_user_ids={"U_OTHER"}),
    lambda actions, _: actions._settings.update(project_ids=frozenset({999})),
    lambda actions, _: actions._settings.update(route_epoch=4),
    lambda _, dirs: _flags(dirs, route_epoch=4),
    lambda _, dirs: _flags(dirs, route_epoch=3, interactive=False),
    lambda _, dirs: _flags(dirs, route_epoch=3, transport="discord"),
], ids=["user", "project", "epoch", "flag_epoch", "interactive_off", "transport"])
def test_receipt_rechecks_current_authority(tmp_path, spoil):
    texts, pending = _receipt(tmp_path, spoil)
    assert texts == []
    assert pending == {}


def test_legacy_receipt_without_project_id_keeps_token_pin(tmp_path):
    texts, pending = _receipt(tmp_path, lambda *_: None, legacy=True)
    assert texts == ["反映しました。"]
    assert pending == {}


async def _press(actions, dirs):
    body, _ = click()
    await actions._action(ack, body, {"type": "static_select", "action_id": "mcs:stamps-menu",
                                      "selected_option": {"value": TOKEN}})
    return command(dirs)


@pytest.mark.parametrize("kind", ["stamp_press", "request"])
def test_ready_result_cannot_overtake_the_acknowledgement(tmp_path, kind):
    async def scenario():
        actions, app, reg, dirs = fixture(tmp_path, kind=kind)
        actions._settings["route_epoch"] = 3
        _flags(dirs, route_epoch=3)
        if kind == "request":
            body, (confirm_action, _) = await _to_confirm(actions, app, dirs, 123)
        before = len(app.client.messages)
        say = actions._say
        checking = STAMP_CHECKING if kind == "stamp_press" else RECEIPT_TEXT

        async def worker_runs_during_ack(channel, user, text, **kwargs):
            if text == checking:
                (cid, rec), = reg.followups().items()
                if kind == "stamp_press":
                    rid = rec["request_id"]
                    result(dirs, rid, request_id=rid, outcome="applied", stamp_state="confirmed")
                else:
                    result(dirs, cid, outcome="applied")
                await actions.sweep_followups()
            return await say(channel, user, text, **kwargs)

        actions._say = worker_runs_during_ack
        if kind == "stamp_press":
            await _press(actions, dirs)
        else:
            await actions._confirm(ack, body, confirm_action)
        await actions.sweep_followups()
        first, last = [msg["text"] for msg in app.client.messages[before:]]
        assert first == checking and "反映しました" in last
        assert not reg.followups()

    asyncio.run(scenario())


def test_old_result_cannot_consume_a_later_press_of_the_same_button(tmp_path):
    async def scenario():
        actions, app, reg, dirs = fixture(tmp_path, kind="stamp_press")
        first = await _press(actions, dirs)
        rid = first["request_id"]
        result(dirs, rid, request_id=rid, outcome="applied", stamp_state="confirmed")
        offload = actions._offload

        async def press_during_read(fn, *args, **kwargs):
            response = await offload(fn, *args, **kwargs)
            if fn is paths.read_result and args[-1] == rid:
                await _press(actions, dirs)
            return response

        actions._offload = press_during_read
        await actions.sweep_followups()
        second = command(dirs)
        assert first["command_id"] == second["command_id"] and rid != second["request_id"]
        assert reg.followup(second["command_id"])["request_id"] == second["request_id"]
        assert [m["text"] for m in app.client.messages] == [STAMP_CHECKING] * 2
        result(dirs, second["request_id"], request_id=second["request_id"], outcome="applied", stamp_state="unknown")
        await asyncio.gather(actions.sweep_followups(), actions.sweep_followups())
        assert len(app.client.messages) == 3 and "自動では再送しません" in app.client.messages[-1]["text"]
        assert not reg.followups()

    asyncio.run(scenario())


def test_press_without_a_result_subscription_answers_admission_only(tmp_path):
    async def scenario():
        actions, app, reg, dirs = fixture(tmp_path, kind="stamp_press")
        env = await _press(actions, dirs)
        rid = env["request_id"]
        # _await_result removes queued if the runner cannot subscribe this click.
        result(dirs, rid, request_id=rid, action="stamp_press", outcome="applied", stamp_op="add")
        await actions.sweep_followups()
        first, last = [msg["text"] for msg in app.client.messages]
        assert "1時間" in first and "元の投稿" in first
        assert "受け付けました" in last and "反映しました" not in last
        assert not reg.followups()

    asyncio.run(scenario())


@pytest.mark.parametrize("change", ["none", "patient", "epoch", "disabled", "recipient", "wrong_result", "late",
                                     "stamp_target_changed", "source_changed", "stale_source"])
def test_stamp_press_receipt_outlives_token_but_never_authority(tmp_path, monkeypatch, change):
    import time

    async def scenario():
        actions, app, reg, dirs = fixture(tmp_path, kind="stamp_press")
        actions._settings["route_epoch"] = 3
        _flags(dirs, route_epoch=3)
        env = await _press(actions, dirs)
        rid = env["request_id"]
        result(dirs, rid, request_id=rid, outcome="applied", stamp_state="queued")
        await actions.sweep_followups()
        assert len(app.client.messages) == 1 and "確認中" in app.client.messages[0]["text"]
        del reg._data["tokens"][TOKEN]
        if change == "patient":
            actions._settings.update(project_ids={999})
        if change == "epoch":
            actions._settings.update(route_epoch=4)
            _flags(dirs, route_epoch=4)
        if change == "disabled":
            _flags(dirs, interactive=False)
        if change == "recipient":
            read = paths.read_result

            def revoke_during_read(*args):
                response = read(*args)
                actions._settings.update(allowed_user_ids={"U_OTHER"})
                return response

            monkeypatch.setattr(paths, "read_result", revoke_during_read)
        if change == "late":
            monkeypatch.setattr(time, "time", lambda: env["clicked_at"] + 3601)
        obsolete = change in ("stamp_target_changed", "source_changed", "stale_source")
        if obsolete:
            result(dirs, rid, request_id=rid, outcome="applied", stamp_state="rejected",
                   stamp_error=change, project_id=123, detail="never-forward-this")
        else:
            result(dirs, rid, request_id=rid, outcome="applied", stamp_state="confirmed",
                   project_id=999 if change == "wrong_result" else 123)
        await asyncio.gather(actions.sweep_followups(), actions.sweep_followups())
        assert not reg.followups()
        if change == "none":
            assert len(app.client.messages) == 2 and "確認済み" in app.client.messages[1]["text"]
        elif obsolete:
            assert len(app.client.messages) == 2
            answer = app.client.messages[1]["text"]
            assert "最新のカード" in answer and "never-forward-this" not in answer
        else:
            assert len(app.client.messages) == 1

    asyncio.run(scenario())

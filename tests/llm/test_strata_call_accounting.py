"""Synthetic switch checks and physical slot accounting at the POST boundary."""
from contextlib import nullcontext
from unittest.mock import Mock

import llm_slot_schedule as schedule
import llm_switch as switch
import local_llm as llm


def test_strata_post_boundary(tmp_path, monkeypatch):
    monkeypatch.setattr(switch, "ROOT", tmp_path)
    (tmp_path / "profile.json").write_text('{"qwen":"Q","inkling":"I"}')
    active = tmp_path / "active"
    active.write_text("I")
    verify = Mock(side_effect=[switch.Refused("busy"), "other", "I", "I"])
    monkeypatch.setattr(switch, "verified_backend", verify)
    monkeypatch.setattr(llm, "_request_turn", lambda *args: nullcontext(2))
    monkeypatch.setenv(llm.SCHEDULE_ENV, str(tmp_path))
    wait = Mock(return_value=False)
    mark, clear = Mock(), Mock()
    monkeypatch.setattr(llm, "_wait_slot_idle", wait)
    monkeypatch.setattr(schedule, "mark_stuck", mark)
    monkeypatch.setattr(schedule, "clear_stuck", clear)
    ok = (200, {}, b'{"choices":[{"message":{"content":"ok"}}],"usage":{"total_tokens":7}}')
    send = Mock(side_effect=[TimeoutError(), ok, TimeoutError(), ok])

    def call(model, expected=None):
        error = {}
        result = llm.chat("synthetic", endpoint=switch.ENDPOINT, model=model,
                          request_fn=send, error_out=error)
        assert error.get("kind") == expected
        if expected:
            assert result is None
        else:
            assert result["usage"] == {"total_tokens": 7}

    call("I", "busy")
    call("I", "busy")
    send.assert_not_called()
    call("I", "transport")
    call("I")
    assert verify.call_count == 4
    assert send.call_count == 2
    for args, _ in send.call_args_list:
        assert args[1] == "POST" and "id_slot" not in args[2]
    wait.assert_not_called()
    mark.assert_not_called()
    clear.assert_not_called()

    active.unlink()
    call("Q", "transport")
    wait.assert_called_once()
    mark.assert_called_once_with(str(tmp_path), 2)
    call("Q")
    assert send.call_count == 4
    assert send.call_args.args[2]["id_slot"] == 2
    clear.assert_called_once_with(str(tmp_path), 2)

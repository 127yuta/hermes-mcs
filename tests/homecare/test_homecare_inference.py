"""台帳の推論は子の起動とモデルをスタブにし、合成資料だけで試す。"""
from dataclasses import fields, replace
import json
import os
import subprocess
import time
from types import SimpleNamespace

import pytest

import homecare_inference as inference
import homecare_inference_contract as contract
import homecare_inference_worker as worker
import local_llm

CODE = "sample.sort"
TARGET = ("synthetic", "合成")
PURPOSE = contract.Purpose("合成", "sample.enabled", {"part": str}, int, dict, "番号だけ返す",
                           {"type": "object"}, 100, 6000, 1,
                           lambda data, answer: data["part"] if answer == {"index": 1} else None)


def ask(root, data, purpose=PURPOSE):
    return inference.ask(None, SimpleNamespace(inferences={CODE: purpose}), CODE, data, {}, root=root)


@pytest.fixture(autouse=True)
def isolate(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("unexpected worker or transport")
    monkeypatch.setattr(inference, "run_owned", unexpected)
    monkeypatch.setattr(local_llm, "formatted_chat", unexpected)
    monkeypatch.setattr(local_llm, "resolve", lambda cfg: TARGET)
    monkeypatch.setattr(contract, "readiness", lambda *args, **kwargs: "ready")


def test_no_send(tmp_path, monkeypatch):
    for bad in ({"body": "合成"}, {"part": {"name": "合成"}}, {"part": 1}):
        assert ask(tmp_path, bad) == ("invalid", None)
    for text in ("a" * 6001, "合" * 5600):
        assert ask(tmp_path, {"part": text}) == ("too_long", None)
    assert ask(tmp_path, {"part": "合成"}, replace(PURPOSE, max_tokens=1400)) == ("too_long", None)
    for reason in ("off", "no_report", "below_level", "model_changed"):
        monkeypatch.setattr(contract, "readiness", lambda *a, **kw: reason)
        assert ask(tmp_path, {"part": "合成"}) == ("unavailable", None)


def test_private_pipe_and_deadline(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("MCS_LLM_WORK_CLASS", "RT")
    monkeypatch.setenv("MCS_LLM_ADMISSION", "1")
    monkeypatch.setenv("HTTPS_PROXY", "synthetic")
    before = dict(os.environ)
    started = time.monotonic()

    def run(argv, timeout, env, *, input_text, deadline):
        assert "合成" not in str(argv) and "合成" not in str(env)
        assert env["MCS_LLM_WORK_CLASS"] == "BACKLOG"
        assert env["MCS_LLM_SCHEDULE_DIR"] == str(tmp_path.resolve() / "data")
        assert env["MCS_LLM_ADMISSION"] == "1"
        assert set(env) <= {"MCS_ROOT", "HOME", "PATH", "MCS_LLM_WORK_CLASS",
                            "MCS_LLM_ADMISSION", "MCS_LLM_RESERVE_REALTIME", "MCS_LLM_SCHEDULE_DIR"}
        request = json.loads(input_text)
        assert request["data"] == {"part": "合成抜粋"}
        assert "合成全文" not in input_text
        assert 20 < request["remaining"] <= 180
        assert started + 50 < deadline <= time.monotonic() + 210
        return subprocess.CompletedProcess(argv, 0, '{"state":"answered","answer":{"index":1}}', "")

    monkeypatch.setattr(inference, "run_owned", run)
    row = dict(part="合成抜粋", body="合成全文", name="合成 花子", phone="合成", address="合成町")
    assert ask(tmp_path, row) == ("done", "合成抜粋")
    assert dict(os.environ) == before
    assert not list(tmp_path.iterdir())
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("output,expected", [
    ('{"state":"answered","answer":{"index":2}}', "invalid"), ("bad", "invalid"),
    ('{"state":"合成"}', "invalid"), ('{"state":"busy"}', "busy"), (None, "timeout"),
])
def test_worker_failure(tmp_path, monkeypatch, output, expected):
    def run(*args, **kwargs):
        if output is None:
            raise subprocess.TimeoutExpired([], 210)
        return subprocess.CompletedProcess([], 0, output, "")
    monkeypatch.setattr(inference, "run_owned", run)
    assert ask(tmp_path, {"part": "合成"}) == (expected, None)


@pytest.mark.parametrize("outcome,response,state", [
    ("answered", {"text": '{"index":1}'}, "answered"), ("answered", {"text": "[]"}, "invalid"),
    ("answered", {"text": '{"x":1,"x":2}'}, "invalid"), ("unreachable", None, "unavailable"),
    ("busy", None, "busy"), ("admission", {"admission": "slot_busy"}, "busy"),
    ("admission", {"admission": "closed"}, "unavailable"), ("length_stop", {}, "invalid"),
])
def test_single_send(monkeypatch, outcome, response, state):
    calls = []
    def send(prompt, **kwargs):
        calls.append(prompt)
        assert json.loads(prompt) == {"part": "合成"}
        assert kwargs["client_route"] == "mcs.homecare" and kwargs["fmt"] == "schema"
        assert kwargs["system"] == PURPOSE.system
        assert kwargs["before_retry"]() is not None
        assert kwargs["turn_min_s"] == local_llm.wire_floor(PURPOSE.system + prompt, PURPOSE.max_tokens)
        assert kwargs["deadline"] - time.monotonic() <= kwargs["turn_min_s"] + 20
        return SimpleNamespace(outcome=outcome, response=response)
    monkeypatch.setattr(local_llm, "formatted_chat", send)
    data = {"part": "合成", "phone": "合成"}
    assert worker._invoke(CODE, PURPOSE, data, TARGET, time.monotonic()) == {"state": "busy"}
    assert worker._invoke(CODE, PURPOSE, data, TARGET, time.monotonic() + 180)["state"] == state
    assert len(calls) == 1


def test_worker_rechecks_before_sending(tmp_path, monkeypatch):
    import homecare_catalog
    from mcs_util import payload_hash

    monkeypatch.setenv("MCS_ROOT", str(tmp_path))
    monkeypatch.setenv("MCS_LLM_WORK_CLASS", "BACKLOG")
    monkeypatch.setenv("MCS_LLM_RESERVE_REALTIME", "1")
    monkeypatch.setenv("MCS_LLM_SCHEDULE_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(worker, "load_config_checked", lambda **kw: {})
    monkeypatch.setattr(homecare_catalog, "configured", lambda cfg: ())
    registry = SimpleNamespace(inferences={CODE: PURPOSE})
    monkeypatch.setattr(homecare_catalog, "registry", lambda names: registry)
    monkeypatch.setattr(worker.homecare_store, "connect_readonly", lambda path: SimpleNamespace(close=lambda: None))
    request = dict(code=CODE, data={"part": "合成"}, remaining=180,
                   contract=PURPOSE.digest(), target=payload_hash(TARGET))
    for key in ("target", "contract"):
        assert worker._run({**request, key: payload_hash("別")}) == {"state": "unavailable"}
    monkeypatch.setattr(worker, "_invoke", lambda *a: {"state": "answered"})
    assert worker._run(request) == {"state": "answered"}
    monkeypatch.setattr(contract, "readiness", lambda *a, **kw: "off")
    assert worker._run(request) == {"state": "unavailable"}


def test_nonzero_child(tmp_path, monkeypatch):
    monkeypatch.setattr(inference, "run_owned", lambda *a, **kw: subprocess.CompletedProcess([], 1, "", ""))
    assert ask(tmp_path, {"part": "合成"}) == ("unavailable", None)


def test_split_bounds_before_dispatch_and_one_deadline(tmp_path, monkeypatch):
    def batch(parts, check=lambda *args: True):
        purpose = replace(PURPOSE, split=lambda data: parts, merge=list, max_chars=100)
        return inference.ask(None, SimpleNamespace(inferences={CODE: purpose}), CODE, {"part": "合成"}, {},
                             root=tmp_path, checkpoint=check)

    row = {"part": "合成"}
    assert batch([row] * (inference.MAX_PARTS + 1)) == ("too_long", None)
    assert batch([row, {"part": "あ" * 100}]) == ("too_long", None)
    assert batch([row, {"part": 1}]) == ("invalid", None)
    assert batch([]) == ("invalid", None)
    clock = [0]
    monkeypatch.setattr(inference, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    def checkpoint(done, total):
        if done == 1:
            clock[0] = contract.LIMIT
        return True

    calls = []
    def run(*args, **kwargs):
        calls.append(1)
        return SimpleNamespace(returncode=0, stdout='{"state":"answered","answer":{"index":1}}')

    monkeypatch.setattr(inference, "run_owned", run)
    assert batch([row, row], checkpoint) == ("timeout", None)
    assert calls == [1]


class LongRun(contract.Purpose):
    long_run = True
    part_failed = staticmethod(lambda data, state: f"欠け {data['part']} {state}")


class Cache(dict):
    put = dict.__setitem__


def ask_parts(root, monkeypatch, names, outcomes, *, kind=LongRun, cache=None, checkpoint=lambda *args: True):
    """names を1件ずつの分割にして依頼し、(結果, ワーカーへ渡した分割) を返す。outcomes に無い分割は成功する。"""
    base = replace(PURPOSE, split=lambda data: [{"part": name} for name in names], merge=list)
    purpose = kind(**{field.name: getattr(base, field.name) for field in fields(base)})
    asked = []

    def run(*args, input_text, **kwargs):
        name = json.loads(input_text)["data"]["part"]
        asked.append(name)
        state = outcomes.get(name)
        return SimpleNamespace(returncode=0, stdout=json.dumps({"state": state} if state else {
            "state": "answered", "answer": {"index": 1}}))

    monkeypatch.setattr(inference, "run_owned", run)
    return inference.ask(None, SimpleNamespace(inferences={CODE: purpose}), CODE, {"part": "合成"}, {}, root=root,
                         checkpoint=checkpoint, cache=cache), asked


def test_long_run_keeps_a_failed_part_as_a_gap_and_asks_only_for_it_next_time(tmp_path, monkeypatch):
    cache = Cache()
    assert ask_parts(tmp_path, monkeypatch, "甲乙丙", {"乙": "busy"}, cache=cache) == (
        ("done", ["甲", "欠け 乙 busy", "丙"]), ["甲", "乙", "丙"])
    assert sorted(cache.values()) == ["丙", "甲"] and {len(key) for key in cache} == {64}
    assert ask_parts(tmp_path, monkeypatch, "甲乙丙", {}, cache=cache) == (("done", ["甲", "乙", "丙"]), ["乙"])
    # 別の模型の結果は使い回さない。
    monkeypatch.setattr(local_llm, "resolve", lambda cfg: ("synthetic", "別の合成"))
    assert ask_parts(tmp_path, monkeypatch, "甲乙丙", {}, cache=cache)[1] == ["甲", "乙", "丙"]


def test_long_run_stops_after_three_failures_in_a_row(tmp_path, monkeypatch):
    cache = Cache()
    assert ask_parts(tmp_path, monkeypatch, "甲乙丙丁戊", dict.fromkeys("乙丙丁", "timeout"), cache=cache) == (
        ("timeout", None), ["甲", "乙", "丙", "丁"])
    assert list(cache.values()) == ["甲"]  # 打ち切っても、できた分割は次の依頼に残る。
    result, asked = ask_parts(tmp_path, monkeypatch, "甲乙丙丁戊", dict.fromkeys("甲乙丁戊", "busy"))
    assert result == ("done", ["欠け 甲 busy", "欠け 乙 busy", "丙", "欠け 丁 busy", "欠け 戊 busy"])
    assert asked == list("甲乙丙丁戊")


def test_long_run_reports_the_last_state_when_every_part_failed(tmp_path, monkeypatch):
    assert ask_parts(tmp_path, monkeypatch, "甲乙", {"甲": "invalid", "乙": "busy"}) == (("busy", None), ["甲", "乙"])


def test_long_run_stops_when_the_request_became_stale(tmp_path, monkeypatch):
    assert ask_parts(tmp_path, monkeypatch, "甲乙", {}, checkpoint=lambda done, total: done < 1) == (
        ("stale", None), ["甲"])
    assert ask_parts(tmp_path, monkeypatch, "甲乙", {}, checkpoint=lambda done, total: done < total) == (
        ("stale", None), ["甲", "乙"])


def test_a_split_purpose_without_long_run_fails_as_a_whole(tmp_path, monkeypatch):
    assert ask_parts(tmp_path, monkeypatch, "甲乙丙", {"乙": "busy"}, kind=contract.Purpose) == (
        ("busy", None), ["甲", "乙"])


@pytest.mark.parametrize("kind,expected", [(LongRun, (("done", ["甲", "乙"]), ["甲", "乙"])),
                                           (contract.Purpose, (("timeout", None), ["甲"]))])
def test_only_a_long_run_gets_a_window_per_part(tmp_path, monkeypatch, kind, expected):
    clock = [0]
    monkeypatch.setattr(inference, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    def checkpoint(done, total):
        clock[0] = done * contract.LIMIT
        return True

    assert ask_parts(tmp_path, monkeypatch, "甲乙", {}, kind=kind, checkpoint=checkpoint) == expected

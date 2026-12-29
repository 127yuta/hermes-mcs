"""合成台帳と遅延実行のスタブで依頼の分離と上限を確かめる。"""
import json
from types import SimpleNamespace

import pytest

import homecare_api as api
import homecare_inference_runs as runs
import homecare_links
import homecare_suggestions as suggestions
import homecare_testkit as kit
from homecare_modules import Registry


@pytest.fixture
def world(tmp_path, monkeypatch):
    path = tmp_path / "data/homecare.db"
    db = kit.connect(path)
    actor = kit.first_staff(db)["staff_id"]
    other = kit.staff(db, actor)["staff_id"]
    pid = kit.patient(db, actor)["patient_id"]
    homecare_links.link(db, pid, 11, actor=actor)
    registry = Registry(kit.REGISTRY.modules[1:])
    versions = [1]
    registry.inferences["sample.sort"] = runs.contract.Purpose(
        "合成", "sample.enabled", {"part": str}, lambda db, ids: pid if ids["id"] < 10 else None,
        lambda db, ids: ({"part": "合成抜粋", "phone": "合成電話"}, versions),
        "合成", {"type": "object"}, 20, 100, 1, dict)
    queue = []
    def thread(*, target, args, daemon):
        return SimpleNamespace(start=lambda: queue.append(lambda: target(*args)))
    monkeypatch.setattr(runs, "threading", SimpleNamespace(Thread=thread, Lock=runs.threading.Lock,
                                                          Timer=runs.threading.Timer))
    monkeypatch.setattr(runs, "load_config_checked", lambda **kw: {})
    monkeypatch.setattr(runs.contract, "readiness", lambda *a, **kw: "ready")
    monkeypatch.setattr(runs.local_llm, "resolve", lambda cfg: ("", "合成"))
    def ask(db, registry, code, data, cfg, **kw):
        assert data == {"part": "合成抜粋"} and not db.in_transaction
        return "done", "合成結果"
    actual_ask = runs.inference.ask
    monkeypatch.setattr(runs.inference, "ask", ask)
    manager = runs.Runs(path, registry, root=tmp_path)
    shared = dict(registry=registry, inference_runs=manager, allowed={11})

    def post(target=1, **extra):
        return api.write(db, "inference.start", dict(actor=actor, patient=pid, purpose="sample.sort",
                                                     id=target, **extra), **shared)

    def read(token, who=actor):
        return api.read(db, "inference-run", dict(actor=str(who), patient=str(pid), run=token), **shared)

    yield SimpleNamespace(**locals())
    manager.close()
    db.close()


def test_owner_stale_and_audit(world):
    w = world
    first = w.post()
    token = first["run"]
    assert w.post() == first and first["state"] == "running" and len(w.queue) == 1
    assert w.read(token, w.other) == w.read("unknown") == {"state": "gone"}
    w.queue.pop()()
    assert w.read(token)["value"] == "合成結果"
    rows = [row[0] for row in w.db.execute("SELECT after_json FROM audit_events WHERE kind LIKE 'inference.%' "
                                          "ORDER BY event_id")]
    assert len(rows) == 2 and "合成" not in str(rows)
    assert json.loads(rows[0])["fields"] == ["part"]
    assert json.loads(rows[1])["request"] == first["request"]
    w.versions[0] += 1
    assert w.read(token)["state"] == "stale" and "value" not in w.read(token)
    w.manager.jobs[token].expires = 1e-10
    assert w.read(token) == {"state": "gone"}


@pytest.mark.parametrize("change,expected", [("cancel", "gone"), ("during_read", "gone"),
                                              ("revision", "stale"), ("none", "done")])
def test_single_rechecks_before_worker_launch(world, monkeypatch, change, expected):
    from dataclasses import replace
    w = world
    monkeypatch.setattr(runs.inference, "ask", w.actual_ask)
    calls = []

    def run(*args, **kwargs):
        calls.append(True)
        return SimpleNamespace(returncode=0, stdout='{"state":"answered","answer":{"ok":true}}')

    def cancel():
        api.write(w.db, "inference.cancel", dict(patient=w.pid, actor=w.actor, run=token), **w.shared)

    monkeypatch.setattr(runs.inference, "run_owned", run)
    purpose = w.registry.inferences["sample.sort"]

    def collect(db, ids):
        if change == "during_read" and db is not w.db:
            cancel()
        return purpose.collect(db, ids)

    w.registry.inferences["sample.sort"] = replace(purpose, collect=collect, accept=lambda data, answer: answer)
    token = w.post()["run"]
    if change == "cancel":
        cancel()
    if change == "revision":
        w.versions[0] += 1
    w.queue.pop()()
    result = w.read(token)
    assert result["state"] == expected and "total" not in result
    assert len(calls) == int(change == "none")
    audit = w.db.execute("SELECT after_json FROM audit_events WHERE kind='inference.result'").fetchall()
    assert [json.loads(row[0])["state"] for row in audit] == ["cancelled" if expected == "gone" else expected]


@pytest.mark.parametrize("change,state", [("cancel", "gone"), ("revision", "stale"),
                                          ("ok", "done"), ("exit_error", "unavailable")])
def test_single_serializes_launch_but_not_wait(world, monkeypatch, change, state):
    from contextlib import contextmanager
    from dataclasses import replace
    import owned_process

    w = world
    monkeypatch.setattr(runs.inference, "ask", w.actual_ask)
    purpose = w.registry.inferences["sample.sort"]
    events = []
    connections = []

    def collect(db, ids):
        connections.append(db)
        return purpose.collect(db, ids)

    @contextmanager
    def fds():
        # After the preliminary check, immediately before entering the launch guard.
        if change == "cancel":
            api.write(w.db, "inference.cancel", dict(patient=w.pid, actor=w.actor, run=token), **w.shared)
        elif change == "revision":
            w.versions[0] += 1
        yield {}
        if change == "exit_error":
            raise OSError("synthetic")

    def record(action):
        events.append((action, w.manager.lock.locked(), connections[-1].in_transaction))

    def communicate(**kwargs):
        record("communicate")
        return '{"state":"answered","answer":{"ok":true}}', ""

    def launch(*args, **kwargs):
        record("spawn")
        return SimpleNamespace(communicate=communicate, returncode=0)

    w.registry.inferences["sample.sort"] = replace(purpose, collect=collect, accept=lambda data, answer: answer)
    token = w.post()["run"]
    with monkeypatch.context() as stub:
        stub.setattr(owned_process, "_inherited_fds", fds)
        stub.setattr(owned_process.subprocess, "Popen", launch)
        stub.setattr(owned_process, "_wait_retired", lambda *args, **kwargs: None)
        stub.setattr(owned_process, "stop_owned", lambda child: record("stop"))
        w.queue.pop()()
    assert w.read(token)["state"] == state
    if change in ("cancel", "revision"):
        assert events == []
    else:
        assert events == [("spawn", True, True), ("stop" if change == "exit_error" else "communicate", False, False)]


@pytest.mark.parametrize("cancel", [True, False])
def test_writer_contention_yields_to_cancellation_before_spawn(world, monkeypatch, cancel):
    from dataclasses import replace
    import owned_process

    w = world
    monkeypatch.setattr(runs.inference, "ask", w.actual_ask)
    purpose = w.registry.inferences["sample.sort"]
    w.registry.inferences["sample.sort"] = replace(purpose, accept=lambda data, answer: answer)
    token = w.post()["run"]
    steps = []

    def yield_to_cancel(delay):
        steps.append(("retry", w.manager.lock.locked()))
        w.db.execute("ROLLBACK")
        if cancel and not w.manager.lock.locked():
            api.write(w.db, "inference.cancel", dict(patient=w.pid, actor=w.actor, run=token), **w.shared)

    def launch(*args, **kwargs):
        steps.append(("start", w.manager.lock.locked()))
        return SimpleNamespace(returncode=0, communicate=lambda **kw: ('{"state":"answered","answer":{}}', ""))

    w.db.execute("BEGIN IMMEDIATE")
    try:
        with monkeypatch.context() as stub:
            stub.setattr(runs, "time", SimpleNamespace(monotonic=runs.time.monotonic, sleep=yield_to_cancel))
            stub.setattr(owned_process.subprocess, "Popen", launch)
            w.queue.pop()()
    finally:
        if w.db.in_transaction:
            w.db.execute("ROLLBACK")
    assert steps == ([("retry", False)] if cancel else [("retry", False), ("start", True)])
    assert w.read(token)["state"] == ("gone" if cancel else "done")


def test_cancel_keeps_capacity_and_daily_count(world, monkeypatch):
    w = world
    with pytest.raises(ValueError, match="project_not_allowed"):
        w.post(10)
    token = w.post()["run"]
    api.write(w.db, "inference.cancel", dict(patient=w.pid, actor=w.actor, run=token), **w.shared)
    assert w.read(token) == {"state": "gone"}
    assert w.post(2)["state"] == "running" and w.post(3)["state"] == "busy"
    w.queue.pop(0)()
    assert w.read(token) == {"state": "gone"}
    monkeypatch.setattr(runs, "DAILY", 2)
    assert w.post(3)["state"] == "daily_limit"
    w.manager.close()
    w.queue.pop()()
    assert not w.manager.jobs and w.post()["state"] == "unavailable"


@pytest.mark.parametrize("change,expected", [("none", "done"), ("revision", "stale"),
                                              ("refused", "stale"), ("invalid", "invalid"), ("cancel", "gone")])
def test_parts_share_one_request_and_never_publish_partial_results(world, monkeypatch, change, expected):
    from dataclasses import replace
    w = world
    monkeypatch.setattr(runs.inference, "ask", w.actual_ask)
    purpose = w.registry.inferences["sample.sort"]
    revoked = False
    calls = []
    merged = []

    def collect(db, ids):
        if revoked:
            raise ValueError("not_found")
        return purpose.collect(db, ids)

    def merge(values):
        merged.append(values)
        return "".join(values)

    w.registry.inferences["sample.sort"] = replace(
        purpose, collect=collect, split=lambda row: [{"part": x} for x in "甲乙丙"],
        accept=lambda data, answer: data["part"] if answer.get("ok") else None, merge=merge)

    def run(*args, input_text, **kwargs):
        nonlocal revoked
        status = w.read(token)
        assert status["completed"] == len(calls) and status["total"] == 3
        assert "value" not in status and "合成" not in str(status)
        calls.append(json.loads(input_text)["data"]["part"])
        if len(calls) == 2:
            if change == "revision":
                w.versions[0] += 1
            if change == "refused":
                revoked = True
            if change == "cancel":
                api.write(w.db, "inference.cancel", dict(patient=w.pid, actor=w.actor, run=token), **w.shared)
        ok = len(calls) != 2 or change != "invalid"
        return SimpleNamespace(returncode=0, stdout=json.dumps({"state": "answered", "answer": {"ok": ok}}))

    monkeypatch.setattr(runs.inference, "run_owned", run)
    token = w.post()["run"]
    w.queue.pop()()
    result = w.read(token)
    assert result["state"] == expected
    if expected == "done":
        assert result["value"] == "甲乙丙" and result["completed"] == result["total"] == 3
        assert merged == [["甲", "乙", "丙"]]
    else:
        assert calls == ["甲", "乙"] and not merged and "value" not in result
    events = w.db.execute("SELECT after_json FROM audit_events WHERE kind LIKE 'inference.%'").fetchall()
    assert len(events) == 2 and all("甲" not in row[0] for row in events)


def test_decisions_are_counts_for_an_unrestricted_admin_only(world):
    w = world
    with runs.store.transaction(w.db):
        runs.store.audit(w.db, w.actor, "visit_record.create", 1, None, {
            "inference_decisions": {"sample.sort": {"request": 1, "fields": {
                "a": "edited", "b": "edited", "c": "accepted", "d": "rejected"}}}})

    def details(actor, allowed):
        result = api.read(w.db, "inference-purposes", dict(details="1", actor=str(actor)),
                          registry=w.registry, inference_runs=w.manager, allowed=allowed)
        return next(p for p in result["purposes"] if p["code"] == "sample.sort")

    assert details(w.actor, None)["decisions"] == {"accepted": 1, "edited": 2, "rejected": 1}
    assert "decisions" not in details(w.other, None)
    assert "decisions" not in details(w.actor, {11})


@pytest.mark.parametrize("registered", (True, False))
def test_suggestion_counts_have_no_staff_or_patient_and_need_an_unrestricted_admin(world, registered):
    w = world
    if not registered:
        w.registry.inferences.clear()
    decisions = [(w.actor, "adopted", ""), (w.other, "adopted", ""), (w.actor, "rejected", "incorrect"),
                 (w.other, "rejected", "incorrect"), (w.other, "rejected", "duplicate"), (None, None, None)]
    with runs.store.transaction(w.db):
        for number, (who, status, reason) in enumerate(decisions):
            row = suggestions.propose_tx(w.db, "sample.visit", w.pid, {"op": "合成本文"}, {}, f"synthetic-{number}",
                                         actor=w.actor)["record"]
            if status:
                suggestions.decide_tx(w.db, row["suggestion_id"], status, expected_version=1, actor=who,
                                      reason=reason, note="合成メモ")

        for number, name in enumerate(("合成患者名", "別の合成患者名")):
            suggestions.propose_tx(w.db, name, w.pid, {"op": "合成本文"}, {}, f"synthetic-manual-{number}",
                                   mechanism=suggestions.MANUAL, actor=w.actor)

    def read(actor, allowed=None, details="1", signed_in=None):
        return api.read(w.db, "inference-purposes", dict(details=details, actor=str(actor)), registry=w.registry,
                        inference_runs=w.manager, allowed=allowed,
                        actor_context={"staff_id": signed_in} if signed_in else None)

    # Exact equality: a breakdown by staff or patient, or any text of a candidate, would be an extra key.
    assert read(w.actor)["suggestions"] == {"sample.visit": {
        "pending": 1, "adopted": 2, "rejected": 3, "reasons": {"incorrect": 2, "duplicate": 1}},
        "manual": {"pending": 2}}
    for refused in (read(w.other), read(w.actor, allowed={11}), read(w.actor, details="0"),
                    read(w.actor, signed_in=w.other)):
        assert "suggestions" not in refused


def test_conversation_requires_the_signed_in_owner_for_start_and_result(world):
    import pharmacy_conversation as conversation

    w = world
    body = dict(actor=w.actor, patient=w.pid, purpose=conversation.CODE, id=1)
    with pytest.raises(ValueError, match="auth_required"):
        api.write(w.db, "inference.start", body, **w.shared)

    token = "synthetic"
    w.manager.jobs[token] = runs.Run(w.actor, w.pid, conversation.CODE, 1, "revision", 1, 1)
    params = dict(actor=str(w.actor), patient=str(w.pid), run=token)
    with pytest.raises(ValueError, match="auth_required"):
        w.read(token)
    with pytest.raises(ValueError, match="actor_required"):
        api.read(w.db, "inference-run", params, actor_context={"auth_method": "session", "staff_id": w.other},
                 **w.shared)
    session = {"auth_method": "session", "staff_id": w.actor}
    assert api.read(w.db, "inference-run", params, actor_context=session, **w.shared)["state"] == "running"
    w.manager.jobs[token].state = "done"
    w.manager.jobs[token].value = "合成の要約"
    with pytest.raises(ValueError, match="auth_required"):
        w.read(token)


def test_start_maps_cloud_read_value_error_to_unavailable_and_keeps_conflict(world, monkeypatch):
    from dataclasses import replace
    w = world
    cfg = {"cloud_llm": {"mode": "on", "project_ids": [12], "routes": ["homecare"]}}
    monkeypatch.setattr(runs, "load_config_checked", lambda **kw: cfg)
    monkeypatch.setattr(runs.contract, "uses_cloud", lambda *a, **kw: True)
    monkeypatch.setattr(runs.contract, "resolve", lambda *a, **kw: ("cloud", {"model": "合成"}))
    w.registry.inferences["sample.sort"] = replace(
        w.registry.inferences["sample.sort"], cloud_read=lambda *a: (_ for _ in ()).throw(ValueError("invalid_fields")))
    with monkeypatch.context() as blocked:
        blocked.setitem(w.registry.inferences, "sample.sort", replace(
            w.registry.inferences["sample.sort"], cloud_read=lambda *a: pytest.fail("対象外の部屋")))
        assert w.post() == {"state": "unavailable"} and not w.queue
    cfg["cloud_llm"]["project_ids"] = [11]
    assert w.post() == {"state": "unavailable"} and not w.queue
    assert w.db.execute("SELECT count(*) FROM audit_events WHERE kind='inference.request'").fetchone()[0] == 0
    w.registry.inferences["sample.sort"] = replace(
        w.registry.inferences["sample.sort"],
        cloud_read=lambda *a: (_ for _ in ()).throw(runs.store.Conflict("not_confirmed")))
    with pytest.raises(runs.store.Conflict, match="not_confirmed"):
        w.post()

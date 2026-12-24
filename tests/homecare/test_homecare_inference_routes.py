"""合成台帳と遅延実行のスタブで依頼の分離と上限を確かめる。"""
import json
from types import SimpleNamespace

import pytest

import homecare_api as api
import homecare_inference_runs as runs
import homecare_links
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

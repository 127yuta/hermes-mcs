"""聞き取りの索引は合成の原文を参照するだけ。端末・実際の推論器・外部接続を使わない。"""
from contextlib import closing
import json
import sqlite3
import time
from types import SimpleNamespace
import uuid

import pytest

import homecare_api as api
import homecare_inference_bench as bench
import homecare_inference_runs as runs
import homecare_memos as memos
import homecare_settings
import homecare_store as store
import homecare_testkit as kit
import pharmacy_hearing_night as night
import pharmacy_hearing_organize as organize
import pharmacy_hearings as hearings
import pharmacy_reuse
import pharmacy_records_reports as reports
from pharmacy_hearing_organize import CODE, PURPOSE

DAY = "2026-12-01"
FIRST = "朝食を自宅でとる。"
SECOND = "電話はしない。"


def test_headings_require_their_own_anchor_and_an_approved_local_purpose():
    purpose, cases, _, _ = bench.load(CODE)
    assert purpose == PURPOSE and purpose.cloud_read is None
    assert purpose.caller_blocker(None, {}) == "bad_request"
    for row in cases:
        assert organize.accept(row["material"], row["expect"]) == row["expect"]
    for answer in ({"indices": [True]}, {"indices": [1, 1]}, {"indices": [3]}, {"indices": ["1"]},
                   {"indices": [1], "body": "問題なし"}, {}, None):
        assert organize.accept({"quote": FIRST}, answer) is None


@pytest.fixture
def scene(tmp_path, monkeypatch):
    db = kit.connect(store.default_path(tmp_path))
    actor, patient = kit.staff_and_patient(db)
    session = {"staff_id": actor, "auth_method": "session", "resident": True}
    state = {"ready": True, "model": "合成"}
    calls = []

    def book(person, text):
        visit = kit.visits.create(db, kit.REGISTRY, {"patient_id": person, "staff_id": actor,
            "kind": "pharmacy.home_visit", "visit_date": DAY}, actor=actor)["visit_id"]
        memos.add(db, visit, text, actor=actor)
        return visit

    visit = book(patient, FIRST + SECOND)

    def authorise(value=True, version=0):
        with store.transaction(db):
            homecare_settings.update_tx(db, kit.REGISTRY, actor, [
                {"key": PURPOSE.setting, "value": value, "expected_version": version}],
                reason="合成確認", admin=True, resident=True)

    def save(start=0, end=len(FIRST), *, person=patient, owner=visit, **fields):
        response = api.read(db, "pharmacy/hearings", {"patient": person, "visit": owner, "sources": "1"},
                            registry=kit.REGISTRY, allowed=None, actor_context=session)
        src = next(s for s in response["sources"] if s["source_kind"] == "memo")
        selection = {**{k: src[k] for k in hearings.ORIGIN}, "start": start, "end": end, "speaker": "patient",
                     "subject": "patient", "kind": "statement", "certainty": "direct", "observed_on": DAY,
                     "purposes": ["organize"], **fields}
        result = api.write(db, "pharmacy/hearing.save", {
            "patient": person, "visit": owner, "actor": actor, "expected_visit_version": response["visit"]["version"],
            "facts": [selection]}, registry=kit.REGISTRY, allowed=None, actor_context=session)
        return result["record"]["fact_ids"][0]

    def read(*, who=session, allowed=None, **params):
        return api.read(db, "pharmacy/hearing-organization", {
            "patient": patient, "visit": visit, "version": 1, **params}, registry=kit.REGISTRY,
            actor_context=who, allowed=allowed)

    def prepare(budget=470):
        runs.prepare_background_inferences({}, tmp_path, time.monotonic() + budget)

    def ready(db, registry, code, cfg, **kwargs):
        return "ready" if code == CODE and state["ready"] and organize.enabled(db, registry) else "off"

    def answer(db, registry, code, data, cfg, **options):
        assert code == CODE and not db.in_transaction and data.keys() == {"quote"}
        with options["spawn_guard"](time.monotonic() + 10):
            assert db.in_transaction
        calls.append(data["quote"])
        if change := state.get("during"):
            change()
        if "failure" in state:
            return state["failure"], None
        return "done", {"indices": state.get("indices", list(organize.keywords(data["quote"])))}

    monkeypatch.setattr(night.contract, "readiness", ready)
    monkeypatch.setattr(night.contract, "resolve", lambda *a: ("local", state["model"]))
    monkeypatch.setattr(night, "load_config_checked", lambda **kw: {})
    monkeypatch.setattr(organize, "load_config_checked", lambda **kw: {})
    monkeypatch.setattr(night.inference, "ask", answer)
    try:
        yield SimpleNamespace(**locals())
    finally:
        db.close()


def test_ten_deliveries_one_change_and_no_work_for_another_patient(scene):
    w = scene
    other = kit.patient(w.db, w.actor)["patient_id"]
    other_visit = w.book(other, "玄関で準備。")
    w.save(0, 6, person=other, owner=other_visit)
    first = w.save()
    w.save(len(FIRST), len(FIRST + SECOND))
    w.authorise()
    w.prepare(1)
    assert not w.calls and w.read()["state"] == "pending"
    for _ in range(10):
        w.prepare()
        assert w.read()["state"] == "available"
    assert sorted(w.calls) == sorted([FIRST, SECOND, "玄関で準備。"])
    fresh = w.save(speaker="family", certainty="reported", supersedes=first, expected_version=1, reason="合成訂正")
    partial = w.read()
    assert partial["state"] == "partial" and len(partial["items"]) == 1
    assert first not in {r["fact_id"] for r in partial["matches"]}
    w.prepare()
    assert w.calls[3:] == [FIRST]
    assert fresh in {row["fact_id"] for row in w.read()["items"]}
    assert not any(FIRST in str(tuple(r)) for r in w.db.execute("SELECT * FROM pharmacy_hearing_indexes"))
    audits = [r[0] for r in w.db.execute("SELECT after_json FROM audit_events WHERE system_code=?", (CODE,))]
    assert len(audits) == 8 and all(FIRST not in row for row in audits)


def _manual_record(w, key, decision):
    args = dict(patient=w.patient, visit=w.visit, id=key)
    current = api.read(w.db, "pharmacy/hearing-reuse", args, registry=kit.REGISTRY, actor_context=w.session)
    target = next(item for item in current["targets"] if item["purpose"] == "record" and item["field"] == "consultation")
    body = dict(args, actor=w.actor, expected_visit_version=current["visit"]["version"],
                expected_version=current["version"], operation_id=uuid.uuid4().hex, start=0, end=len(FIRST),
                target=target["token"], decision=decision, addition="")
    receipt = api.write(w.db, "pharmacy/hearing-reuse.save", body, registry=kit.REGISTRY, actor_context=w.session, allowed=None)
    assert api.write(w.db, "pharmacy/hearing-reuse.save", body, registry=kit.REGISTRY, actor_context=w.session,
                     allowed=None) == receipt
    assert pharmacy_reuse.decisions(w.db, w.patient, [key])[key] == [(body["operation_id"], decision)]


@pytest.mark.parametrize("state", ["disabled", "pending", "partial", "empty", "available"])
def test_the_same_manual_record_can_be_saved_before_or_after_organization(scene, state):
    w = scene
    key = w.save(purposes=["record", "organize"])
    if state != "disabled":
        w.authorise()
    if state == "empty":
        w.state["indices"] = []
    if state == "partial":
        w.state["failure"] = "timeout"
    if state != "pending":
        w.prepare()
    calls = list(w.calls)
    assert w.read()["state"] == state
    assert hearings.current(w.db, w.patient, key, 1, "record")["quote"] == FIRST
    _manual_record(w, key, "saved")
    assert not w.read()["items"] and not w.read()["matches"]
    w.prepare()
    assert w.calls == calls
    draft, = w.db.execute("SELECT consultation,status FROM pharmacy_visit_records WHERE visit_id=?", (w.visit,))
    assert tuple(draft) == (FIRST, "draft")


@pytest.mark.parametrize("event", ["adopted", "rejected", "pending", "conflict", "memo", "withdraw", "cancel",
                                    "model", "off", "unlink", "deactivate", "substitute"])
def test_late_job_cannot_replace_a_human_decision_or_a_newer_source(scene, event, monkeypatch):
    w = scene
    kit.links.link(w.db, w.patient, 11, actor=w.actor)
    key = w.save(purposes=["record", "organize"])
    w.authorise()

    def change():
        if event == "memo":
            memos.add(w.db, w.visit, "以前と異なる訪問メモ", actor=w.actor)
        elif event == "cancel":
            kit.visits.update(w.db, kit.REGISTRY, w.visit, {"status": "cancelled"}, expected_version=1, actor=w.actor)
        elif event == "substitute":
            substitute = kit.staff(w.db, w.actor, name="合成 代行", codes=("pharmacy.pharmacist",))["staff_id"]
            kit.visits.update(w.db, kit.REGISTRY, w.visit, {"staff_id": substitute}, expected_version=1, actor=w.actor)
        elif event == "withdraw":
            api.write(w.db, "pharmacy/hearing.withdraw", dict(actor=w.actor, patient=w.patient, visit=w.visit,
                expected_visit_version=1, id=key, expected_version=1, reason="合成撤回"), registry=kit.REGISTRY, allowed=None,
                actor_context=w.session)
        elif event == "unlink":
            kit.links.unlink(w.db, w.patient, 11, actor=w.actor)
        elif event == "off":
            w.authorise(False, version=1)
        elif event == "model":
            w.state.update(model="異なる合成モデル")
        elif event == "deactivate":
            w.db.execute("UPDATE staff SET active=0,version=version+1 WHERE staff_id=?", (w.actor,))
        elif event in ("adopted", "rejected"):
            _manual_record(w, key, "saved" if event == "adopted" else event)
        else:
            monkeypatch.setattr(pharmacy_reuse, "decisions", lambda *args: {key: [("synthetic", event)]})
    w.state["during"] = change
    w.prepare()
    assert w.calls == [FIRST]
    assert tuple(w.db.execute("SELECT state,indices FROM pharmacy_hearing_indexes").fetchone()) == ("stale", "[]")
    if event in ("cancel", "deactivate", "substitute"):
        with pytest.raises(ValueError):
            w.read()
    else:
        assert not w.read()["items"]


def test_repeated_true_is_unchanged_but_a_new_permission_period_invalidates_the_index(scene):
    w = scene
    w.save()
    w.authorise()
    w.prepare()
    w.authorise(True, version=1)
    w.prepare()
    assert w.calls == [FIRST] and w.read()["state"] == "available"
    w.authorise(False, version=2)
    assert w.read()["state"] == "disabled"
    w.authorise(True, version=3)
    assert w.read()["state"] == "pending"
    w.prepare()
    assert w.calls == [FIRST, FIRST] and w.read()["state"] == "available"


def test_withdrawn_wish_cancels_only_its_reference(scene):
    w = scene
    key = w.save(purposes=["profile", "organize"])
    other = w.save(len(FIRST), len(FIRST + SECOND))

    def record(values, prior=None):
        body = {"actor": w.actor, "patient": w.patient, "expected_version": prior or 0, "supersedes": prior,
                "values": values}
        return api.write(w.db, "pharmacy/wish.record", body, registry=kit.REGISTRY, allowed=None,
                         actor_context=w.session)["record"]["wish_id"]

    wish = record(dict(response="stated", fact_id=key, fact_version=1, sharing="internal", purposes=["organize"]))
    w.authorise()

    def withdraw():
        if w.calls[-1] == FIRST:
            record(dict(response="withdrawn", reason="合成の再確認"), wish)

    w.state["during"] = withdraw
    w.prepare()
    w.prepare()
    assert sorted(w.calls) == sorted([FIRST, SECOND])
    assert [item["fact_id"] for item in w.read()["items"]] == [other]
    assert [item["fact_id"] for item in w.read()["matches"]] == [other]
    assert tuple(w.db.execute("SELECT state,indices FROM pharmacy_hearing_indexes WHERE fact_id=?", (key,)).fetchone()) == (
        "stale", "[]")


def test_rules_survive_disabled_and_failure_retry_remains_bounded(scene):
    w = scene
    w.save()
    w.prepare()
    result = w.read()
    assert not w.calls and result["state"] == "disabled" and result["matches"][0]["words"] == ["朝食", "自宅"]
    w.authorise()
    w.state["failure"] = "busy"
    w.prepare()
    assert w.read()["state"] == "partial"
    del w.state["failure"]
    w.state["indices"] = [5]  # Found in another fact only.
    for _ in range(3):
        w.db.execute("UPDATE pharmacy_hearing_indexes SET updated_at=0")
        w.prepare()
    assert len(w.calls) == 2 and w.read()["matches"] == result["matches"] and not w.read()["items"]
    w.state.update(model="別モデル", indices=[])
    assert w.read()["state"] == "pending"
    w.prepare()
    assert w.read()["state"] == "empty" and len(w.calls) == 3


def test_filter_auth_and_version_checks_even_when_ready(scene):
    w = scene
    kit.links.link(w.db, w.patient, 11, actor=w.actor)
    w.save()
    w.authorise()
    w.prepare()
    assert w.read()["items"]
    clerk = kit.staff(w.db, w.actor)["staff_id"]
    for args in (dict(who={}), dict(who={**w.session, "staff_id": clerk}), dict(actor=clerk),
                 dict(allowed={12}), dict(version=2), dict(patient=kit.patient(w.db, w.actor)["patient_id"])):
        with pytest.raises(ValueError):
            w.read(**args)
    for result in (w.read(scope="home"), w.read(allowed={11})):
        assert not result["matches"] and not result["items"]
    assert w.calls == [FIRST]


def test_no_inference_without_a_dated_attributable_permitted_span(scene):
    w = scene
    w.save(purposes=["record"])
    w.save(speaker="unknown")
    w.save(subject="unknown")
    w.save(observed_on="")
    w.save(kind="assessment")
    w.authorise()
    w.prepare()
    assert not w.calls and w.read()["state"] == "empty"


def test_cannot_start_from_browser_and_ordinary_reads_are_read_only(scene):
    w = scene
    key = w.save()
    w.authorise()
    with closing(runs.Runs(store.default_path(w.tmp_path), kit.REGISTRY, root=w.tmp_path)) as manager:
        with pytest.raises(ValueError, match="bad_request"):
            api.write(w.db, "inference.start", dict(actor=w.actor, patient=w.patient, purpose=CODE, id=key),
                      registry=kit.REGISTRY, allowed=None, inference_runs=manager, actor_context=w.session)
        assert not manager.jobs
    with pytest.raises(ValueError, match="unknown_system_actor"):
        kit.REGISTRY.system_actor(CODE, "visit_record.confirm")
    for phase in ("pending", "available"):
        calls, changes = len(w.calls), w.db.total_changes
        for _ in range(10):
            result = w.read()
            assert result["state"] == phase and FIRST not in json.dumps(result, ensure_ascii=False)
        assert len(w.calls) == calls and w.db.total_changes == changes
        w.prepare()
    assert w.calls == [FIRST]


def test_second_worker_and_daily_cap_cannot_start_duplicates(scene, monkeypatch):
    w = scene
    key = w.save()
    w.authorise()
    with monkeypatch.context() as cap:
        cap.setattr(runs, "DAILY", 0)
        w.prepare()
        assert not w.calls
    w.state["during"] = w.prepare
    w.prepare()
    assert w.calls == [FIRST]
    item = organize.eligible(w.db, w.patient, ("local", w.state["model"]))[key]
    assert night._claim(w.db, kit.REGISTRY, item, ("local", w.state["model"]), None) is None
    assert w.read()["items"][0]["fact_id"] == key


def test_old_ledger_upgrade_collision_and_reopen(tmp_path):
    core, pharmacy = kit.REGISTRY.modules
    old = kit.through(pharmacy, "hearing_indexes", tmp_path / "previous", before=True)
    path = store.default_path(tmp_path)
    with closing(store.connect(path, (core, old))) as db:
        _, patient = kit.staff_and_patient(db)
        assert store.verified_migration_versions(db, (core, old))["pharmacy"] == 63
    backup = path.read_bytes()
    with closing(store.connect(path, (core, old))) as db:
        db.execute("CREATE TABLE pharmacy_hearing_indexes_running(x)")
    with pytest.raises(sqlite3.OperationalError):
        store.connect(path, kit.REGISTRY.modules)
    with closing(store.connect_readonly(path)) as db:
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='pharmacy_hearing_indexes'").fetchone()
        assert store.verified_migration_versions(db, kit.REGISTRY.modules)["pharmacy"] == 63
    restored = tmp_path / "restored.db"
    restored.write_bytes(backup)
    restored.chmod(0o600)
    for _ in range(2):
        with closing(store.connect(restored, kit.REGISTRY.modules)) as db:
            assert db.execute("SELECT patient_id FROM patients").fetchone()[0] == patient
            assert not db.execute("SELECT * FROM pharmacy_hearing_indexes").fetchall()
            assert store.verified_migration_versions(db, kit.REGISTRY.modules)["pharmacy"] >= 64


@pytest.mark.parametrize("recover", [True, False])
def test_missing_config_only_at_completion_allows_one_retry_after_recovery(scene, monkeypatch, recover):
    w = scene
    w.save()
    w.authorise()
    settings = {"value": {}}
    monkeypatch.setattr(night, "load_config_checked", lambda **kw: settings["value"])
    w.state["during"] = lambda: settings.update(value=None)
    w.prepare()
    assert w.read()["state"] == "pending" and not w.read()["items"]
    settings["value"] = {}
    if recover:
        del w.state["during"]
    w.prepare()
    assert w.calls == [FIRST]
    for _ in range(3):
        w.db.execute("UPDATE pharmacy_hearing_indexes SET updated_at=0")
        w.prepare()
        settings["value"] = {}
    assert w.calls == [FIRST, FIRST]
    assert w.read()["state"] == ("available" if recover else "partial")
    assert bool(w.read()["items"]) == recover
    assert w.read()["matches"]


@pytest.mark.parametrize("confirm", [True, False])
def test_ordinary_visit_record_writes_discard_in_flight_and_saved_headings(scene, confirm):
    w = scene
    w.save()
    w.authorise()
    with store.transaction(w.db):
        draft = reports.create_tx(w.db, dict(visit_id=w.visit, patient_id=w.patient, patient_specific="合成の記録"),
                                  actor=w.actor)

    def change():
        with store.transaction(w.db):
            if confirm:
                reports.confirm_tx(w.db, kit.REGISTRY, draft["record_id"], expected_version=1, actor=w.actor)
            else:
                reports.update_tx(w.db, draft["record_id"], dict(patient_specific="合成の訂正"),
                                  expected_version=1, actor=w.actor)

    w.state["during"] = change
    w.prepare()
    assert tuple(w.db.execute("SELECT state,indices FROM pharmacy_hearing_indexes").fetchone()) == ("stale", "[]")
    assert not w.read()["items"]
    del w.state["during"]
    w.prepare()
    if confirm:
        assert w.calls == [FIRST] and w.read()["state"] == "empty"
    else:
        assert w.calls == [FIRST, FIRST] and w.read()["items"]
        with store.transaction(w.db):
            reports.confirm_tx(w.db, kit.REGISTRY, draft["record_id"], expected_version=2, actor=w.actor)
        assert not w.read()["items"]
        w.prepare()
        assert w.calls == [FIRST, FIRST]


@pytest.mark.parametrize("late", [False, "at_expiry", "after_recovery"])
def test_final_hearing_lease_expires_without_a_third_run(scene, monkeypatch, late):
    from test_pharmacy_brief_digest import interrupted_final_attempt

    scene.save()
    scene.authorise()
    fixed = scene.read()["matches"]

    def show():
        result = scene.read()
        assert not result["items"] and result["matches"] == fixed
        return result["state"]

    interrupted_final_attempt(scene, monkeypatch, table="pharmacy_hearing_indexes", payload="indices",
                              state=scene.state, show=show, late=late)

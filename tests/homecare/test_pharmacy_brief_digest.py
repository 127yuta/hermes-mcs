"""訪問前の重複引用。実モデル、実投稿、実台帳は使わない。"""
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
import json
import sqlite3
import time
from types import SimpleNamespace

import pytest

import homecare_api
import homecare_carryovers as carryovers
import homecare_inference_bench as bench
import homecare_inference_runs as runs
import homecare_sheet
import homecare_store as store
import homecare_team
import homecare_testkit as kit
import local_chat_homecare_sources as sources_view
import pharmacy_brief_digest as digest
import pharmacy_brief_night as night
import pharmacy_records_reports as reports
from site_time import JST

NOW = datetime(2030, 2, 27, 21, tzinfo=JST)
QUOTE = "合成薬Aを1錠使いました。"


def day(n):
    return (NOW.date() + timedelta(days=n)).isoformat()


def test_numbered_only_and_unchanged_words():
    purpose, rows, _, _ = bench.load(digest.CODE)
    assert purpose == digest.PURPOSE
    for row in rows:
        assert digest.accept(row["material"], row["expect"]) == row["expect"]
        if not row["expect"]["groups"]:
            assert digest.accept(row["material"], {"groups": [["S1", "S2"]]}) is None
    data = rows[0]["material"]
    for invalid in (["S1"], ["S1", "S1"], ["S2", "S3"], [1, 2], ["S1", {}]):
        assert digest.accept(data, {"groups": [invalid]}) is None
    assert digest.accept(data, {"groups": []}) == {"groups": []}
    for text in ("合成薬B", "10錠", "使用していません", "問題なし"):
        assert digest.accept(data, {"groups": [["S1", "S2"]], "text": text}) is None
    assert digest.accept(data, {"groups": [["S2", "S1"], ["S1", "S2"]]}) == rows[0]["expect"]
    assert purpose.cloud_read is None
    with pytest.raises(ValueError, match="bad_request"):
        purpose.collect(None, {})


def test_upgrade_is_atomic_and_reopens(tmp_path):
    path = tmp_path / "ledger.db"
    core, pharmacy = kit.REGISTRY.modules
    old = kit.through(pharmacy, "brief_digests", tmp_path / "old", before=True)
    with closing(store.connect(path, (core, old))) as db:
        _, patient = kit.staff_and_patient(db)
        assert store.verified_migration_versions(db, (core, old))["pharmacy"] == 51
        db.execute("CREATE TABLE pharmacy_brief_digests_visit(x)")
    saved = path.read_bytes()
    with pytest.raises(sqlite3.OperationalError):
        store.connect(path, (core, pharmacy))
    with closing(store.connect_readonly(path)) as db:
        assert store.verified_migration_versions(db, (core, pharmacy))["pharmacy"] == 51
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='pharmacy_brief_digests'").fetchone()
    restored = tmp_path / "restored.db"
    restored.write_bytes(saved)
    restored.chmod(0o600)
    with closing(store.connect(restored, (core, old))) as db:
        db.execute("DROP TABLE pharmacy_brief_digests_visit")
    for _ in range(2):
        with closing(store.connect(restored, (core, pharmacy))) as db:
            assert store.verified_migration_versions(db, (core, pharmacy))["pharmacy"] >= 52
            assert db.execute("SELECT patient_id FROM patients").fetchone()[0] == patient
            assert not db.execute("SELECT * FROM pharmacy_brief_digests").fetchall()


@pytest.fixture
def world(tmp_path, monkeypatch):
    db = kit.connect(store.default_path(tmp_path))
    actor, patient = kit.staff_and_patient(db)
    clerk = kit.staff(db, actor)["staff_id"]
    kit.links.link(db, patient, 11, actor=actor)
    registry = kit.REGISTRY
    def plan(offset, person=patient, kind="pharmacy.home_visit"):
        return kit.visits.create(db, registry, {"patient_id": person, "visit_date": day(offset), "kind": kind},
                                 actor=actor)["visit_id"]
    visit = plan(1)
    second = plan(2)
    only_third = kit.patient(db, actor)["patient_id"]
    plan(3, only_third)
    plan(1, only_third, "pharmacy.task.contract")
    original = {"quote": QUOTE, "hash": "first", "ready": True, "now": NOW}
    calls = []
    sources = SimpleNamespace(content_hashes=lambda posts: {post: original["hash"] for post in posts})

    @contextmanager
    def reader(projects):
        assert projects == [11]
        def render(channel, **options):
            row = {"quotes": [original["quote"]], "message_id": 50, "posted_at_ts": 10, "source": "合成"}
            return {"snapshot": {"generation_id": "g"}, "sections": [
                {"key": "changes", "items": [dict(row)]}, {"key": "replies", "items": [dict(row)]},
                {"key": "signals", "items": [{"message_id": 5, "text": "合成・未解消"}]}]}
        yield [{"project_id": 11, "patient_name": "合成", "project_type": 1, "karte_id": None}], render

    def ask(db, registry, code, data, cfg, **options):
        assert not db.in_transaction and code == digest.CODE
        assert "合成・未解消" not in data["rows"]
        with options["spawn_guard"](time.monotonic() + 10):
            assert db.in_transaction
        calls.append(data)
        if callback := original.get("during"):
            callback()
        if failure := original.get("failure"):
            return failure, None
        return "done", digest.accept(data, {"groups": [["S1", "S2"]]})

    def prepare():
        runs.prepare_background_inferences({}, tmp_path, time.monotonic() + 470)

    def show(who=actor, allowed=None, target=visit, compare="guidance", scope="all", **options):
        params = dict(patient=patient, project=11, compare=compare, visit=target, scope=scope, **options)
        return homecare_api.read(db, "sheet-brief", params,
                                 registry=registry, inference_runs=SimpleNamespace(root=tmp_path), allowed=allowed,
                                 actor_context={"staff_id": who, "auth_method": "session"},
                                 sheet_reader=reader, care_events=sources)["data"]

    monkeypatch.setattr(night, "site_now", lambda: original["now"])
    monkeypatch.setattr(kit.visits, "site_now", lambda: original["now"])
    monkeypatch.setattr(digest, "site_dates", lambda now: (day(0), day(2)))
    monkeypatch.setattr(digest.contract, "resolve", lambda *a: ("local", original.get("model", "合成")))
    monkeypatch.setattr(digest.contract, "readiness", lambda *a, **kw: "ready" if original["ready"] else "off")
    monkeypatch.setattr(digest.homecare_settings, "value", lambda *a, **kw: True)
    monkeypatch.setattr(digest, "load_config_checked", lambda **kw: {})
    monkeypatch.setattr(sources_view, "snapshot_signature", lambda *a: "g")
    monkeypatch.setattr(sources_view, "sheet_reader", lambda *a: reader)
    monkeypatch.setattr(sources_view, "care_event_reader", lambda *a: sources)
    monkeypatch.setattr(night.inference, "ask", ask)
    try:
        yield SimpleNamespace(**locals())
    finally:
        db.close()


def test_night_uses_the_screen_brief_and_rejects_a_changed_publication(world, monkeypatch):
    w = world
    visit = {"patient_id": w.patient, "visit_id": w.visit}
    params = {"patient": w.patient, "project": 11, "visit": w.visit, "compare": "guidance"}
    expected = homecare_api.read(w.db, "sheet-brief", params, registry=w.registry, sheet_reader=w.reader)

    def material(db, patient, selected, channel, data, events, target):
        assert (patient, selected, events) == (w.patient, visit, w.sources)
        return channel, data

    monkeypatch.setattr(digest, "material", material)
    assert night._read(w.db, w.registry, w.tmp_path, visit, None) == (expected["mcs"], expected["data"])
    publications = iter(("first", "next"))
    monkeypatch.setattr(sources_view, "snapshot_signature", lambda *_: next(publications))
    with pytest.raises(RuntimeError, match="^snapshot_changed$"):
        night._read(w.db, w.registry, w.tmp_path, visit, None)
    assert not w.db.in_transaction and not w.calls


def test_two_nights_one_patient_and_fixed_fallback(world):
    w = world
    assert list(digest.targets(w.db, day(1), day(2))) == [w.patient]
    assert "digest" not in w.show() and not w.calls
    assert w.show()["digest_state"] == "pending"
    w.prepare()
    w.prepare()
    data = w.show()
    assert data["digest_state"] == "available"
    assert data["digest"] == [{"quote": QUOTE, "refs": [
        {"section": "changes", "message_id": 50}, {"section": "replies", "message_id": 50}]}]
    assert "digest" not in w.show(w.clerk)
    assert "digest" not in w.show(allowed={11})
    assert "digest" not in w.show(target=w.second)
    w.original["ready"] = False
    assert w.show()["digest_state"] == "disabled"
    assert w.show()["sections"] == data["sections"] and "digest" not in w.show()
    w.prepare()
    assert len(w.calls) == 1
    saved = w.db.execute("SELECT groups_json FROM pharmacy_brief_digests").fetchone()[0]
    assert json.loads(saved) == [["S1", "S2"]]
    audit = w.db.execute("SELECT after_json FROM audit_events WHERE system_code=?", (digest.CODE,)).fetchall()
    assert len(audit) == 2 and all(QUOTE not in r[0] for r in audit)


def test_late_reply_retry_and_daytime_edit(world):
    w = world
    w.original.update(during=lambda: w.original.update(hash="corrected"))
    w.prepare()
    assert "digest" not in w.show()
    w.original.update(during=None, now=NOW.replace(hour=12))
    w.prepare()
    assert w.show()["digest"] and len(w.calls) == 2
    w.original.update(quote="合成薬Aを10錠使いました。")
    assert "digest" not in w.show()
    w.prepare()
    assert w.show()["digest"][0]["quote"] == w.original["quote"]
    w.original.update(model="別モデル")
    assert "digest" not in w.show()
    w.original.update(failure="timeout")
    for _ in range(3):
        w.prepare()
        w.db.execute("UPDATE pharmacy_brief_digests SET updated_at=0")
    assert "digest" not in w.show() and len(w.calls) == 5


def test_cancellation_and_unlink(world):
    w = world
    w.original.update(during=lambda: w.db.execute("UPDATE visits SET status='cancelled' WHERE visit_id=?", (w.visit,)))
    w.prepare()
    assert "digest" not in w.show(target=w.second)
    assert tuple(w.db.execute("SELECT state,groups_json FROM pharmacy_brief_digests").fetchone()) == ("failed", "[]")
    assert w.db.execute("SELECT json_extract(after_json,'$.state') FROM audit_events "
                        "WHERE system_code=? AND kind='inference.result'", (digest.CODE,)).fetchone()[0] == "stale"
    w.original.update(during=None)
    w.prepare()
    assert w.show(target=w.second)["digest"]
    kit.links.unlink(w.db, w.patient, 11, actor=w.actor)
    w.prepare()
    assert len(w.calls) == 2
    with pytest.raises(ValueError):
        w.show(target=w.second)


def test_no_budget_no_new_daytime_work_and_stale_claim(world):
    w = world
    runs.prepare_background_inferences({}, w.tmp_path, time.monotonic() + 80)
    assert not w.calls
    w.original.update(now=NOW.replace(hour=12))
    w.prepare()
    assert not w.calls
    w.original.update(now=NOW)
    runs.prepare_background_inferences({}, w.tmp_path, time.monotonic() + 120)
    assert len(w.calls) == 1
    visit = digest.targets(w.db, day(1), day(2))[w.patient]
    # A runner that saw no previous index may not replace a result saved while it was reading.
    assert night._claim(w.db, w.registry, visit, "a" * 64, ("local", "合成"), time.time(), None) is None
    assert w.show()["digest"]


def test_factual_linkage_requires_one_post_same_time_and_one_unambiguous_jump(world):
    w = world
    channel = {"kind": "patient_room", "project_id": 11}
    visit = digest.targets(w.db, day(1), day(2))[w.patient]
    base = dict(message_id=7, quotes=[QUOTE], posted_at_ts=5)
    def collect(other, *, again=False):
        data = {"sections": [{"key": "changes", "items": [base]},
                             {"key": "replies", "items": [other, other] if again else [other]}]}
        return digest.material(w.db, w.patient, visit, channel, data, w.sources, ("local", "合成"))
    assert collect(base)
    for change in (dict(message_id=8), dict(posted_at_ts=7), dict(project_id=12), dict(quotes=["合成薬Aを10錠使いました。"]),
                   dict(quotes=["合成薬Aを使っていません。"]), dict(quotes=[QUOTE, "複数の引用"])):
        assert collect(dict(base, **change)) is None
    assert collect(base, again=True) is None
    w.original["hash"] = None
    assert collect(base) is None


def test_reuse_common_evidence_only_for_current_schedule_and_staff(world):
    w = world
    def change(visit_id, **values):
        version = kit.visits.visit(w.db, visit_id)["version"]
        kit.visits.update(w.db, w.registry, visit_id, values, actor=w.actor, expected_version=version)

    substitute = kit.staff(w.db, w.actor, name="合成 代行", codes=("pharmacy.pharmacist",))["staff_id"]
    change(w.visit, staff_id=w.actor)
    w.prepare()
    first = w.show()
    assert first["digest"] and first["digest_at"] > 0
    assert "digest" not in w.show(substitute)
    w.original.update(now=NOW.replace(hour=12))
    change(w.visit, visit_date=day(2), start_time="10:00", staff_id=substitute)
    assert "digest" not in w.show()
    assert "digest" not in w.show(substitute, allowed={11})
    assert w.show(substitute)["digest_at"] == first["digest_at"]
    w.prepare()
    change(w.visit, status="cancelled")
    with pytest.raises(ValueError, match="not_found"):
        w.show(substitute)
    w.prepare()
    assert w.show(target=w.second)["digest_at"] == first["digest_at"]
    assert len(w.calls) == 1
    change(w.second, status="cancelled")
    w.prepare()
    assert not w.db.execute("SELECT 1 FROM pharmacy_brief_digests").fetchone()
    assert len(w.calls) == 1


def test_guidance_material_key_keeps_evidence_revision_without_schedule(monkeypatch, world):
    w = world
    guidance = {"visit_id": 5, "version": 1, "visit_date": day(-2), "start_time": "09:00",
                "actual_start_time": None, "kind": "pharmacy.home_visit"}
    api = w.registry.modules[1].api
    monkeypatch.setattr(api, "guidance_visit", lambda *a, **kw: guidance)

    def keys(version):
        channel = dict(project_id=11, kind="patient_room", since=10, since_visit={"visit_id": 7},
                       comparison_visit={"visit_id": w.visit, "version": version})
        homecare_sheet.brief_comparison(w.db, SimpleNamespace(registry=w.registry), w.patient, channel, "guidance")
        return channel["comparison_key"], channel["guidance_material_key"]
    first, shared = keys(1)
    changed, same = keys(2)
    assert first != changed and shared == same
    guidance["version"] += 1
    assert keys(2)[1] != shared


def _done(w, offset, kind="pharmacy.home_visit"):
    return kit.visits.create(w.db, w.registry, {"patient_id": w.patient, "staff_id": w.actor, "visit_date": day(offset),
                                               "kind": kind, "start_time": "09:00", "status": "done"}, actor=w.actor)


def test_other_appointment_unchanged_evidence_but_guidance_correction_invalidates(world):
    w = world
    guided = _done(w, -8)
    with store.transaction(w.db):
        draft = reports.create_tx(w.db, {"patient_id": w.patient, "visit_id": guided["visit_id"],
                                         "patient_specific": "合成所見", "guidance": "合成指導"}, actor=w.actor)
        record = reports.confirm_tx(w.db, w.registry, draft["record_id"], expected_version=draft["version"], actor=w.actor)
    _done(w, -1, "pharmacy.delivery")
    w.prepare()
    original = w.show()
    assert original["digest"]
    # A change to the second appointment must neither displace nor regenerate the first one.
    kit.visits.update(w.db, w.registry, w.second, {"start_time": "10:30"}, expected_version=1, actor=w.actor)
    w.prepare()
    assert w.show()["digest_at"] == original["digest_at"]
    for other in (w.show(target=w.second), w.show(compare="visit"), w.show(allowed={11}),
                  w.show(scope="home"), w.show(scope=f"person:{w.patient}")):
        assert "digest" not in other and "digest_at" not in other
        assert other["sections"] == original["sections"]
    with store.transaction(w.db):
        reports.correct_tx(w.db, record["record_id"], {"patient_specific": "合成所見", "guidance": "合成の訂正"},
                           reason="合成", expected_version=record["version"], actor=w.actor)
    assert "digest" not in w.show() and len(w.calls) == 1
    w.prepare()
    assert w.show()["digest"] and len(w.calls) == 2


@pytest.mark.parametrize("state", ["off", "busy", "unavailable", "timeout", "invalid"])
def test_fallback_keeps_every_unresolved_item_even_before_the_comparison_window(world, state):
    w = world
    old = _done(w, -40)
    expected = [carryovers.add(w.db, old["visit_id"], {"body": f"合成・未確認{i}"}, actor=w.actor)["carryover_id"]
                for i in range(12)]
    _done(w, -1, "pharmacy.delivery")
    fixed = w.show()["sections"]
    w.original.update(ready=state != "off", failure=state)
    w.prepare()
    for target in (w.visit, w.second):
        data = w.show(target=target)
        assert "digest" not in data and "digest_at" not in data
        if target == w.visit:
            assert data["digest_state"] == ("disabled" if state == "off" else "partial")
        assert data["sections"] == fixed and fixed[-1]["items"][0]["text"] == "合成・未解消"
        rows = homecare_api.read(w.db, "visit-carryovers", {"patient": w.patient}, registry=w.registry)["items"]
        assert [row["carryover_id"] for row in rows if row["state"] == "open"] == expected
    assert len(w.calls) == (0 if state == "off" else 1)


def test_fixed_sections_do_not_read_optional_hashes_or_start_work(world, monkeypatch):
    w = world
    w.prepare()
    reads = []
    hashes = w.sources.content_hashes

    def traced(posts):
        reads.append(posts)
        return hashes(posts)

    monkeypatch.setattr(w.sources, "content_hashes", traced)
    fixed = w.show(digest="fixed")
    assert fixed["digest_state"] == "deferred" and "digest" not in fixed
    assert fixed["sections"][-1]["items"][0]["text"] == "合成・未解消"
    homecare_team.assign(w.db, w.registry, w.patient, w.actor, "pharmacy.primary_pharmacist",
                         expected_assignments=[], actor=w.actor)
    assert "digest_state" not in w.show(scope="mine", actor=w.actor, digest="fixed")
    with pytest.raises(ValueError, match="bad_request"):
        w.show(scope="mine", actor=w.actor, digest="only")
    assert "digest_state" not in w.show(w.clerk, digest="fixed")
    assert "digest_state" not in w.show(allowed={11}, digest="fixed")
    assert not reads
    extra = w.show(digest="only")
    assert extra["snapshot"] == fixed["snapshot"] and "sections" not in extra
    assert "state_comparison" not in extra and extra["digest_state"] == "available"
    assert extra["digest"][0]["quote"] == QUOTE and reads == [[(11, 50)]]
    w.original["hash"] = "revised"
    assert w.show(digest="only")["digest_state"] == "pending"
    assert len(w.calls) == 1


@pytest.mark.parametrize(("groups", "state", "label"), [([["S1", "S99"]], "failed", "partial"), ([], "done", "empty")])
def test_rejected_references_are_not_saved_as_a_successful_empty_answer(world, monkeypatch, groups, state, label):
    w = world
    replies = []

    def stub(*args, **kwargs):
        with kwargs["spawn_guard"]:
            replies.append(1)
        return SimpleNamespace(returncode=0, stdout=json.dumps({"state": "answered", "answer": {"groups": groups}}))

    def answer(db, registry, code, data, cfg, **options):
        return night.inference._one(code, digest.PURPOSE, data, ("local", "合成"), w.tmp_path,
                                    None, time.monotonic() + 100, options["spawn_guard"])

    monkeypatch.setattr(night.inference, "run_owned", stub)
    monkeypatch.setattr(night.inference, "ask", answer)
    w.prepare()
    assert tuple(w.db.execute("SELECT state,groups_json FROM pharmacy_brief_digests").fetchone()) == (state, "[]")
    assert w.show(digest="only")["digest_state"] == label
    assert w.show(digest="fixed")["sections"][-1]["items"][0]["text"] == "合成・未解消"
    assert replies == [1]


def interrupted_final_attempt(w, monkeypatch, *, table, payload, state, show, late):
    """Both jobs use the same lease. Stop after the committed claim, before saving any result."""
    class Stopped(BaseException):
        pass

    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)

    def stop():
        raise Stopped

    def read():
        before = w.db.total_changes, len(w.calls)
        result = show()
        assert before == (w.db.total_changes, len(w.calls))
        return result

    def row():
        return w.db.execute(f"SELECT request,attempt,state,{payload} AS result FROM {table}").fetchone()

    state["during"] = stop
    with pytest.raises(Stopped):
        w.prepare()
    first = row()
    assert first["attempt"] == 1 and first["state"] == "running"
    now += night.LEASE - 1
    w.prepare()
    assert read() == "pending" and row()["request"] == first["request"]

    def finish_late():
        nonlocal now
        now += night.LEASE
        if late == "after_recovery":
            w.prepare()

    now += 1
    assert read() == "pending"
    if late:
        state["during"] = finish_late
        w.prepare()
    else:
        with pytest.raises(Stopped):
            w.prepare()
        now += night.LEASE - 1
        w.prepare()
        assert read() == "pending" and row()["state"] == "running"
        now += 1
    del state["during"]
    final = row()
    assert final["request"] != first["request"] and final["attempt"] == 2
    assert read() == "partial" and final["result"] == "[]"
    w.prepare()
    now += 1
    w.prepare()
    assert read() == "partial" and row()["state"] == "failed" and len(w.calls) == 2
    audits = w.db.execute("SELECT after_json FROM audit_events WHERE kind='inference.result' "
                          "AND json_extract(after_json,'$.request')=?", (final["request"],)).fetchall()
    assert len(audits) == 1 and json.loads(audits[0][0])["state"] in ("stale", "failed")


@pytest.mark.parametrize("late", [False, "at_expiry", "after_recovery"])
def test_final_brief_lease_expires_without_a_third_run(world, monkeypatch, late):
    fixed = world.show()["sections"]

    def show():
        result = world.show()
        assert "digest" not in result and result["sections"] == fixed
        return result["digest_state"]

    interrupted_final_attempt(world, monkeypatch, table="pharmacy_brief_digests", payload="groups_json",
                              state=world.original, show=show, late=late)

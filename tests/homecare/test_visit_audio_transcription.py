"""実行物を起動せず、合成の音声・台帳・承認記録で文字起こしの境界を検査する。"""
from contextlib import nullcontext
import hashlib
import json
import os
import threading
from types import SimpleNamespace
import time

import pytest

import homecare_api
import homecare_inference_contract as contract
import homecare_transcription as jobs
import homecare_transcription_engine as engine
import homecare_visits as visits
from mcs_util import payload_hash
import pharmacy_conversation as conversation
from test_visit_audio_retention import REGISTRY, new_visit, recorded, world as world

SEGMENT = dict(n=0, start_sample=100, end_sample=1000, text="合成薬AAが2錠。")
MANIFEST = {"engine": "a" * 64, "model": "b" * 64}


@pytest.fixture
def queued(world, monkeypatch):
    db, actor, patient, root = world
    visit = new_visit(db, actor, patient)
    monkeypatch.setattr(engine, "approved", lambda root: MANIFEST)
    monkeypatch.setattr(engine, "command", lambda *args: ["stub"])
    monkeypatch.setattr(engine, "transcribe", lambda *a, **kw: [SEGMENT])
    db.execute("INSERT INTO homecare_settings(key,module,value_json,updated_by,updated_at,created_at) "
               "VALUES(?,'core','true',?,1,1)", (jobs.ENABLED, actor))
    key = recorded(db, actor, visit, now=time.time())
    assert jobs.status(db, visit)[0]["state"] == "queued"
    return db, actor, patient, root, visit, key


def revoke(db, actor, patient):
    homecare_api.write(db, "audio-consent.revoke", {
        "actor": actor, "patient": patient, "expected_version": 1, "revoked_on": visits.site_today()},
        registry=REGISTRY, allowed=None)


def test_ready_and_revoke(queued):
    db, actor, patient, root, visit, key = queued
    jobs.run_one(db, root=root)
    state, = jobs.status(db, visit)
    assert state["state"] == "ready" and state["segment_count"] == 1
    version = state["version"]
    for wrong in ((visit + 1, key, version), (visit, key, version + 1)):
        with pytest.raises(ValueError):
            jobs.segments(db, *wrong)
    assert not jobs.enqueue(db, key, root=root)
    assert conversation.subject(db, {"id": visit}) == patient
    material, _ = conversation.collect(db, {"id": visit})
    assert json.loads(material["turns"])[0]["text"] == SEGMENT["text"]
    ref = dict(turn=0, start=0, end=len(SEGMENT["text"]), quote=SEGMENT["text"])
    draft = conversation.accept(material, {"fields": [{"field": "leftover", "text": "合成薬AAが2錠", "refs": [ref]}]})
    created = db.execute("SELECT created_at FROM visit_audio WHERE audio_id=?", (key,)).fetchone()[0]
    assert draft["fields"][0]["refs"] == [dict(ref, audio_id=key, version=version, segment=0,
                                               created_at=created, start_sample=SEGMENT["start_sample"])]
    revoke(db, actor, patient)
    assert jobs.segments(db, visit, key, version) == [SEGMENT]
    with pytest.raises(ValueError):
        conversation.collect(db, {"id": visit})
    assert all(SEGMENT["text"] not in row[0] for row in db.execute(
        "SELECT after_json FROM audit_events WHERE kind='transcription.state'"))


def test_draft_and_prescription_marks_include_statements_beyond_the_first_page(queued, monkeypatch):
    db, actor, patient, root, visit, key = queued
    segments = [dict(n=n, start_sample=n * 100, end_sample=n * 100 + 50, text=f"合成の発言{n}") for n in range(102)]
    monkeypatch.setattr(engine, "transcribe", lambda *a, **kw: segments)
    jobs.run_one(db, root=root)
    version = jobs.status(db, visit)[0]["version"]
    material, _ = conversation.collect(db, {"id": visit})
    assert [row["segment"] for row in json.loads(material["turns"])] == list(range(102))
    params = dict(patient=str(patient), visit=str(visit), audio=str(key), version=str(version))
    marks = homecare_api.read(db, "pharmacy/conversation-marks", params, registry=REGISTRY, allowed={11},
                              actor_context={"staff_id": actor, "auth_method": "session"})
    assert isinstance(marks, dict) and list(marks["marks"]) == [str(n) for n in range(102)]


def confirm_record(db, visit):
    """What confirming the visit's record does to its sound: the keeping period starts again (not a new version)."""
    import homecare_audio_retention as retention
    import homecare_store
    with homecare_store.transaction(db):
        assert retention.mark_confirmed_tx(db, visit, time.time()) == 1


def test_a_record_confirmed_while_queued_still_gets_its_text(queued):
    db, _actor, _patient, root, visit, key = queued
    confirm_record(db, visit)
    jobs.run_one(db, root=root)
    state, = jobs.status(db, visit)
    assert state["state"] == "ready" and jobs.segments(db, visit, key, state["version"]) == [SEGMENT]


def test_a_record_confirmed_while_the_text_is_made_still_gets_its_text(queued, monkeypatch):
    db, _actor, _patient, root, visit, key = queued

    def confirmed_meanwhile(pcm, argv, deadline, current, **kwargs):
        confirm_record(db, visit)
        assert current(), "the confirmation is no change to the sound"
        return [SEGMENT]

    monkeypatch.setattr(engine, "transcribe", confirmed_meanwhile)
    jobs.run_one(db, root=root)
    state, = jobs.status(db, visit)
    assert state["state"] == "ready" and jobs.segments(db, visit, key, state["version"]) == [SEGMENT]


@pytest.mark.parametrize("change", ["revoked", "version", "disabled", "expired", "report", "refused"])
def test_change_before_publication(queued, monkeypatch, change):
    db, actor, patient, root, visit, key = queued

    def race(pcm, argv, deadline, current, **kwargs):
        assert current()
        if change == "revoked":
            revoke(db, actor, patient)
        elif change == "version":
            db.execute("UPDATE visit_audio SET version=version+1")
        elif change == "disabled":
            db.execute("UPDATE homecare_settings SET value_json='false' WHERE key=?", (jobs.ENABLED,))
        elif change == "expired":
            db.execute("UPDATE visit_audio SET delete_after=1")
        elif change == "report":
            monkeypatch.setattr(engine, "approved", lambda root: None)
        else:
            db.execute("INSERT INTO visit_audio_refusals VALUES(?,?,?,1)", (visit, patient, actor))
        assert not current()
        return [SEGMENT]

    monkeypatch.setattr(engine, "transcribe", race)
    jobs.run_one(db, root=root)
    assert jobs.status(db, visit)[0]["message"] == "文字にできませんでした。訪問メモを入力できます"
    assert not db.execute("SELECT 1 FROM visit_transcript_segments").fetchone()


def test_orphan_retry_and_single_worker(queued, monkeypatch):
    db, _, _, root, visit, key = queued
    db.execute("UPDATE visit_transcripts SET state='running'")
    jobs.run_one(db, root=root)
    assert jobs.status(db, visit)[0]["state"] == "failed"
    assert jobs.enqueue(db, key, root=root)
    assert not jobs.enqueue(db, key, root=root)

    def concurrent(*args, **kwargs):
        jobs.run_one(db, root=root)
        assert jobs.status(db, visit)[0]["state"] == "running"
        return [SEGMENT]

    monkeypatch.setattr(engine, "transcribe", concurrent)
    jobs.run_one(db, root=root)
    assert jobs.status(db, visit)[0]["state"] == "ready"


def test_no_approval_before_launch(queued, monkeypatch):
    db, _, _, root, visit, key = queued
    monkeypatch.setattr(engine, "approved", lambda root: None)
    monkeypatch.setattr(engine, "command", lambda *a: pytest.fail("unexpected launch"))
    jobs.run_one(db, root=root)
    assert jobs.status(db, visit)[0]["state"] == "failed"
    assert not jobs.enqueue(db, key, root=root)


def test_missing_sandbox_and_silence(tmp_path, monkeypatch):
    monkeypatch.setattr(engine, "SANDBOX", str(tmp_path / "missing"))
    with pytest.raises(ValueError):
        engine.command(tmp_path, MANIFEST)
    monkeypatch.setattr(engine.subprocess, "Popen", lambda *a, **kw: pytest.fail("unexpected launch"))
    assert engine.transcribe(bytes(32000), [], time.monotonic() + 5, lambda: True, launch_guard=nullcontext) == []


@pytest.mark.parametrize("bad", [[], [dict(SEGMENT, text=" ")], [dict(SEGMENT, start_sample=-1)],
                                  [dict(SEGMENT, end_sample=16001)], [dict(SEGMENT, n=True)],
                                  [dict(SEGMENT, start_sample=1001)], [SEGMENT, dict(SEGMENT, n=1)],
                                  [dict(SEGMENT, speaker="本人")]])
def test_invalid_segments(bad):
    with pytest.raises(ValueError):
        engine.validate(bad, 16000)


def test_bounded_child(monkeypatch):
    incoming, writer = os.pipe()
    reader, outgoing = os.pipe()
    child = SimpleNamespace(stdin=os.fdopen(writer, "wb", buffering=0), stdout=os.fdopen(reader, "rb", buffering=0),
                            stderr=None, pid=123, returncode=None, poll=lambda: None, wait=lambda timeout: None)
    killed = []
    monkeypatch.setattr(engine.subprocess, "Popen", lambda *a, **kw: child)
    monkeypatch.setattr(engine.os, "killpg", lambda pid, sig: killed.append(pid))
    monkeypatch.setattr(engine, "OUTPUT_LIMIT", 4)
    try:
        os.write(outgoing, b"12345")
        with pytest.raises(ValueError):
            engine.transcribe(b"12", ["stub"], time.monotonic() + 5, lambda: True, launch_guard=nullcontext)
        assert killed == [123]
        assert child.stdin.closed and child.stdout.closed
    finally:
        os.close(incoming)
        os.close(outgoing)


@pytest.mark.parametrize("cancel", [True, False])
def test_deadline_and_cancel(monkeypatch, cancel):
    incoming, writer = os.pipe()
    reader, outgoing = os.pipe()
    waits = []
    child = SimpleNamespace(stdin=os.fdopen(writer, "wb", buffering=0), stdout=os.fdopen(reader, "rb", buffering=0),
                            stderr=None, pid=123, returncode=None, wait=lambda timeout: waits.append(timeout))
    killed = []
    monkeypatch.setattr(engine.subprocess, "Popen", lambda *a, **kw: child)
    monkeypatch.setattr(engine.os, "killpg", lambda pid, sig: killed.append(pid))
    checks = iter([True, True, not cancel])
    clock = iter([0, 0, 0 if cancel else 6])
    monkeypatch.setattr(engine, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    try:
        with pytest.raises(TimeoutError):
            engine.transcribe(b"12", ["stub"], 5, lambda: next(checks), launch_guard=nullcontext)
    finally:
        os.close(incoming)
        os.close(outgoing)
    assert killed == [123]
    assert waits == [3] and child.stdin.closed and child.stdout.closed


def test_installed_report_requires_receipt_and_matching_model(tmp_path, monkeypatch):
    folder = tmp_path / "data/homecare_transcription"
    folder.mkdir(parents=True)
    report = tmp_path / "data/homecare_inference" / (engine.CODE + ".json")
    report.parent.mkdir()
    criteria = tmp_path / "criteria.json"
    monkeypatch.setattr(contract, "CRITERIA", criteria)

    def put(path, value):
        path.write_text(json.dumps(value))
        path.chmod(0o600)

    put(folder / "manifest.json", MANIFEST)
    level = dict(corpus=contract.VISIT_SCRIPT, cases=80, maximum=dict.fromkeys(contract.METRICS, 0))
    put(criteria, {engine.CODE: level})
    record = dict(purpose=engine.CODE, destination="local", approval="owner_manual", cases=80, seconds=10,
                  metrics=level["maximum"], model=payload_hash(MANIFEST), contract=engine.Protocol.digest(),
                  engine_sha256=MANIFEST["engine"], model_sha256=MANIFEST["model"],
                  pcm_sha256=payload_hash("合成音声"), result_sha256=payload_hash("合成結果"),
                  corpus=level["corpus"], criteria=payload_hash(level))
    put(report, record)
    assert engine.approved(tmp_path) is None
    digest = payload_hash(record)
    receipt = report.parent / "receipts" / (digest + ".json")
    receipt.parent.mkdir()
    put(receipt, dict(report=digest, reason=payload_hash("合成"), at=1))
    assert engine.approved(tmp_path) == MANIFEST
    put(folder / "manifest.json", dict(MANIFEST, model="c" * 64))
    assert engine.approved(tmp_path) is None


@pytest.mark.parametrize("other_state", ["queued", "running", "failed", "unprocessed"])
def test_partial_visit_separates_gap_from_transcription_state(queued, other_state):
    db, actor, _, root, visit, key = queued
    with pytest.raises(ValueError, match="not_found"):
        conversation.collect(db, {"id": visit})
    jobs.run_one(db, root=root)
    db.execute("UPDATE visit_audio SET has_gap=1 WHERE audio_id=?", (key,))
    other = recorded(db, actor, visit, now=time.time())
    if other_state == "unprocessed":
        db.execute("DELETE FROM visit_transcripts WHERE audio_id=?", (other,))
    else:
        db.execute("UPDATE visit_transcripts SET state=? WHERE audio_id=?", (other_state, other))
    material, _ = conversation.collect(db, {"id": visit})
    part, = conversation.PURPOSE.split(material)
    prompt = conversation.PURPOSE.prompt_text(part)
    assert "audio_id" not in prompt and "issues" not in prompt
    ref = dict(turn=0, start=0, end=len(SEGMENT["text"]), quote=SEGMENT["text"])
    value = conversation.accept(part, {"fields": [{"field": "leftover", "text": "合成薬AAが2錠", "refs": [ref]}]})
    merged = conversation.PURPOSE.merge([value])
    assert merged["incomplete"] and merged["fields"][0]["refs"][0]["audio_id"] == key
    times = dict(db.execute("SELECT audio_id,created_at FROM visit_audio"))
    assert merged["issues"] == [
        dict(audio_id=key, created_at=times[key], state="gap", start_sample=16000, end_sample=None),
        dict(audio_id=other, created_at=times[other], state=other_state, start_sample=0, end_sample=16000)]

def test_conversation_binds_current_prescription_and_previous_record(queued, monkeypatch):
    from rx_testkit import historical
    import pharmacy_records_reports as reports
    import homecare_store

    db, actor, patient, root, visit, key = queued
    jobs.run_one(db, root=root)
    before, prior = conversation.collect(db, {"id": visit})
    assert not json.loads(before["drugs"]) and not before["background"]
    day = visits.site_today()
    historical(db, {"patient_id": patient, "issued_on": day, "institution": "合成機関", "prescriber": "合成担当",
                    "lines": [{"drug_name": "合成薬AA錠5mg「架空」", "started_on": day, "days": 7},
                              {"drug_name": "合成薬BB", "days": 2}]}, actor=actor)
    rx, bound = conversation.collect(db, {"id": visit})
    assert bound != prior and "合成薬aa" in json.loads(rx["drugs"])
    assert "合成薬BB" not in json.loads(rx["drugs"])
    earlier = visits.create(db, REGISTRY, {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit",
                                            "visit_date": day, "start_time": "07:00", "status": "planned"},
                            actor=actor)["visit_id"]
    with homecare_store.transaction(db):
        record = reports.create_tx(db, {"visit_id": earlier, "patient_id": patient, "points": "残薬を確かめる"},
                                   actor=actor)
        db.execute("UPDATE pharmacy_visit_records SET status='confirmed' WHERE record_id=?", (record["record_id"],))
    final, revision = conversation.collect(db, {"id": visit})
    assert revision != bound and final["background"] == "残薬を確かめる"
    version = json.loads(final["turns"])[0]["version"]
    params = dict(patient=str(patient), visit=str(visit), audio=str(key), version=str(version))
    session = {"auth_method": "session", "staff_id": actor}

    def read(context=session, **changes):
        return homecare_api.read(db, "pharmacy/conversation-marks", params | changes, registry=REGISTRY, allowed={11},
                                 actor_context=context)

    with pytest.raises(ValueError, match="auth_required"):
        read({"staff_id": actor})

    marks = read()["marks"]["0"]
    assert [(m["kind"], m["match"]) for m in marks] == [("drug", True), ("number", False)]
    for wrong in ({"version": str(version + 1)}, {"patient": str(patient + 1)}, {"audio": str(key + 1)}):
        with pytest.raises(ValueError):
            read(**wrong)
    monkeypatch.setattr(conversation.audio, "restored", lambda db: True)
    with pytest.raises(ValueError, match="not_found"):
        conversation.collect(db, {"id": visit})


@pytest.fixture
def installed(tmp_path, monkeypatch):
    """A synthetic engine and model where command() looks for them, on any platform: the sandbox is an executable
    file of the test's own, and the platform reads as macOS."""
    sandbox = tmp_path / "sandbox-exec"
    sandbox.write_bytes(b"#!/bin/sh\n")
    sandbox.chmod(0o755)
    monkeypatch.setattr(engine, "SANDBOX", str(sandbox))
    monkeypatch.setattr(engine.sys, "platform", "darwin")
    folder = tmp_path / "data/homecare_transcription"
    folder.mkdir(parents=True)
    folder.chmod(0o700)
    manifest = {}
    for name in ("engine", "model"):
        (folder / name).write_bytes(f"合成の{name}".encode())
        (folder / name).chmod(0o600)
        manifest[name] = hashlib.sha256((folder / name).read_bytes()).hexdigest()
    return tmp_path, folder.resolve(), manifest


def test_the_engine_runs_only_inside_a_sandbox_that_denies_everything_else(installed):
    root, folder, manifest = installed
    argv = engine.command(root, manifest)
    assert argv[0] == engine.SANDBOX and argv[1] == "-p" and argv[3:] == [str(folder / "engine"), str(folder / "model")]
    assert argv[2].startswith("(version 1)(deny default)(deny network*)")
    assert f'(allow process-exec (literal "{folder / "engine"}"))' in argv[2]


@pytest.mark.parametrize("name", ["engine", "model"])
def test_an_engine_or_model_whose_hash_is_not_the_approved_one_is_refused(installed, name):
    root, _folder, manifest = installed
    with pytest.raises(ValueError, match="invalid_fields"):
        engine.command(root, {**manifest, name: "0" * 64})


@pytest.mark.parametrize("loose", ["folder", "engine", "model"])
def test_loose_permissions_are_refused(installed, loose):
    root, folder, manifest = installed
    if loose == "folder":
        folder.chmod(0o750)
    else:
        (folder / loose).chmod(0o620)
    with pytest.raises(ValueError, match="invalid_fields"):
        engine.command(root, manifest)


def test_links_are_refused(installed, tmp_path):
    root, folder, manifest = installed
    # A link in place of the model is never followed (opened with O_NOFOLLOW).
    real = tmp_path / "real-model"
    os.replace(folder / "model", real)
    os.symlink(real, folder / "model")
    with pytest.raises(OSError):
        engine.command(root, manifest)
    # A link in place of the folder is refused too.
    other = tmp_path / "other"
    other.mkdir()
    linked = other / "data"
    linked.mkdir()
    linked.chmod(0o700)
    os.symlink(folder, linked / "homecare_transcription")
    with pytest.raises(ValueError, match="invalid_fields"):
        engine.command(other, manifest)


def test_no_sandbox_or_another_platform_never_runs_the_engine(installed, monkeypatch):
    root, _folder, manifest = installed
    monkeypatch.setattr(engine.sys, "platform", "linux")
    with pytest.raises(ValueError, match="invalid_fields"):
        engine.command(root, manifest)


def worker_on(db_path, monkeypatch):
    """A worker for the ledger at ``db_path``, taken as the site's own; its run is a stub that counts."""
    monkeypatch.setattr(jobs.store, "default_path", lambda root: db_path)
    runs, release = [], threading.Event()

    def run_one(db, **kwargs):
        runs.append(1)
        release.wait(5)
    monkeypatch.setattr(jobs, "run_one", run_one)
    return jobs.Worker(db_path, REGISTRY), runs, release


def test_the_worker_starts_nothing_without_a_queued_text(world, monkeypatch):
    db, _actor, _patient, root = world
    worker, runs, release = worker_on(root / "homecare.db", monkeypatch)
    worker.tick(db)
    assert worker.thread is None and runs == []


def test_the_worker_runs_one_queued_text_at_a_time(queued, monkeypatch):
    db, _actor, _patient, root, _visit, _key = queued
    worker, runs, release = worker_on(root / "homecare.db", monkeypatch)
    try:
        worker.tick(db)
        first = worker.thread
        assert first is not None
        for _ in range(250):
            if runs:
                break
            time.sleep(0.02)
        worker.tick(db)  # still running: no second run
        assert worker.thread is first and runs == [1]
    finally:
        release.set()
        worker.close()
    assert runs == [1] and not first.is_alive()

"""停止済み訪問録音の v2 構成固定ジョブと分離・認識失敗分離パイプラインの網羅試験（#1674）。"""
from __future__ import annotations

import base64
from contextlib import contextmanager, nullcontext
import hashlib
import json
from pathlib import Path
import threading
from types import SimpleNamespace

import pytest

import homecare_api
import homecare_audio as audio
import homecare_audio_approval as approval
import homecare_audio_diarization_store as diarization
import homecare_audio_isolation as isolation
import homecare_audio_locks as locks
import homecare_audio_pipeline as pipeline
import homecare_audio_registry as reg
import homecare_audio_retention as retention
from visit_audio_testkit import synthetic_engine
import homecare_catalog
import homecare_inference_contract as contract
import homecare_links as links
import homecare_meetings as meetings
import homecare_records as records
import homecare_store as store
import homecare_transcription as transcription
import homecare_visits as visits
from homecare_store import transaction
from mcs_util import payload_hash

REGISTRY = homecare_catalog.registry(["pharmacy"])
DAY = 86400
TAG = "b" * 32
NOW_BASE = 1_750_000_000.0
_ENQUEUE = transcription.enqueue  # env は受付を止めるので、本物を先に控える。
_READY = transcription.ready


def _session(actor: int) -> dict:
    return {"staff_id": actor, "resident": True, "auth_method": "session", "session_tag": TAG}


def _set_flag(db, key: str, value: bool, actor: int) -> None:
    raw = "true" if value else "false"
    if db.execute("SELECT 1 FROM homecare_settings WHERE key=?", (key,)).fetchone():
        db.execute(
            "UPDATE homecare_settings SET value_json=?,version=version+1,updated_by=?,updated_at=? WHERE key=?",
            (raw, actor, NOW_BASE, key),
        )
    else:
        db.execute(
            "INSERT INTO homecare_settings(key,module,value_json,updated_by,updated_at,created_at) "
            "VALUES(?,'core',?,?,1,1)",
            (key, raw, actor),
        )


def _write_artifact(path: Path, data: bytes, mode: int = 0o400) -> dict:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    path.write_bytes(data)
    path.chmod(mode)
    return {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def _make_candidate_entry(
    root: Path,
    *,
    entry_id: str,
    generation_id: str,
    diarizer_method: str,
    quantization: str = "q4",
    aligner_method: str = "mlx_aligner",
    weights_bytes: bytes = b"synth-asr-weights",
    dict_bytes: bytes = b"synth-align-dict",
    diar_bytes: bytes = b"synth-diar-weights",
) -> tuple[dict, str]:
    gen_dir = root / reg.V2_GENERATIONS_REL / generation_id
    gen_dir.mkdir(parents=True, exist_ok=True)
    gen_dir.chmod(0o700)

    artifacts = [synthetic_engine(gen_dir)]
    w = _write_artifact(gen_dir / "asr/weights.bin", weights_bytes)
    artifacts.append({"role": "asr_weights", "relpath": "asr/weights.bin", **w})
    if aligner_method != "none":
        aw = _write_artifact(gen_dir / "aligner/weights.bin", b"synth-align-weights")
        artifacts.append({"role": "aligner_weights", "relpath": "aligner/weights.bin", **aw})
        d = _write_artifact(gen_dir / "aligner/dict.txt", dict_bytes)
        artifacts.append({"role": "aligner_dictionary", "relpath": "aligner/dict.txt", **d})
    if diarizer_method != "none":
        dm = _write_artifact(gen_dir / "diarizer/model.bin", diar_bytes)
        artifacts.append({"role": "diarizer_weights", "relpath": "diarizer/model.bin", **dm})

    entry = {
        "entry_id": entry_id,
        "display_name": f"合成候補-{entry_id}",
        "acquired_at": int(NOW_BASE),
        "generation_id": generation_id,
        "asr": {
            "method": "mlx_whisper",
            "runtime_version": "1.0.0",
            "quantization": quantization,
            "segmentation": {"window_sec": 30},
            "thresholds": {"no_speech": 0.6},
        },
        "aligner": (
            {"method": "none"}
            if aligner_method == "none"
            else {
                "method": aligner_method,
                "runtime_version": "1.0.0",
                "dictionary": "ja-medical-v1",
                "thresholds": {"min_conf": 0.5},
            }
        ),
        "diarizer": (
            {"method": "none"}
            if diarizer_method == "none"
            else {
                "method": diarizer_method,
                "runtime_version": "3.1.0",
                "thresholds": {"min_speakers": 1, "max_speakers": 4},
            }
        ),
        "merge_rule": {"rule": "overlap_weighted" if diarizer_method != "none" else "asr_only", "version": "1.0"},
        "device_policy": "metal",
        "artifacts": artifacts,
    }
    if diarizer_method == "pyannote_local":
        entry["license_terms"] = {"required": True, "acknowledged": True, "terms_id": "synth-terms-v1"}

    asr_n, _ = reg._normalize_asr(entry["asr"])
    al_n, _ = reg._normalize_aligner(entry["aligner"])
    di_n, _ = reg._normalize_diarizer(entry["diarizer"])
    mr_n, _ = reg._normalize_merge_rule(entry["merge_rule"])
    arts_n, _ = reg._normalize_artifacts(entry["artifacts"])
    digest = reg.compute_config_digest(
        asr=asr_n,
        aligner=al_n,
        diarizer=di_n,
        merge_rule=mr_n,
        device_policy=entry["device_policy"],
        artifacts=arts_n,
    )
    return entry, digest


def _write_registry(root: Path, entries: list[dict]) -> Path:
    path = root / reg.V2_REGISTRY_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    path.write_text(json.dumps({"version": 2, "candidates": entries}, ensure_ascii=False), encoding="utf-8")
    path.chmod(0o600)
    return path


def _write_criteria(root: Path, *, max_age_days: int = 30) -> tuple[Path, dict]:
    level = {
        "corpus": contract.VISIT_SCRIPT,
        "cases": 80,
        "maximum": dict.fromkeys(contract.METRICS, 0.05),
        "scoring_version": "v2.0",
        "max_age_days": max_age_days,
    }
    path = root / "criteria_v2.json"
    path.write_text(json.dumps({approval.CODE_V2: level}, ensure_ascii=False), encoding="utf-8")
    path.chmod(0o600)
    return path, level


def _approve_config(
    root: Path,
    criteria_path: Path,
    level: dict,
    *,
    config_digest: str,
    diarizer_mode: str,
    activate: bool,
    now: float = NOW_BASE,
) -> approval.ApprovalRecord:
    report = approval.build_v2_report(
        config_digest=config_digest,
        diarizer_mode=diarizer_mode,
        corpus=contract.VISIT_SCRIPT,
        criteria_level=level,
        cases=80,
        metrics=dict.fromkeys(contract.METRICS, 0.01),
        seconds=10.0,
        audio_pcm_sha256=payload_hash(f"pcm-{config_digest}"),
        reference_sha256=payload_hash("ref-v2"),
        scoring_version="v2.0",
        run_conditions_sha256=payload_hash({"os": "15.0", "arch": "arm64"}),
        output_sha256=payload_hash(f"out-{config_digest}"),
        diagnostic_only=False,
        approval="manual",
    )
    return approval.accept_v2_approval(
        root,
        report,
        confirm_human=True,
        reason="合成検証の承認",
        criteria_path=criteria_path,
        expected_config_digest=config_digest,
        expected_diarizer_mode=diarizer_mode,
        activate=activate,
        now=now,
    )


def _switch_active_pointer(root: Path, rec: approval.ApprovalRecord, *, now: float = NOW_BASE + 10) -> None:
    pointer = {
        "contract": approval.CODE_V2,
        "config_digest": rec.config_digest,
        "diarizer_mode": rec.diarizer_mode,
        "report_digest": rec.report_digest,
        "receipt_digest": rec.receipt_digest,
        "activated_at": int(now),
    }
    approval._write_active_pointer(root / approval.ACTIVE_POINTER_REL, pointer)


def _new_visit(db, actor: int, patient: int) -> int:
    return visits.create(
        db,
        REGISTRY,
        {
            "patient_id": patient,
            "staff_id": actor,
            "kind": "pharmacy.home_visit",
            "visit_date": visits.site_today(),
            "start_time": "09:00",
            "status": "planned",
        },
        actor=actor,
    )["visit_id"]


def _record_audio(
    db,
    actor: int,
    visit_id: int,
    *,
    now: float = NOW_BASE,
    pcm_byte: bytes = b"\x05",
    stop_reason: str | None = "stopped",
    seconds: int = 2,
) -> int:
    ctx = _session(actor)
    shown = audio.status(db, visit_id, actor_context=ctx, now=now)
    with transaction(db):
        seg = audio.start_tx(
            db,
            visit_id,
            actor=actor,
            actor_context=ctx,
            expected_version=shown["visit_version"],
            consent_id=shown["consent_id"],
            now=now,
        )
        for seq in range(seconds):
            audio.piece_tx(
                db,
                visit_id,
                seg["audio_id"],
                seq,
                base64.b64encode(pcm_byte * 32000).decode(),
                actor=actor,
                actor_context=ctx,
                now=now + seq + 1,
            )
        if stop_reason is not None:
            audio.stop_tx(
                db,
                visit_id,
                seg["audio_id"],
                seconds - 1,
                actor=actor, actor_context=ctx,
                reason=stop_reason,
                now=now + seconds,
            )
    return int(seg["audio_id"])


def _grant_diarization_consent(db, actor: int, patient: int, *, expected_version: int = 0) -> dict:
    with transaction(db):
        row, _ = diarization.record_tx(
            db,
            patient,
            {
                "explained_on": visits.site_today(),
                "explanation_version": "v1",
                "recipient": "self",
                "decision": "agreed",
            },
            expected_version=expected_version,
            actor=actor,
        )
    return row


def _revoke_diarization_consent(db, actor: int, patient: int, *, expected_version: int = 1) -> dict:
    with transaction(db):
        row, _ = diarization.revoke_tx(
            db,
            patient,
            revoked_on=visits.site_today(),
            expected_version=expected_version,
            actor=actor,
        )
    return row


def _revoke_recording_consent(db, actor: int, patient: int, *, expected_version: int = 1) -> None:
    homecare_api.write(
        db,
        "audio-consent.revoke",
        {
            "actor": actor,
            "patient": patient,
            "expected_version": expected_version,
            "revoked_on": visits.site_today(),
        },
        registry=REGISTRY,
        allowed=None,
    )


def _standard_stage_runner(order_log: list[str] | None = None, *, config_log: list[str] | None = None):
    def runner(stage: str, ctx: pipeline.StageContext) -> pipeline.StageOutput:
        if order_log is not None:
            order_log.append(stage)
        if config_log is not None:
            config_log.append(ctx.config_digest)
        # チャンク読取り経由で非ゼロデータへ到達できることを確かめる。
        first = ctx.read_samples(0, min(160, ctx.total_samples))
        assert len(first) == min(160, ctx.total_samples) * 2
        if stage == "diarize":
            return pipeline.StageOutput(
                rows=[
                    {"speaker_label": "SPEAKER_00", "start_sample": 0, "end_sample": 16000, "confidence": 0.9},
                    {"speaker_label": "SPEAKER_01", "start_sample": 16000, "end_sample": 32000, "confidence": 0.85},
                ],
                released=True,
            )
        if stage == "asr":
            return pipeline.StageOutput(
                rows=[
                    {"n": 0, "start_sample": 0, "end_sample": 16000, "text": "合成の発言その1"},
                    {"n": 1, "start_sample": 16000, "end_sample": 32000, "text": "合成の発言その2"},
                ],
                released=True,
            )
        if stage == "align":
            return pipeline.StageOutput(
                rows=[
                    {
                        "word_index": 0, "segment_n": 0, "char_start": 0, "char_end": 8,
                        "start_sample": 0, "end_sample": 16000, "status": "aligned",
                    },
                    {
                        "word_index": 1, "segment_n": 1, "char_start": 0, "char_end": 8,
                        "start_sample": 16000, "end_sample": 32000, "status": "aligned",
                    },
                ],
                released=True,
            )
        raise AssertionError(f"unexpected stage: {stage}")

    return runner


@pytest.fixture
def env(db, tmp_path, monkeypatch):
    import llm_operation

    monkeypatch.setattr(transcription, "ready", lambda *a, **kw: True)
    monkeypatch.setattr(transcription, "enqueue", lambda *a, **kw: False)
    monkeypatch.setattr(reg._platform, "machine", lambda: "arm64")
    monkeypatch.setattr(reg._platform, "mac_ver", lambda: ("15.0", ("", "", ""), ""))
    monkeypatch.setattr(
        locks,
        "observe_resources",
        lambda **_kw: locks.ResourceSnapshot(
            pressure=1,
            headroom_bytes=4 * 1024**3,
            swap_bytes=64 * 1024**2,
            observed_at=1.0,
        ),
    )
    monkeypatch.setattr(llm_operation, "ROOT", tmp_path / ".mcs-llm-switch")
    monkeypatch.delenv("MCS_LLM_ADMISSION", raising=False)

    root = tmp_path / "site_root"
    root.mkdir()
    criteria_path, level = _write_criteria(root)

    entry_diar, digest_diar = _make_candidate_entry(
        root, entry_id="diar-a", generation_id="g-diar-a", diarizer_method="pyannote_local",
        weights_bytes=b"asr-weights-a", diar_bytes=b"diar-weights-a",
    )
    entry_diar_b, digest_diar_b = _make_candidate_entry(
        root, entry_id="diar-b", generation_id="g-diar-b", diarizer_method="pyannote_local",
        quantization="fp16", weights_bytes=b"asr-weights-b", diar_bytes=b"diar-weights-b",
    )
    entry_none, digest_none = _make_candidate_entry(
        root, entry_id="none-a", generation_id="g-none-a", diarizer_method="none",
        weights_bytes=b"asr-weights-a",
    )

    rec_diar = _approve_config(
        root, criteria_path, level,
        config_digest=digest_diar, diarizer_mode="pyannote_local", activate=True,
    )
    rec_diar_b = _approve_config(
        root, criteria_path, level,
        config_digest=digest_diar_b, diarizer_mode="pyannote_local", activate=False,
    )
    rec_none = _approve_config(
        root, criteria_path, level,
        config_digest=digest_none, diarizer_mode="none", activate=False,
    )
    _write_registry(root, [entry_diar, entry_diar_b, entry_none])

    actor = records.create(
        db, "staff", {"name": "合成 職員", "qualifications": ["pharmacy.pharmacist"]},
        actor=None, registry=REGISTRY,
    )["staff_id"]
    patient = records.create(
        db, "patient", {"name": "合成 太郎", "phone": "0"},
        actor=actor, registry=REGISTRY,
    )["patient_id"]
    links.link(db, patient, 11, actor=actor)
    _set_flag(db, audio.ENABLED_KEY, True, actor)
    _set_flag(db, pipeline.ENABLED, True, actor)
    _set_flag(db, diarization.DIARIZATION_ENABLED_KEY, True, actor)

    homecare_api.write(
        db,
        "audio-consent.record",
        {
            "actor": actor,
            "patient": patient,
            "expected_version": 0,
            "values": {"explained_on": visits.site_today(), "recipient": "self", "recording": "agreed"},
        },
        registry=REGISTRY,
        allowed=None,
    )
    diar_consent = _grant_diarization_consent(db, actor, patient, expected_version=0)

    return {
        "db": db,
        "actor": actor,
        "patient": patient,
        "root": root,
        "criteria_path": criteria_path,
        "level": level,
        "digest_diar": digest_diar,
        "digest_diar_b": digest_diar_b,
        "digest_none": digest_none,
        "rec_diar": rec_diar,
        "rec_diar_b": rec_diar_b,
        "rec_none": rec_none,
        "diar_consent": diar_consent,
        "entries": [entry_diar, entry_diar_b, entry_none],
    }


def test_strict_stage_order_atomic_save_and_privacy(env):
    db, actor, patient, root = env["db"], env["actor"], env["patient"], env["root"]
    visit_id = _new_visit(db, actor, patient)
    audio_id = _record_audio(db, actor, visit_id, stop_reason="interrupted")

    assert pipeline.enqueue_v2(db, audio_id, root=root, now=NOW_BASE + 5, criteria_path=env["criteria_path"]) is True
    # 二重再送は拒否される。
    assert pipeline.enqueue_v2(db, audio_id, root=root, now=NOW_BASE + 6, criteria_path=env["criteria_path"]) is False

    status_before = pipeline.job_status_for_visit(db, visit_id)
    assert status_before == [{
        "audio_id": audio_id,
        "stage": "queued",
        "diarization_state": "not_run",
        "attempt": 1,
        "deferred_reason": None,
        "next_attempt_at": None,
        "has_gap": True,
    }]

    order: list[str] = []
    job = pipeline.claim_next_v2(db, root=root, now=NOW_BASE + 10, criteria_path=env["criteria_path"])
    assert job is not None and job["audio_id"] == audio_id and job["has_gap"] == 1
    assert job["diarization_consent_id"] == env["diar_consent"]["diarization_consent_id"]
    assert job["fallback_none_config_digest"] == env["digest_none"]

    result = pipeline.run_job_v2(
        db,
        job,
        root=root,
        stage_runner=_standard_stage_runner(order),
        now_fn=lambda: NOW_BASE + 12,
        criteria_path=env["criteria_path"],
    )
    assert result["status"] == "ready"
    assert result["diarization_state"] == "ready"
    assert order == ["diarize", "asr", "align"]

    t_row = db.execute("SELECT state,segment_count,version FROM visit_transcripts WHERE audio_id=?", (audio_id,)).fetchone()
    assert (t_row["state"], t_row["segment_count"]) == ("ready", 2)
    segs = transcription.segments(db, visit_id, audio_id, t_row["version"])
    assert [s["n"] for s in segs] == [0, 1]

    vis = diarization.visible_spans(db, audio_id, t_row["version"], now=NOW_BASE + 15)
    assert vis["visible"] is True and vis["state"] == "ready"
    assert [s["speaker_label"] for s in vis["spans"]] == ["S1", "S2"]

    status_after = pipeline.job_status_for_visit(db, visit_id)
    assert status_after == [{
        "audio_id": audio_id,
        "stage": "done",
        "diarization_state": "ready",
        "attempt": 1,
        "deferred_reason": None,
        "next_attempt_at": None,
        "has_gap": True,
    }]

    # 監査・進捗に会話本文・患者名・ファイルパス・storage_key を一切残さない。
    storage_key = db.execute("SELECT storage_key FROM visit_audio WHERE audio_id=?", (audio_id,)).fetchone()[0]
    for (after_json,) in db.execute("SELECT after_json FROM audit_events WHERE kind='transcription.state'"):
        assert "合成の発言" not in after_json
        assert "合成 太郎" not in after_json
        assert storage_key not in after_json
        assert str(root) not in after_json


def test_recording_in_progress_cannot_be_enqueued(env):
    db, actor, patient, root = env["db"], env["actor"], env["patient"], env["root"]
    visit_id = _new_visit(db, actor, patient)
    live_audio_id = _record_audio(db, actor, visit_id, stop_reason=None)
    assert pipeline.enqueue_v2(db, live_audio_id, root=root, now=NOW_BASE + 5, criteria_path=env["criteria_path"]) is False
    assert pipeline.job_status_for_visit(db, visit_id) == []


def test_simultaneous_tick_prevents_concurrent_processing(env):
    db, actor, patient, root = env["db"], env["actor"], env["patient"], env["root"]
    visit_id = _new_visit(db, actor, patient)
    audio_id = _record_audio(db, actor, visit_id)
    assert pipeline.enqueue_v2(db, audio_id, root=root, now=NOW_BASE + 5, criteria_path=env["criteria_path"]) is True

    entered = threading.Event()
    release = threading.Event()
    calls: list[str] = []
    base_runner = _standard_stage_runner(calls)

    def blocking_runner(stage: str, ctx: pipeline.StageContext) -> pipeline.StageOutput:
        if stage == "diarize":
            entered.set()
            assert release.wait(5)
        return base_runner(stage, ctx)

    second_result: list[object] = []

    db_path = db.execute("PRAGMA database_list").fetchone()["file"]

    def worker_one():
        t_db = store.connect(db_path, REGISTRY.modules, migrate=False)
        try:
            pipeline.run_one_v2(
                t_db,
                root=root,
                stage_runner=blocking_runner,
                now_fn=lambda: NOW_BASE + 10,
                criteria_path=env["criteria_path"],
            )
        finally:
            t_db.close()

    t1 = threading.Thread(target=worker_one)
    t1.start()
    assert entered.wait(5)
    # 同時 tick は台帳ロックで即座に戻り、同一録音を二重処理しない。
    second_result.append(
        pipeline.run_one_v2(
            db,
            root=root,
            stage_runner=_standard_stage_runner(),
            now_fn=lambda: NOW_BASE + 11,
            criteria_path=env["criteria_path"],
        )
    )
    release.set()
    t1.join(timeout=5)
    assert not t1.is_alive()
    assert second_result == [None]
    assert calls == ["diarize", "asr", "align"]


def test_orphan_running_recovered_safely_and_next_job_claimed(env):
    db, actor, patient, root = env["db"], env["actor"], env["patient"], env["root"]
    visit_id = _new_visit(db, actor, patient)
    a1 = _record_audio(db, actor, visit_id, now=NOW_BASE)
    a2 = _record_audio(db, actor, visit_id, now=NOW_BASE + 20)
    assert pipeline.enqueue_v2(db, a1, root=root, now=NOW_BASE + 25, criteria_path=env["criteria_path"]) is True
    assert pipeline.enqueue_v2(db, a2, root=root, now=NOW_BASE + 26, criteria_path=env["criteria_path"]) is True

    # 1 件目を孤立 running 状態にする。
    db.execute("UPDATE visit_transcripts SET state='running' WHERE audio_id=?", (a1,))
    db.execute("UPDATE visit_transcript_jobs SET stage='asr' WHERE audio_id=?", (a1,))

    claimed = pipeline.claim_next_v2(db, root=root, now=NOW_BASE + 30, criteria_path=env["criteria_path"])
    assert claimed is not None and claimed["audio_id"] == a2
    a1_t = db.execute("SELECT state FROM visit_transcripts WHERE audio_id=?", (a1,)).fetchone()
    a1_j = db.execute("SELECT stage,failure_count FROM visit_transcript_jobs WHERE audio_id=?", (a1,)).fetchone()
    assert a1_t["state"] == "failed"
    assert (a1_j["stage"], a1_j["failure_count"]) == ("failed", 1)


def test_v2_waits_for_live_v1_then_recovers_its_orphan_and_runs(env):
    db, actor, root = env["db"], env["actor"], env["root"]
    visit = _new_visit(db, actor, env["patient"])
    old = _record_audio(db, actor, visit)
    new = _record_audio(db, actor, visit, now=NOW_BASE + 20)
    db.execute(
        "INSERT INTO visit_transcripts(audio_id,audio_version,model_digest,state,created_at,updated_at) "
        "SELECT audio_id,version,?,'running',created_at,updated_at FROM visit_audio WHERE audio_id=?",
        ("a" * 64, old),
    )
    opts = dict(root=root, criteria_path=env["criteria_path"])
    assert pipeline.enqueue_v2(db, new, now=NOW_BASE + 25, **opts)
    assert pipeline.has_runnable_v2(db, now=NOW_BASE + 30)

    def work():
        return pipeline.run_one_v2(db, **opts, stage_runner=_standard_stage_runner(), now_fn=lambda: NOW_BASE + 30)

    lock = audio.root_for(db).parent / "homecare_transcription.lock"
    with lock.open("a+b") as worker:
        import fcntl
        fcntl.flock(worker, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert work() is None
        assert db.execute("SELECT state FROM visit_transcripts WHERE audio_id=?", (old,)).fetchone()[0] == "running"
    assert work()["status"] == "ready"
    assert dict(db.execute("SELECT audio_id,state FROM visit_transcripts")) == {old: "failed", new: "ready"}
    assert db.execute("SELECT 1 FROM visit_transcript_jobs WHERE audio_id=?", (old,)).fetchone() is None


def test_config_switch_after_enqueue_keeps_pinned_config(env):
    db, actor, patient, root = env["db"], env["actor"], env["patient"], env["root"]
    visit_id = _new_visit(db, actor, patient)
    a1 = _record_audio(db, actor, visit_id, now=NOW_BASE)
    assert pipeline.enqueue_v2(db, a1, root=root, now=NOW_BASE + 5, criteria_path=env["criteria_path"]) is True

    # 現行承認を B へ切り替えた後、2 件目を受け付ける。
    _switch_active_pointer(root, env["rec_diar_b"], now=NOW_BASE + 10)
    a2 = _record_audio(db, actor, visit_id, now=NOW_BASE + 15)
    assert pipeline.enqueue_v2(db, a2, root=root, now=NOW_BASE + 20, criteria_path=env["criteria_path"]) is True

    # 先に受付済みの a1 は B へすり替わらず、固定された A で完了する。
    seen_a1: list[str] = []
    res1 = pipeline.run_one_v2(
        db, root=root, stage_runner=_standard_stage_runner(config_log=seen_a1),
        now_fn=lambda: NOW_BASE + 25, criteria_path=env["criteria_path"],
    )
    assert res1 is not None and res1["audio_id"] == a1 and res1["status"] == "ready"
    assert set(seen_a1) == {env["digest_diar"]}

    # 切替後に受け付けた a2 は B で実行される。
    seen_a2: list[str] = []
    res2 = pipeline.run_one_v2(
        db, root=root, stage_runner=_standard_stage_runner(config_log=seen_a2),
        now_fn=lambda: NOW_BASE + 30, criteria_path=env["criteria_path"],
    )
    assert res2 is not None and res2["audio_id"] == a2 and res2["status"] == "ready"
    assert set(seen_a2) == {env["digest_diar_b"]}


def test_expiry_and_approval_invalidation_reject_execution(env):
    db, actor, patient, root = env["db"], env["actor"], env["patient"], env["root"]
    visit_id = _new_visit(db, actor, patient)

    # 期限到達: claim 時に失敗化され起動しない。
    a_exp = _record_audio(db, actor, visit_id, now=NOW_BASE)
    assert pipeline.enqueue_v2(db, a_exp, root=root, now=NOW_BASE + 5, criteria_path=env["criteria_path"]) is True
    assert pipeline.claim_next_v2(
        db, root=root, now=NOW_BASE + 31 * DAY, criteria_path=env["criteria_path"],
    ) is None
    assert db.execute("SELECT state FROM visit_transcripts WHERE audio_id=?", (a_exp,)).fetchone()[0] == "failed"

    # 承認失効（criteria 変更 / 期限超過）: claim 時に失敗化され起動しない。
    a_inv = _record_audio(db, actor, visit_id, now=NOW_BASE + 10)
    assert pipeline.enqueue_v2(db, a_inv, root=root, now=NOW_BASE + 15, criteria_path=env["criteria_path"]) is True
    # 成果物ファイルを改ざんして実体照合を失効させる。
    weights = root / reg.V2_GENERATIONS_REL / "g-diar-a/asr/weights.bin"
    weights.chmod(0o600)
    weights.write_bytes(b"tampered-weights")
    weights.chmod(0o400)
    assert pipeline.claim_next_v2(
        db, root=root, now=NOW_BASE + 20, criteria_path=env["criteria_path"],
    ) is None
    assert db.execute("SELECT state FROM visit_transcripts WHERE audio_id=?", (a_inv,)).fetchone()[0] == "failed"


def test_stale_late_result_is_rejected_without_overwriting_newer_attempt(env):
    db, actor, patient, root = env["db"], env["actor"], env["patient"], env["root"]
    visit_id = _new_visit(db, actor, patient)
    audio_id = _record_audio(db, actor, visit_id)
    assert pipeline.enqueue_v2(db, audio_id, root=root, now=NOW_BASE + 5, criteria_path=env["criteria_path"]) is True
    stale_job = pipeline.claim_next_v2(db, root=root, now=NOW_BASE + 10, criteria_path=env["criteria_path"])
    assert stale_job is not None

    # 別試行へ進んだ状態を模倣（version / attempt を進める）。
    db.execute("UPDATE visit_transcripts SET version=version+1,state='failed' WHERE audio_id=?", (audio_id,))
    db.execute("UPDATE visit_transcript_jobs SET attempt=attempt+1,stage='failed' WHERE audio_id=?", (audio_id,))

    res = pipeline.run_job_v2(
        db,
        stale_job,
        root=root,
        stage_runner=_standard_stage_runner(),
        now_fn=lambda: NOW_BASE + 15,
        criteria_path=env["criteria_path"],
    )
    assert res["status"] == "stale"
    assert db.execute("SELECT state FROM visit_transcripts WHERE audio_id=?", (audio_id,)).fetchone()[0] == "failed"
    assert db.execute("SELECT count(*) FROM visit_transcript_segments WHERE audio_id=?", (audio_id,)).fetchone()[0] == 0


def test_resource_deferral_does_not_increment_failure_count_and_schedules_backoff(env):
    db, actor, patient, root = env["db"], env["actor"], env["patient"], env["root"]
    visit_id = _new_visit(db, actor, patient)
    audio_id = _record_audio(db, actor, visit_id)
    assert pipeline.enqueue_v2(db, audio_id, root=root, now=NOW_BASE + 5, criteria_path=env["criteria_path"]) is True

    @contextmanager
    def busy_host_lock():
        raise locks.AudioDeferred(locks.DEFER_LLM_BUSY, operation="audio_job")
        yield

    t0 = NOW_BASE + 10
    r1 = pipeline.run_one_v2(
        db,
        root=root,
        host_lock_ctx=busy_host_lock,
        now_fn=lambda: t0,
        criteria_path=env["criteria_path"],
    )
    assert r1 is not None and r1["status"] == "deferred"
    assert r1["reason"] == locks.DEFER_LLM_BUSY
    assert r1["defer_count"] == 1 and r1["failure_count"] == 0
    assert r1["next_attempt_at"] == pytest.approx(t0 + pipeline.DEFER_BASE_SECONDS)

    j_row = db.execute(
        "SELECT stage,defer_count,failure_count,deferred_reason,next_attempt_at "
        "FROM visit_transcript_jobs WHERE audio_id=?",
        (audio_id,),
    ).fetchone()
    assert j_row["stage"] == "deferred"
    assert j_row["defer_count"] == 1 and j_row["failure_count"] == 0
    assert j_row["deferred_reason"] == locks.DEFER_LLM_BUSY
    # 次回時刻より前には claim されない。
    assert pipeline.claim_next_v2(
        db, root=root, now=t0 + pipeline.DEFER_BASE_SECONDS - 1, criteria_path=env["criteria_path"],
    ) is None

    # 次回時刻到達後、再度資源待ちなら指数バックオフし、依然 failure_count == 0。
    t1 = t0 + pipeline.DEFER_BASE_SECONDS
    r2 = pipeline.run_one_v2(
        db,
        root=root,
        resource_checker=lambda: locks.DEFER_MEMORY,
        now_fn=lambda: t1,
        criteria_path=env["criteria_path"],
    )
    assert r2 is not None and r2["status"] == "deferred"
    assert r2["defer_count"] == 2 and r2["failure_count"] == 0
    assert r2["next_attempt_at"] == pytest.approx(t1 + pipeline.DEFER_BASE_SECONDS * 2)

    # 資源回復後に時刻到達すると通常完了する。
    t2 = t1 + pipeline.DEFER_BASE_SECONDS * 2
    r3 = pipeline.run_one_v2(
        db,
        root=root,
        stage_runner=_standard_stage_runner(),
        now_fn=lambda: t2,
        criteria_path=env["criteria_path"],
    )
    assert r3 is not None and r3["status"] == "ready"
    assert db.execute("SELECT failure_count FROM visit_transcript_jobs WHERE audio_id=?", (audio_id,)).fetchone()[0] == 0


def test_production_stages_stop_when_memory_runs_short_after_the_host_lock(env, monkeypatch):
    db, actor, patient, root = env["db"], env["actor"], env["patient"], env["root"]
    audio_id = _record_audio(db, actor, _new_visit(db, actor, patient))
    assert pipeline.enqueue_v2(db, audio_id, root=root, now=NOW_BASE + 5, criteria_path=env["criteria_path"]) is True
    order: list[str] = []
    standard = _standard_stage_runner(order)

    def production(_root, stage, ctx):
        output = standard(stage, ctx)
        # 最初の工程の間にメモリが逼迫した。
        monkeypatch.setattr(locks, "observe_resources", lambda **_kw: locks.ResourceSnapshot(
            pressure=4, headroom_bytes=4 * 1024**3, swap_bytes=64 * 1024**2, observed_at=2.0,
        ))
        return output

    monkeypatch.setattr(pipeline, "_default_stage_runner", production)
    result = pipeline.run_one_v2(
        db, root=root, host_lock_ctx=nullcontext, now_fn=lambda: NOW_BASE + 10, criteria_path=env["criteria_path"],
    )
    assert order == ["diarize"]
    assert (result["status"], result["reason"], result["failure_count"]) == ("deferred", locks.DEFER_MEMORY, 0)


def test_diarize_failure_with_approved_none_fallback_saves_text_only(env):
    db, actor, patient, root = env["db"], env["actor"], env["patient"], env["root"]
    visit_id = _new_visit(db, actor, patient)
    audio_id = _record_audio(db, actor, visit_id)
    assert pipeline.enqueue_v2(db, audio_id, root=root, now=NOW_BASE + 5, criteria_path=env["criteria_path"]) is True

    stages_seen: list[str] = []
    configs_seen: list[str] = []
    base = _standard_stage_runner()

    def failing_diarize(stage: str, ctx: pipeline.StageContext) -> pipeline.StageOutput:
        stages_seen.append(stage)
        configs_seen.append(ctx.config_digest)
        if stage == "diarize":
            raise isolation.AudioIsolationError("audio_stage_failed", stage="diarize")
        return base(stage, ctx)

    res = pipeline.run_one_v2(
        db, root=root, stage_runner=failing_diarize,
        now_fn=lambda: NOW_BASE + 10, criteria_path=env["criteria_path"],
    )
    assert res is not None and res["status"] == "ready"
    assert res["diarization_state"] == "failed"
    assert stages_seen == ["diarize", "asr", "align"]
    # diarize は元構成、フォールバック後の asr/align は独立承認済み none 構成で実行される。
    assert configs_seen == [env["digest_diar"], env["digest_none"], env["digest_none"]]
    assert db.execute("SELECT state,segment_count FROM visit_transcripts WHERE audio_id=?", (audio_id,)).fetchone()[:2] == ("ready", 2)
    assert db.execute("SELECT count(*) FROM visit_transcript_diarizations WHERE audio_id=?", (audio_id,)).fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM visit_transcript_speaker_spans WHERE audio_id=?", (audio_id,)).fetchone()[0] == 0
    assert pipeline.job_status_for_visit(db, visit_id)[0]["diarization_state"] == "failed"


def test_diarize_failure_without_approved_none_fallback_fails_entire_job(env):
    db, actor, patient, root = env["db"], env["actor"], env["patient"], env["root"]
    # 独立承認済み diarizer=none 構成の受領記録を削除し、フォールバック不可状態にする。
    none_receipt = root / approval.RECEIPTS_DIR_REL / f"{env['rec_none'].report_digest}.json"
    none_receipt.unlink()

    visit_id = _new_visit(db, actor, patient)
    audio_id = _record_audio(db, actor, visit_id)
    assert pipeline.enqueue_v2(db, audio_id, root=root, now=NOW_BASE + 5, criteria_path=env["criteria_path"]) is True
    assert db.execute(
        "SELECT fallback_none_config_digest FROM visit_transcript_jobs WHERE audio_id=?",
        (audio_id,),
    ).fetchone()[0] is None

    stages_seen: list[str] = []

    def failing_diarize(stage: str, ctx: pipeline.StageContext) -> pipeline.StageOutput:
        stages_seen.append(stage)
        if stage == "diarize":
            raise isolation.AudioIsolationError("audio_stage_failed", stage="diarize")
        raise AssertionError("asr must not run without approved none fallback")

    res = pipeline.run_one_v2(
        db, root=root, stage_runner=failing_diarize,
        now_fn=lambda: NOW_BASE + 10, criteria_path=env["criteria_path"],
    )
    assert res is not None and res["status"] == "failed"
    assert stages_seen == ["diarize"]
    assert db.execute("SELECT state FROM visit_transcripts WHERE audio_id=?", (audio_id,)).fetchone()[0] == "failed"
    assert db.execute("SELECT count(*) FROM visit_transcript_segments WHERE audio_id=?", (audio_id,)).fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM visit_transcript_diarizations WHERE audio_id=?", (audio_id,)).fetchone()[0] == 0


def test_asr_failure_and_nonzero_empty_vs_silence(env):
    db, actor, patient, root = env["db"], env["actor"], env["patient"], env["root"]
    visit_id = _new_visit(db, actor, patient)

    # 1. 認識失敗 -> 全体失敗・一時ディレクトリ片付け。
    a_asr_fail = _record_audio(db, actor, visit_id, now=NOW_BASE)
    assert pipeline.enqueue_v2(db, a_asr_fail, root=root, now=NOW_BASE + 5, criteria_path=env["criteria_path"]) is True
    created_tmp_dirs: list[Path] = []
    base = _standard_stage_runner()

    def failing_asr(stage: str, ctx: pipeline.StageContext) -> pipeline.StageOutput:
        if ctx.temp_dir is not None:
            created_tmp_dirs.append(ctx.temp_dir)
            (ctx.temp_dir / "scratch.tmp").write_bytes(b"temp")
        if stage == "asr":
            raise isolation.AudioIsolationError("audio_stage_failed", stage="asr")
        return base(stage, ctx)

    r_fail = pipeline.run_one_v2(
        db, root=root, stage_runner=failing_asr,
        now_fn=lambda: NOW_BASE + 10, criteria_path=env["criteria_path"],
    )
    assert r_fail is not None and r_fail["status"] == "failed"
    assert db.execute("SELECT state FROM visit_transcripts WHERE audio_id=?", (a_asr_fail,)).fetchone()[0] == "failed"
    assert db.execute("SELECT failure_count FROM visit_transcript_jobs WHERE audio_id=?", (a_asr_fail,)).fetchone()[0] == 1
    assert created_tmp_dirs and all(not d.exists() for d in created_tmp_dirs)

    # 2. 非ゼロ音声での空 ASR 出力 -> 必ず失敗。
    a_empty = _record_audio(db, actor, visit_id, now=NOW_BASE + 20, pcm_byte=b"\x07")
    assert pipeline.enqueue_v2(db, a_empty, root=root, now=NOW_BASE + 25, criteria_path=env["criteria_path"]) is True

    def empty_asr(stage: str, ctx: pipeline.StageContext) -> pipeline.StageOutput:
        if stage == "asr":
            return pipeline.StageOutput(rows=[], released=True)
        return base(stage, ctx)

    r_empty = pipeline.run_one_v2(
        db, root=root, stage_runner=empty_asr,
        now_fn=lambda: NOW_BASE + 30, criteria_path=env["criteria_path"],
    )
    assert r_empty is not None and r_empty["status"] == "failed"
    assert db.execute("SELECT state FROM visit_transcripts WHERE audio_id=?", (a_empty,)).fetchone()[0] == "failed"

    # 3. 全無音 PCM -> 重い工程を起動せず silent として確定。
    a_silent = _record_audio(db, actor, visit_id, now=NOW_BASE + 40, pcm_byte=b"\x00")
    assert pipeline.enqueue_v2(db, a_silent, root=root, now=NOW_BASE + 45, criteria_path=env["criteria_path"]) is True

    def forbid_launch(stage: str, ctx: pipeline.StageContext) -> pipeline.StageOutput:
        raise AssertionError("silent audio must not launch heavy stages")

    r_silent = pipeline.run_one_v2(
        db, root=root, stage_runner=forbid_launch,
        now_fn=lambda: NOW_BASE + 50, criteria_path=env["criteria_path"],
    )
    assert r_silent is not None and r_silent["status"] == "silent"
    assert db.execute("SELECT state,segment_count FROM visit_transcripts WHERE audio_id=?", (a_silent,)).fetchone()[:2] == ("silent", 0)
    assert db.execute("SELECT stage,diarization_state FROM visit_transcript_jobs WHERE audio_id=?", (a_silent,)).fetchone()[:2] == ("done", "none")


@pytest.mark.parametrize("has_fallback", [True, False])
def test_diarization_withdrawal_racing_with_save_leaves_zero_derived_rows(env, has_fallback):
    db, actor, patient, root = env["db"], env["actor"], env["patient"], env["root"]
    if not has_fallback:
        (root / approval.RECEIPTS_DIR_REL / f"{env['rec_none'].report_digest}.json").unlink()

    visit_id = _new_visit(db, actor, patient)
    audio_id = _record_audio(db, actor, visit_id)
    assert pipeline.enqueue_v2(db, audio_id, root=root, now=NOW_BASE + 5, criteria_path=env["criteria_path"]) is True

    base = _standard_stage_runner()

    def withdraw_just_before_save(stage: str, ctx: pipeline.StageContext) -> pipeline.StageOutput:
        out = base(stage, ctx)
        if stage == "align":
            # 保存直前に話者分離同意だけ撤回する。
            _revoke_diarization_consent(db, actor, patient, expected_version=1)
        return out

    res = pipeline.run_one_v2(
        db, root=root, stage_runner=withdraw_just_before_save,
        now_fn=lambda: NOW_BASE + 10, criteria_path=env["criteria_path"],
    )
    # いずれの分岐でも話者分離の派生結果は 0 件。
    assert db.execute("SELECT count(*) FROM visit_transcript_diarizations WHERE audio_id=?", (audio_id,)).fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM visit_transcript_speaker_spans WHERE audio_id=?", (audio_id,)).fetchone()[0] == 0

    if has_fallback:
        assert res is not None and res["status"] == "ready"
        assert res["diarization_state"] == "withdrawn"
        assert db.execute("SELECT state,segment_count FROM visit_transcripts WHERE audio_id=?", (audio_id,)).fetchone()[:2] == ("ready", 2)
    else:
        assert res is not None and res["status"] == "failed"
        assert res["diarization_state"] == "withdrawn"
        assert db.execute("SELECT state FROM visit_transcripts WHERE audio_id=?", (audio_id,)).fetchone()[0] == "failed"
        assert db.execute("SELECT count(*) FROM visit_transcript_segments WHERE audio_id=?", (audio_id,)).fetchone()[0] == 0


def test_recording_consent_withdrawal_before_save_aborts_completely(env):
    db, actor, patient, root = env["db"], env["actor"], env["patient"], env["root"]
    visit_id = _new_visit(db, actor, patient)
    audio_id = _record_audio(db, actor, visit_id)
    assert pipeline.enqueue_v2(db, audio_id, root=root, now=NOW_BASE + 5, criteria_path=env["criteria_path"]) is True

    base = _standard_stage_runner()

    def revoke_recording_mid_run(stage: str, ctx: pipeline.StageContext) -> pipeline.StageOutput:
        out = base(stage, ctx)
        if stage == "align":
            _revoke_recording_consent(db, actor, patient, expected_version=1)
        return out

    res = pipeline.run_one_v2(
        db, root=root, stage_runner=revoke_recording_mid_run,
        now_fn=lambda: NOW_BASE + 10, criteria_path=env["criteria_path"],
    )
    assert res is not None and res["status"] == "failed"
    assert db.execute("SELECT state FROM visit_transcripts WHERE audio_id=?", (audio_id,)).fetchone()[0] == "failed"
    assert db.execute("SELECT count(*) FROM visit_transcript_segments WHERE audio_id=?", (audio_id,)).fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM visit_transcript_diarizations WHERE audio_id=?", (audio_id,)).fetchone()[0] == 0


def test_explicit_retry_increments_attempt_and_never_overwrites_ready_or_silent(env):
    db, actor, patient, root = env["db"], env["actor"], env["patient"], env["root"]
    visit_id = _new_visit(db, actor, patient)

    # 失敗 -> 明示 retry=True のみ attempt + 1 で再受付 -> 成功 -> ready は上書き不可。
    a_retry = _record_audio(db, actor, visit_id, now=NOW_BASE)
    assert pipeline.enqueue_v2(db, a_retry, root=root, now=NOW_BASE + 5, criteria_path=env["criteria_path"]) is True

    def fail_once(stage: str, ctx: pipeline.StageContext) -> pipeline.StageOutput:
        if stage == "asr":
            raise isolation.AudioIsolationError("audio_stage_failed", stage="asr")
        return _standard_stage_runner()(stage, ctx)

    r1 = pipeline.run_one_v2(
        db, root=root, stage_runner=fail_once,
        now_fn=lambda: NOW_BASE + 10, criteria_path=env["criteria_path"],
    )
    assert r1 is not None and r1["status"] == "failed"

    # retry=False のままでは再受付されない。
    assert pipeline.enqueue_v2(db, a_retry, root=root, retry=False, now=NOW_BASE + 15, criteria_path=env["criteria_path"]) is False
    # retry=True で attempt=2 として再受付される。
    assert pipeline.enqueue_v2(db, a_retry, root=root, retry=True, now=NOW_BASE + 16, criteria_path=env["criteria_path"]) is True
    assert db.execute("SELECT attempt,stage FROM visit_transcript_jobs WHERE audio_id=?", (a_retry,)).fetchone()[:2] == (2, "queued")

    r2 = pipeline.run_one_v2(
        db, root=root, stage_runner=_standard_stage_runner(),
        now_fn=lambda: NOW_BASE + 20, criteria_path=env["criteria_path"],
    )
    assert r2 is not None and r2["status"] == "ready"
    t_ver = r2["transcript_version"]

    # 確定済み ready は retry=True でも絶対に上書きしない。
    assert pipeline.enqueue_v2(db, a_retry, root=root, retry=True, now=NOW_BASE + 25, criteria_path=env["criteria_path"]) is False
    assert db.execute("SELECT state,version FROM visit_transcripts WHERE audio_id=?", (a_retry,)).fetchone()[:2] == ("ready", t_ver)

    # 確定済み silent も絶対に上書きしない。
    a_silent = _record_audio(db, actor, visit_id, now=NOW_BASE + 30, pcm_byte=b"\x00")
    assert pipeline.enqueue_v2(db, a_silent, root=root, now=NOW_BASE + 35, criteria_path=env["criteria_path"]) is True
    rs = pipeline.run_one_v2(
        db, root=root, stage_runner=_standard_stage_runner(),
        now_fn=lambda: NOW_BASE + 40, criteria_path=env["criteria_path"],
    )
    assert rs is not None and rs["status"] == "silent"
    assert pipeline.enqueue_v2(db, a_silent, root=root, retry=True, now=NOW_BASE + 45, criteria_path=env["criteria_path"]) is False
    assert db.execute("SELECT state FROM visit_transcripts WHERE audio_id=?", (a_silent,)).fetchone()[0] == "silent"


def test_a_failed_v2_recording_is_retried_by_v1_after_v2_is_turned_off(env, monkeypatch):
    db, root = env["db"], env["root"]
    audio_id = _record_audio(db, env["actor"], _new_visit(db, env["actor"], env["patient"]), now=NOW_BASE)
    assert pipeline.enqueue_v2(db, audio_id, root=root, now=NOW_BASE + 5, criteria_path=env["criteria_path"]) is True

    def fail(stage: str, ctx: pipeline.StageContext) -> pipeline.StageOutput:
        if stage == "asr":
            raise isolation.AudioIsolationError("audio_stage_failed", stage="asr")
        return _standard_stage_runner()(stage, ctx)

    result = pipeline.run_one_v2(db, root=root, stage_runner=fail, now_fn=lambda: NOW_BASE + 10,
                                 criteria_path=env["criteria_path"])
    assert result is not None and result["status"] == "failed"
    jobs = "SELECT count(*) FROM visit_transcript_jobs WHERE audio_id=?"
    assert db.execute(jobs, (audio_id,)).fetchone()[0] == 1

    monkeypatch.setattr(pipeline, "ready_v2", lambda *a, **kw: False)
    monkeypatch.setattr(transcription.engine, "approved", lambda _root: {"engine": "a" * 64, "model": "b" * 64})
    monkeypatch.setattr(transcription, "time", SimpleNamespace(time=lambda: NOW_BASE + 20))
    # v2 を選んだまま使えないだけなら、旧方式へは回さない。
    assert _ENQUEUE(db, audio_id, root=root, retry=True) is False
    assert db.execute(jobs, (audio_id,)).fetchone()[0] == 1
    (root / approval.ACTIVE_POINTER_REL).unlink()
    assert _ENQUEUE(db, audio_id, root=root, retry=True) is True
    # 失敗した v2 のジョブ行が残ると、v1 も v2 も取りに行かず queued のまま止まる。
    assert db.execute(jobs, (audio_id,)).fetchone()[0] == 0
    assert transcription._has_v1_work(db)
    job = transcription._claim(db, root)
    assert (job["audio_id"], job["state"]) == (audio_id, "running")


def test_unreleased_stage_blocks_next_stage_and_defers_without_failure_count(env):
    db, actor, patient, root = env["db"], env["actor"], env["patient"], env["root"]
    visit_id = _new_visit(db, actor, patient)
    audio_id = _record_audio(db, actor, visit_id)
    assert pipeline.enqueue_v2(db, audio_id, root=root, now=NOW_BASE + 5, criteria_path=env["criteria_path"]) is True

    stages_seen: list[str] = []

    def unreleased_diarize(stage: str, ctx: pipeline.StageContext) -> pipeline.StageOutput:
        stages_seen.append(stage)
        if stage == "diarize":
            return pipeline.StageOutput(
                rows=[{"speaker_label": "SPEAKER_00", "start_sample": 0, "end_sample": 32000}],
                released=False,
                pending_reasons=("process_group_alive",),
            )
        raise AssertionError("asr must not start until diarize release is confirmed")

    res = pipeline.run_one_v2(
        db,
        root=root,
        stage_runner=unreleased_diarize,
        now_fn=lambda: NOW_BASE + 10,
        criteria_path=env["criteria_path"],
    )
    assert res is not None and res["status"] == "deferred"
    assert res["reason"] == "audio_release_pending"
    assert res["failure_count"] == 0 and res["defer_count"] == 1
    assert stages_seen == ["diarize"]


def test_defer_limit_stops_retrying_without_incrementing_failure_count(env):
    db, actor, patient, root = env["db"], env["actor"], env["patient"], env["root"]
    visit_id = _new_visit(db, actor, patient)
    audio_id = _record_audio(db, actor, visit_id)
    assert pipeline.enqueue_v2(db, audio_id, root=root, now=NOW_BASE + 5, criteria_path=env["criteria_path"]) is True

    t = NOW_BASE + 10
    r1 = pipeline.run_one_v2(
        db, root=root, resource_checker=lambda: locks.DEFER_SWAP,
        now_fn=lambda: t, criteria_path=env["criteria_path"], max_defer_count=1,
    )
    assert r1 is not None and r1["status"] == "deferred" and r1["failure_count"] == 0

    t2 = r1["next_attempt_at"] + 1
    r2 = pipeline.run_one_v2(
        db, root=root, resource_checker=lambda: locks.DEFER_SWAP,
        now_fn=lambda: t2, criteria_path=env["criteria_path"], max_defer_count=1,
    )
    assert r2 is not None and r2["status"] == "failed"
    assert r2["defer_count"] == 2 and r2["failure_count"] == 0
    assert db.execute("SELECT stage,failure_count,defer_count FROM visit_transcript_jobs WHERE audio_id=?", (audio_id,)).fetchone()[:3] == ("failed", 0, 2)


def test_diarization_withdrawal_with_mismatched_none_asr_reruns_or_rejects(env):
    db, actor, patient, root = env["db"], env["actor"], env["patient"], env["root"]
    # 異なる ASR 重みを持つ none 構成を独立承認し、旧 none 受領記録を置き換える。
    (root / approval.RECEIPTS_DIR_REL / f"{env['rec_none'].report_digest}.json").unlink()
    entry_none_diff, digest_none_diff = _make_candidate_entry(
        root, entry_id="none-diff", generation_id="g-none-diff", diarizer_method="none",
        weights_bytes=b"asr-weights-different",
    )
    reg_doc = json.loads((root / reg.V2_REGISTRY_REL).read_text(encoding="utf-8"))
    reg_doc["candidates"].append(entry_none_diff)
    _write_registry(root, reg_doc["candidates"])
    criteria_path = env["criteria_path"]
    level = json.loads(criteria_path.read_text(encoding="utf-8"))[approval.CODE_V2]
    _approve_config(
        root, criteria_path, level,
        config_digest=digest_none_diff, diarizer_mode="none", activate=False,
    )

    visit_id = _new_visit(db, actor, patient)
    audio_id = _record_audio(db, actor, visit_id)
    assert pipeline.enqueue_v2(db, audio_id, root=root, now=NOW_BASE + 5, criteria_path=criteria_path) is True

    base = _standard_stage_runner()

    def withdraw_just_before_save(stage: str, ctx: pipeline.StageContext) -> pipeline.StageOutput:
        out = base(stage, ctx)
        if stage == "align":
            _revoke_diarization_consent(db, actor, patient, expected_version=1)
        return out

    res = pipeline.run_one_v2(
        db, root=root, stage_runner=withdraw_just_before_save,
        now_fn=lambda: NOW_BASE + 10, criteria_path=criteria_path,
    )
    assert res is not None and res["status"] == "failed"
    assert res["reason"] == "diarization_withdrawn_asr_mismatch"
    assert db.execute("SELECT state FROM visit_transcripts WHERE audio_id=?", (audio_id,)).fetchone()[0] == "failed"
    assert db.execute("SELECT count(*) FROM visit_transcript_segments WHERE audio_id=?", (audio_id,)).fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM visit_transcript_diarizations WHERE audio_id=?", (audio_id,)).fetchone()[0] == 0


def test_diarization_withdrawal_during_diarize_aborts_is_current(env):
    db, actor, patient, root = env["db"], env["actor"], env["patient"], env["root"]
    visit_id = _new_visit(db, actor, patient)
    audio_id = _record_audio(db, actor, visit_id)
    assert pipeline.enqueue_v2(db, audio_id, root=root, now=NOW_BASE + 5, criteria_path=env["criteria_path"]) is True

    base = _standard_stage_runner()
    observed_current: list[bool] = []

    def check_current_during_diarize(stage: str, ctx: pipeline.StageContext) -> pipeline.StageOutput:
        if stage == "diarize":
            observed_current.append(ctx.is_current())
            _revoke_diarization_consent(db, actor, patient, expected_version=1)
            observed_current.append(ctx.is_current())
            if not ctx.is_current():
                raise isolation.AudioStageTimeout("audio_cancelled", stage="diarize")
        return base(stage, ctx)

    res = pipeline.run_one_v2(
        db, root=root, stage_runner=check_current_during_diarize,
        now_fn=lambda: NOW_BASE + 10, criteria_path=env["criteria_path"],
    )
    assert observed_current == [True, False]
    assert res is not None and res["status"] == "ready"
    assert res["diarization_state"] == "withdrawn"
    assert db.execute("SELECT model_digest FROM visit_transcripts WHERE audio_id=?", (audio_id,)).fetchone()[0] == env["digest_none"]


def test_unreadable_receipt_directory_does_not_authorize_an_unverified_fallback(env, monkeypatch):
    root, iterdir = env["root"], Path.iterdir

    def unreadable(path):
        if path == root / approval.RECEIPTS_DIR_REL:
            raise PermissionError
        return iterdir(path)

    monkeypatch.setattr(Path, "iterdir", unreadable)
    opts = {"root": root, "criteria_path": env["criteria_path"], "now": NOW_BASE + 10}
    with pipeline.prepare_intake(env["db"], **opts):
        assert pipeline.resolve_active_config(**opts) is not None
        assert pipeline.find_approved_fallback_none(**opts) is None


@pytest.mark.parametrize("allowed", [None, {11}])
def test_api_intake_verifies_once_before_its_write_and_rejects_a_changed_model(env, monkeypatch, allowed):
    db, root, actor = env["db"], env["root"], env["actor"]
    visit = _new_visit(db, actor, env["patient"])
    now = NOW_BASE + 10
    clock = SimpleNamespace(time=lambda: now)
    for module in (approval, audio, pipeline, homecare_api):
        monkeypatch.setattr(module, "time", clock)
    monkeypatch.setattr(contract, "CRITERIA", env["criteria_path"])
    monkeypatch.setattr(transcription, "ready", lambda *a, **kw: _READY(*a, root=root, **kw))
    monkeypatch.setattr(transcription, "enqueue", lambda *a, **kw: _ENQUEUE(*a, root=root, **kw))
    prepare, hash_file = pipeline.prepare_intake, reg._stream_sha256_nofollow
    checked = []
    weights = root / reg.V2_GENERATIONS_REL / "g-diar-a/asr/weights.bin"
    original = weights.read_bytes()

    def replace_weights(data):
        replacement = weights.with_name("replacement")
        _write_artifact(replacement, data)
        replacement.replace(weights)

    @contextmanager
    def prepare_request(conn):
        nonlocal now
        with prepare(conn, root=root):
            now += 2
            if replace:
                replace_weights(b"*" * len(original))
            yield

    def track_hash(path):
        assert not db.in_transaction
        checked.append(path)
        return hash_file(path)

    def request(op, **kw):
        checked.clear()
        result = homecare_api.write(db, op, {"actor": actor, "visit": visit, **kw}, registry=REGISTRY,
                                    allowed=allowed, actor_context=_session(actor))
        assert pipeline._INTAKE_CHECKS.get() is None
        if op == "audio.piece":
            assert not checked
        else:
            assert weights in checked and len(checked) == len(set(checked))
            assert {path.relative_to(root / reg.V2_GENERATIONS_REL).parts[0] for path in checked} == {
                "g-diar-a", "g-none-a",
            }
        return result

    monkeypatch.setattr(pipeline, "prepare_intake", prepare_request)
    shown = audio.status(db, visit, actor_context=_session(actor))
    monkeypatch.setattr(reg, "_stream_sha256_nofollow", track_hash)
    start = {"expected_visit_version": shown["visit_version"], "consent_id": shown["consent_id"]}
    replace = True
    with pytest.raises(store.Conflict, match="audio_not_allowed"):
        request("audio.start", **start)
    assert pipeline._INTAKE_CHECKS.get() is None
    replace_weights(original)
    replace = False
    aid = request("audio.start", **start)["segment"]["audio_id"]
    request("audio.piece", audio=aid, seq=0, pcm=base64.b64encode(b"\x05" * 32000).decode())
    # 14秒で届いた停止要求は、事前照合に2秒かかっても通信の途切れにしない。
    now += audio.IDLE_SECONDS - 1
    replace = True
    assert request("audio.stop", audio=aid, last_seq=0, reason="stopped")["segment"]["state"] == "sealed"
    assert db.execute("SELECT 1 FROM visit_transcripts WHERE audio_id=?", (aid,)).fetchone() is None
    replace_weights(original)
    replace = False
    assert request("audio.transcribe", audio=aid, expected_version=None)["queued"]
    job = db.execute("SELECT * FROM visit_transcript_jobs WHERE audio_id=?", (aid,)).fetchone()
    assert (job["config_digest"], job["fallback_none_config_digest"]) == (env["digest_diar"], env["digest_none"])


@pytest.mark.parametrize(("action", "change"), [
    ("visit.update", "none"), ("visit.update", "model"), ("visit.update", "scope"),
    ("visit.update", "consent"), ("direct", "none"), ("audio.piece", "none"), ("audio.piece", "model"),
    ("audio.piece", "scope"), ("audio.piece", "clock"), ("meeting", "none"),
])
def test_implicit_close_prepares_only_for_a_real_close_and_rechecks(env, monkeypatch, action, change):
    db, root, actor, patient = env["db"], env["root"], env["actor"], env["patient"]
    now = NOW_BASE + 2
    clock = SimpleNamespace(time=lambda: now)
    for module in (approval, audio, pipeline):
        monkeypatch.setattr(module, "time", clock)
    monkeypatch.setattr(contract, "CRITERIA", env["criteria_path"])
    monkeypatch.setattr(transcription, "enqueue", lambda *a, **kw: _ENQUEUE(*a, root=root, **kw))
    prepare, hash_file = pipeline.prepare_intake, reg._stream_sha256_nofollow
    checked = []

    def track_hash(path):
        assert not db.in_transaction
        checked.append(path)
        return hash_file(path)

    @contextmanager
    def prepare_close(conn):
        nonlocal now
        assert not conn.in_transaction
        assert conn.execute("SELECT state FROM visit_audio WHERE audio_id=?", (aid,)).fetchone()[0] == "recording"
        with prepare(conn, root=root):
            if change == "model":
                _switch_active_pointer(root, env["rec_diar_b"], now=now)
            elif change == "scope":
                links.unlink(conn, patient, 11, actor=actor)
            elif change == "consent":
                _revoke_recording_consent(conn, actor, patient)
            elif change == "clock":
                now += 2
            yield

    def request(op, **values):
        return homecare_api.write(db, op, {"actor": actor, **values}, registry=REGISTRY,
                                  allowed={11}, actor_context=_session(actor))

    pcm = base64.b64encode(b"\x05" * 32000).decode()
    if action == "meeting":
        with transaction(db):
            meeting = meetings.create_tx(db, REGISTRY, patient, {
                "kind": "core.discharge_conference", "meeting_date": visits.site_today(), "staff_ids": [actor],
            }, actor=actor)
            mid = meeting["meeting_id"]
            shown = audio.meeting_status(db, mid, actor_context=_session(actor), now=NOW_BASE)
            aid = audio.start_meeting_tx(db, REGISTRY, mid, meeting["version"], shown["consent_id"],
                                         actor=actor, actor_context=_session(actor), now=NOW_BASE)["audio_id"]
        target = {"meeting": mid}
    else:
        visit = _new_visit(db, actor, patient)
        aid = _record_audio(db, actor, visit, stop_reason=None, seconds=0)
        target = {"visit": visit}

    monkeypatch.setattr(reg, "_stream_sha256_nofollow", track_hash)
    monkeypatch.setattr(pipeline, "prepare_intake", prepare_close)
    for seq in (0, 1, 1):  # 通常の追記と同じ片の再送は照合しない。
        assert request("audio.piece", **target, audio=aid, seq=seq, pcm=pcm)["next_seq"] == seq + 1
    assert not checked

    expected = nullcontext()
    if change == "scope":
        expected = pytest.raises(ValueError, match="project_not_allowed")
    elif action in ("audio.piece", "meeting"):
        expected = pytest.raises(store.Conflict, match="audio_out_of_order")
    with expected:
        if action == "visit.update":
            assert request(action, id=visit, expected_version=1, values={"status": "done"})["record"]["version"] == 2
        elif action == "direct":
            assert visits.update(db, REGISTRY, visit, {"status": "done"}, expected_version=1, actor=actor)["version"] == 2
        else:
            if change == "clock":
                monkeypatch.setattr(audio, "CLOCK_SLACK_SECONDS", 0)
            request("audio.piece", **target, audio=aid, seq=2 if change == "clock" else 3, pcm=pcm)

    assert pipeline._INTAKE_CHECKS.get() is None and audio._CLOSE_PROBE.get() is None
    assert len(checked) == len(set(checked))
    assert {path.relative_to(root / reg.V2_GENERATIONS_REL).parts[0] for path in checked} == {"g-diar-a", "g-none-a"}
    row = db.execute("SELECT state,has_gap,next_seq FROM visit_audio WHERE audio_id=?", (aid,)).fetchone()
    assert tuple(row) == {"scope": ("recording", 0, 2), "consent": ("deleted", 0, 2)}.get(change, ("interrupted", 1, 2))
    job = db.execute("SELECT * FROM visit_transcript_jobs WHERE audio_id=?", (aid,)).fetchone()
    if change in ("model", "scope", "consent"):
        assert job is None
    else:
        assert (job["config_digest"], job["fallback_none_config_digest"]) == (env["digest_diar"], env["digest_none"])


@pytest.mark.parametrize("change", ["none", "model", "recording"])
def test_idle_close_verifies_before_writing_and_rechecks_recording_and_model(env, monkeypatch, change):
    db, root, actor = env["db"], env["root"], env["actor"]
    visit = _new_visit(db, actor, env["patient"])
    aid = _record_audio(db, actor, visit, stop_reason=None)
    now = NOW_BASE + 2 + audio.IDLE_SECONDS
    clock = SimpleNamespace(time=lambda: now)
    for module in (approval, audio, pipeline):
        monkeypatch.setattr(module, "time", clock)
    monkeypatch.setattr(contract, "CRITERIA", env["criteria_path"])
    monkeypatch.setattr(transcription, "enqueue", lambda *a, **kw: _ENQUEUE(*a, root=root, **kw))
    prepare, hash_file = pipeline.prepare_intake, reg._stream_sha256_nofollow
    checked = []

    def track_hash(path):
        assert not db.in_transaction
        checked.append(path)
        return hash_file(path)

    @contextmanager
    def prepare_close(conn):
        with prepare(conn, root=root):
            if change == "model":
                weights = root / reg.V2_GENERATIONS_REL / "g-diar-a/asr/weights.bin"
                replacement = weights.with_name("replacement")
                _write_artifact(replacement, b"*" * weights.stat().st_size)
                replacement.replace(weights)
            elif change == "recording":
                conn.execute("UPDATE visit_audio SET updated_at=? WHERE audio_id=?", (now, aid))
            yield

    monkeypatch.setattr(reg, "_stream_sha256_nofollow", track_hash)
    monkeypatch.setattr(pipeline, "prepare_intake", prepare_close)
    retention.purge(db, now=now)
    assert not checked
    now += 1
    retention.purge(db, now=now)
    assert pipeline._INTAKE_CHECKS.get() is None
    assert len(checked) == len(set(checked))
    assert {path.relative_to(root / reg.V2_GENERATIONS_REL).parts[0] for path in checked} == {"g-diar-a", "g-none-a"}
    state = db.execute("SELECT state FROM visit_audio WHERE audio_id=?", (aid,)).fetchone()[0]
    assert state == ("recording" if change == "recording" else "interrupted")
    job = db.execute("SELECT * FROM visit_transcript_jobs WHERE audio_id=?", (aid,)).fetchone()
    if change == "none":
        assert (job["config_digest"], job["fallback_none_config_digest"]) == (env["digest_diar"], env["digest_none"])
    else:
        assert job is None


def test_switching_off_recording_does_not_hash_models_when_stopping(env, monkeypatch):
    db, root, actor = env["db"], env["root"], env["actor"]
    visit = _new_visit(db, actor, env["patient"])
    aid = _record_audio(db, actor, visit, stop_reason=None)
    _set_flag(db, audio.ENABLED_KEY, False, actor)
    clock = SimpleNamespace(time=lambda: NOW_BASE + 5)
    for module in (approval, audio, pipeline, homecare_api):
        monkeypatch.setattr(module, "time", clock)
    monkeypatch.setattr(contract, "CRITERIA", env["criteria_path"])
    monkeypatch.setattr(transcription, "enqueue", lambda *a, **kw: _ENQUEUE(*a, root=root, **kw))
    prepare = pipeline.prepare_intake
    monkeypatch.setattr(pipeline, "prepare_intake", lambda conn: prepare(conn, root=root))
    monkeypatch.setattr(reg, "_stream_sha256_nofollow", lambda path: pytest.fail("unexpected artifact read"))
    result = homecare_api.write(
        db, "audio.stop", {"actor": actor, "visit": visit, "audio": aid, "last_seq": 1, "reason": "stopped"},
        registry=REGISTRY, allowed={11}, actor_context=_session(actor),
    )
    assert result["segment"]["state"] == "sealed"
    assert db.execute("SELECT 1 FROM visit_transcripts WHERE audio_id=?", (aid,)).fetchone() is None


@pytest.mark.parametrize("silent", [True, False])
def test_the_repeated_cancel_check_does_not_hash_the_models(env, monkeypatch, silent):
    db, root = env["db"], env["root"]
    audio_id = _record_audio(db, env["actor"], _new_visit(db, env["actor"], env["patient"]),
                             pcm_byte=b"\x00" if silent else b"\x05")
    assert pipeline.enqueue_v2(db, audio_id, root=root, now=NOW_BASE + 5, criteria_path=env["criteria_path"]) is True
    inspect, hash_file, base = reg.inspect, reg._stream_sha256_nofollow, _standard_stage_runner()
    inspections, hashed = [], []

    def track_hash(path):
        assert not db.in_transaction and "short_db_tx" not in locks.held_lock_levels()
        hashed.append(path.relative_to(root / reg.V2_GENERATIONS_REL).parts[0])
        return hash_file(path)

    def recorded(*args, **kwargs):
        inspections.append(kwargs.get("verify_hashes", True))
        return inspect(*args, **kwargs)

    def runner(stage: str, ctx: pipeline.StageContext) -> pipeline.StageOutput:
        assert not silent and set(hashed) == {"g-diar-a"}
        inspections.clear()
        hashed.clear()
        assert ctx.is_current()
        assert inspections and not any(inspections) and not hashed
        return base(stage, ctx)

    monkeypatch.setattr(reg, "inspect", recorded)
    monkeypatch.setattr(reg, "_stream_sha256_nofollow", track_hash)
    result = pipeline.run_one_v2(db, root=root, stage_runner=runner, now_fn=lambda: NOW_BASE + 10,
                                 criteria_path=env["criteria_path"])
    assert result is not None and result["status"] == ("silent" if silent else "ready")
    assert set(hashed) == {"g-diar-a"}  # 保存前にも実際に内容を照合している。


@pytest.mark.parametrize("during", ["claim", "save"])
def test_changed_model_between_verification_and_job_write_cannot_publish(env, monkeypatch, during):
    db, root = env["db"], env["root"]
    audio_id = _record_audio(db, env["actor"], _new_visit(db, env["actor"], env["patient"]))
    assert pipeline.enqueue_v2(db, audio_id, root=root, now=NOW_BASE + 5, criteria_path=env["criteria_path"])
    verify = reg.verify_before_write
    changed = []

    def replace_after_verification(*args, **kwargs):
        recheck = verify(*args, **kwargs)
        state = db.execute("SELECT state FROM visit_transcripts WHERE audio_id=?", (audio_id,)).fetchone()[0]
        if state == ("queued" if during == "claim" else "running"):
            path = root / reg.V2_GENERATIONS_REL / "g-diar-a/asr/weights.bin"
            replacement = path.with_name("replacement")
            replacement.write_bytes(b"x" * path.stat().st_size)
            replacement.chmod(0o400)
            replacement.replace(path)
            changed.append(state)
        return recheck

    monkeypatch.setattr(reg, "verify_before_write", replace_after_verification)
    pipeline.run_one_v2(db, root=root, stage_runner=_standard_stage_runner(), now_fn=lambda: NOW_BASE + 10,
                        criteria_path=env["criteria_path"])
    assert len(changed) == 1
    assert db.execute("SELECT state FROM visit_transcripts WHERE audio_id=?", (audio_id,)).fetchone()[0] == "failed"
    for table in ("visit_transcript_segments", "visit_transcript_diarizations", "visit_transcript_speaker_spans"):
        assert not db.execute(f"SELECT 1 FROM {table} WHERE audio_id=?", (audio_id,)).fetchone()


def test_v2_retryable_checks_eligibility_and_state(env):
    db, actor, patient, root = env["db"], env["actor"], env["patient"], env["root"]
    visit_id = _new_visit(db, actor, patient)
    audio_id = _record_audio(db, actor, visit_id)
    assert pipeline.retryable_v2(db, audio_id, root=root, now=NOW_BASE + 5, criteria_path=env["criteria_path"]) is True
    assert pipeline.retryable_v2(db, 999999, root=root, now=NOW_BASE + 5, criteria_path=env["criteria_path"]) is False
    # 同意撤回後は retryable=False。
    _revoke_recording_consent(db, actor, patient, expected_version=1)
    assert pipeline.retryable_v2(db, audio_id, root=root, now=NOW_BASE + 6, criteria_path=env["criteria_path"]) is False


def test_default_host_lock_context_allows_idle_defers_busy_and_fails_closed(env):
    import fcntl
    import os
    import safe_io

    db, root = env["db"], env["root"]
    data_dir = audio.root_for(db).parent
    (root / "data").mkdir(parents=True, exist_ok=True)
    os.chmod(root / "data", 0o700)
    # 実際の turn() は枠のロックより先に割当ロックを作る。
    os.close(safe_io.open_lock_file(str(root / "data" / "llm_schedule.lock")))

    # 1. admission 無効かつ全スロット空き時はホスト排他が成功し audio_deferred_unverifiable にならない。
    with pipeline.default_host_lock_context("audio_job", data_dir=data_dir, runtime_home=root, db=db) as lease:
        assert lease.operation == "audio_job"
        assert lease.admission_enabled is False

    # 2. スロットを 2/3 占有すると最終枠保護で audio_job は audio_deferred_llm_busy で保留される。
    held_fds = []
    try:
        for slot in (0, 1):
            lock_path = root / "data" / f"llm_slot_{slot}.lock"
            fd = safe_io.open_lock_file(str(lock_path))
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            held_fds.append(fd)
        with pytest.raises(locks.AudioDeferred) as exc_busy:
            with pipeline.default_host_lock_context("audio_job", data_dir=data_dir, runtime_home=root, db=db):
                pass
        assert exc_busy.value.code == locks.DEFER_LLM_BUSY
    finally:
        for fd in held_fds:
            os.close(fd)

    # 3. 1 スロットのみ占有時は audio_switch は完全アイドル要求のため audio_deferred_llm_busy になる。
    fd0 = safe_io.open_lock_file(str(root / "data" / "llm_slot_0.lock"))
    try:
        fcntl.flock(fd0, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(locks.AudioDeferred) as exc_sw:
            with pipeline.default_host_lock_context("audio_switch", data_dir=data_dir, runtime_home=root, db=db):
                pass
        assert exc_sw.value.code == locks.DEFER_LLM_BUSY
    finally:
        os.close(fd0)

    # 4. スロットロックが symlink ならフェイルクローズ（audio_deferred_unverifiable）。
    (root / "data" / "llm_slot_2.lock").unlink(missing_ok=True)
    (root / "data" / "llm_slot_2.lock").symlink_to(root / "data" / "llm_slot_0.lock")
    try:
        with pytest.raises(locks.AudioDeferred) as exc_sym:
            with pipeline.default_host_lock_context("audio_job", data_dir=data_dir, runtime_home=root, db=db):
                pass
        assert exc_sym.value.code == locks.DEFER_UNVERIFIABLE
    finally:
        (root / "data" / "llm_slot_2.lock").unlink(missing_ok=True)

    # 5. config.json で admission=true だが llm_admission.db 未存在ならフェイルクローズ。
    cfg_path = root / "config.json"
    cfg_path.write_text(json.dumps({"local_llm": {"admission": True}}), encoding="utf-8")
    os.chmod(cfg_path, 0o600)
    try:
        with pytest.raises(locks.AudioDeferred) as exc_adm:
            with pipeline.default_host_lock_context("audio_job", data_dir=data_dir, runtime_home=root, db=db):
                pass
        assert exc_adm.value.code == locks.DEFER_UNVERIFIABLE
    finally:
        cfg_path.unlink(missing_ok=True)


@pytest.mark.parametrize("role", ["engine", "tokenizer", "mlx_runtime", "diarizer_weights"])
def test_reusing_recognition_requires_the_same_shared_artifacts(role):
    def candidate(digest):
        artifact = reg.ArtifactSpec(role=role, relpath="file", size=12, sha256=digest, executable=role == "engine")
        return SimpleNamespace(asr={}, aligner={}, device_policy="cpu", artifacts=(artifact,))

    assert pipeline._asr_aligner_compatible(candidate("a" * 64), candidate("a" * 64))
    assert pipeline._asr_aligner_compatible(candidate("a" * 64), candidate("b" * 64)) is (role == "diarizer_weights")


def test_a_stage_gets_its_weights_and_never_another_artifact_instead():
    from types import SimpleNamespace as Art

    dictionary = Art(role="aligner_dictionary", executable=False)
    weights = Art(role="aligner_weights", executable=False)
    engine = Art(role="aligner_engine", executable=True)
    listed = Art(artifacts=[dictionary, engine, weights])
    assert pipeline._stage_artifact(listed, "align", "aligner_weights") is weights
    # 重みが無い構成で、辞書をモデルとして渡さない。
    with pytest.raises(isolation.AudioIsolationError) as refused:
        pipeline._stage_artifact(Art(artifacts=[dictionary, engine]), "align", "aligner_weights")
    assert refused.value.code == "audio_entity_changed"


def test_swap_growth_is_counted_from_the_moment_the_host_lock_was_taken(env, monkeypatch):
    db, actor, patient, root = env["db"], env["actor"], env["patient"], env["root"]
    audio_id = _record_audio(db, actor, _new_visit(db, actor, patient))
    assert pipeline.enqueue_v2(db, audio_id, root=root, now=NOW_BASE + 5, criteria_path=env["criteria_path"]) is True

    def _snapshot(swap_bytes):
        return locks.ResourceSnapshot(
            pressure=1, headroom_bytes=4 * 1024**3, swap_bytes=swap_bytes, observed_at=2.0)

    at_lock = 64 * 1024**2
    lease = locks.HostLockLease(
        operation="audio_job", switch_dir_present=False, admission_enabled=False, protection_mode="none",
        resources=_snapshot(at_lock))
    # 排他を取ってから最初の工程までの間に、許容量を超えて増えた。
    monkeypatch.setattr(
        locks, "observe_resources", lambda **_kw: _snapshot(at_lock + locks.MAX_SWAP_GROWTH_BYTES + 1))
    order: list[str] = []
    standard = _standard_stage_runner(order)
    monkeypatch.setattr(pipeline, "_default_stage_runner", lambda _root, stage, ctx: standard(stage, ctx))
    result = pipeline.run_one_v2(
        db, root=root, host_lock_ctx=lambda: nullcontext(lease), now_fn=lambda: NOW_BASE + 10,
        criteria_path=env["criteria_path"],
    )
    assert order == []
    assert (result["status"], result["reason"], result["failure_count"]) == ("deferred", locks.DEFER_SWAP, 0)


def _use_none_fallback_without_aligner(env) -> approval.ApprovalRecord:
    """分離なしの代替構成を、時刻補正の無い承認構成へ差し替える。認識の成果物は受付構成と同じ。"""
    root = env["root"]
    entry, digest = _make_candidate_entry(
        root, entry_id="none-plain", generation_id="g-none-plain", diarizer_method="none",
        aligner_method="none", weights_bytes=b"asr-weights-a",
    )
    (root / approval.RECEIPTS_DIR_REL / f"{env['rec_none'].report_digest}.json").unlink()
    # 承認は台帳に登録済みの構成だけを受け付けるので、先に登録する。
    _write_registry(root, [*env["entries"], entry])
    return _approve_config(root, env["criteria_path"], env["level"], config_digest=digest, diarizer_mode="none",
                           activate=False)


def _run_with_failing_align(env, fail):
    db, actor, patient, root = env["db"], env["actor"], env["patient"], env["root"]
    visit_id = _new_visit(db, actor, patient)
    audio_id = _record_audio(db, actor, visit_id)
    assert pipeline.enqueue_v2(db, audio_id, root=root, now=NOW_BASE + 5, criteria_path=env["criteria_path"]) is True
    base = _standard_stage_runner()
    reached: list[str] = []

    def runner(stage: str, ctx: pipeline.StageContext) -> pipeline.StageOutput:
        if stage == "align":
            reached.append(stage)
            fail(ctx)
        return base(stage, ctx)

    result = pipeline.run_one_v2(db, root=root, stage_runner=runner,
                                 now_fn=lambda: NOW_BASE + 10, criteria_path=env["criteria_path"])
    assert reached == ["align"]
    return audio_id, result


@pytest.mark.parametrize("error", [
    pytest.param(isolation.AudioIsolationError("audio_stage_failed", stage="align"), id="stage_failed"),
    # 工程だけの時間切れ（全体の期限は残っている）。
    pytest.param(isolation.AudioStageTimeout("audio_deadline_exceeded", stage="align"), id="stage_timeout"),
])
def test_alignment_failure_falls_back_to_an_approved_config_without_aligner(env, error):
    db = env["db"]
    digest = _use_none_fallback_without_aligner(env).config_digest

    def fail(_ctx):
        raise error

    audio_id, result = _run_with_failing_align(env, fail)
    assert result is not None and result["status"] == "ready" and result["diarization_state"] == "failed"
    assert db.execute("SELECT model_digest,segment_count FROM visit_transcripts WHERE audio_id=?",
                      (audio_id,)).fetchone()[:2] == (digest, 2)
    assert db.execute("SELECT count(*) FROM visit_transcript_speaker_spans WHERE audio_id=?",
                      (audio_id,)).fetchone()[0] == 0


@pytest.mark.parametrize("case", [
    "aligned_fallback_only", "entity_changed", "approval_revoked", "fallback_revoked", "total_deadline"])
def test_alignment_failure_stays_failed_when_segment_display_is_not_allowed(env, case):
    db, root = env["db"], env["root"]
    fallback = None if case == "aligned_fallback_only" else _use_none_fallback_without_aligner(env)

    def fail(ctx):
        if case == "entity_changed":
            raise isolation.AudioIsolationError("audio_entity_changed", stage="align")
        if case == "approval_revoked":
            (root / approval.RECEIPTS_DIR_REL / f"{env['rec_diar'].report_digest}.json").unlink()
        if case == "fallback_revoked":
            (root / approval.RECEIPTS_DIR_REL / f"{fallback.report_digest}.json").unlink()
        if case == "total_deadline":
            ctx.budget.deadline = 0.0
            raise isolation.AudioStageTimeout("audio_deadline_exceeded", stage="align")
        raise isolation.AudioIsolationError("audio_stage_failed", stage="align")

    audio_id, result = _run_with_failing_align(env, fail)
    assert result is not None and result["status"] == "failed" and result["reason"] == "align_failed"
    assert db.execute("SELECT state,segment_count FROM visit_transcripts WHERE audio_id=?",
                      (audio_id,)).fetchone()[:2] == ("failed", 0)


def test_alignment_failure_is_deferred_while_the_stage_is_not_released(env, monkeypatch):
    db = env["db"]
    _use_none_fallback_without_aligner(env)

    def fail(_ctx):
        monkeypatch.setattr(isolation, "clear_unreleased_handles",
                            lambda **_kw: isolation.ReleaseReport(False, ("process_group_alive",)))
        raise isolation.AudioIsolationError("audio_stage_failed", stage="align")

    audio_id, result = _run_with_failing_align(env, fail)
    assert result is not None and result["status"] == "deferred" and result["reason"] == "audio_release_pending"
    assert result["failure_count"] == 0
    assert db.execute("SELECT count(*) FROM visit_transcript_segments WHERE audio_id=?",
                      (audio_id,)).fetchone()[0] == 0


def test_empty_alignment_result_keeps_the_text_without_attributing_a_speaker(env):
    db, actor, patient, root = env["db"], env["actor"], env["patient"], env["root"]
    visit_id = _new_visit(db, actor, patient)
    audio_id = _record_audio(db, actor, visit_id)
    assert pipeline.enqueue_v2(db, audio_id, root=root, now=NOW_BASE + 5, criteria_path=env["criteria_path"]) is True
    base = _standard_stage_runner()

    def empty_align(stage: str, ctx: pipeline.StageContext) -> pipeline.StageOutput:
        if stage == "align":
            return pipeline.StageOutput(rows=[], released=True)
        return base(stage, ctx)

    result = pipeline.run_one_v2(db, root=root, stage_runner=empty_align,
                                 now_fn=lambda: NOW_BASE + 10, criteria_path=env["criteria_path"])
    assert result is not None and result["status"] == "ready" and result["diarization_state"] == "unknown"
    spans = db.execute(
        "SELECT segment_n,char_start,char_end,speaker_label,kind FROM visit_transcript_speaker_spans "
        "WHERE audio_id=? ORDER BY segment_n,char_start", (audio_id,)).fetchall()
    assert [tuple(row) for row in spans] == [(0, 0, 8, "unknown", "unknown"), (1, 0, 8, "unknown", "unknown")]

"""VA27 (#1686): 訪問録音 v2 の導入・比較・切替・運用・切戻し・障害復旧・非破壊互換の E2E 統合検証。

完全合成データとスタブのみで、空の導入先と旧データあり導入先の 2 系統を通しで検証する。
Linux x86_64 CI 環境でも動作するよう、arm64/macOS 判定は monkeypatch で隔離固定し、
本番承認ファイルや実機データには一切触れない。
"""
from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
import time
from types import SimpleNamespace

import pytest

import homecare_api
import homecare_audio as audio
import homecare_audio_approval as approval
import homecare_audio_diarization_store as diarization
import homecare_audio_locks as locks
import homecare_audio_pipeline as pipeline
import homecare_audio_registry as reg
import homecare_audio_retention as retention
import homecare_audio_series_bench as series_bench
import homecare_audio_staging as staging
from visit_audio_testkit import synthetic_engine
import homecare_catalog
import homecare_inference_contract as contract
import homecare_links as links
import homecare_memos
import homecare_records as records
import homecare_store
import homecare_transcription as transcription
import homecare_transcription_engine as engine_v1
import homecare_visits as visits
from homecare_store import Conflict, transaction
from mcs_util import payload_hash
import pharmacy_conversation as conversation
import pharmacy_memo_draft as memo_draft
import pharmacy_records_reports as records_reports
import pharmacy_transcript_sources as transcript_sources
from rx_testkit import historical as historical_rx

REGISTRY = homecare_catalog.registry(["pharmacy"])
DAY = 86400
TAG = "e" * 32
NOW_BASE = float(int(time.time()))

ALL_ELEVEN_FIELDS = (
    "adherence",
    "storage",
    "leftover",
    "concurrent",
    "condition_change",
    "support",
    "guidance",
    "consultation",
    "points",
    "contact_physician",
    "contact_team",
)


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


def _ample_disk(_path):
    return SimpleNamespace(free=200 * 1024 * 1024)


def _make_bundle(
    source_dir: Path,
    *,
    diarizer_method: str,
    quantization: str = "q4",
    weights_data: bytes = b"synthetic-e2e-asr-weights",
    dict_data: bytes = b"synthetic-e2e-align-dict",
    diar_data: bytes = b"synthetic-e2e-diar-weights",
) -> dict:
    source_dir.mkdir(parents=True, exist_ok=True)
    artifacts = [synthetic_engine(source_dir)]

    def put(rel: str, data: bytes, role: str) -> None:
        fp = source_dir / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_bytes(data)
        artifacts.append({
            "role": role,
            "relpath": rel,
            "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "executable": False,
        })

    put("asr/weights.bin", weights_data, "asr_weights")
    put("aligner/weights.bin", b"synthetic-e2e-align-weights", "aligner_weights")
    put("aligner/dict.txt", dict_data, "aligner_dictionary")
    if diarizer_method != "none":
        put("diarizer/model.bin", diar_data, "diarizer_weights")
    (source_dir / "bundle_meta.json").write_text(
        json.dumps({"version": "1.0.0", "source_origin": "local_prebuilt"}),
        encoding="utf-8",
    )
    return {
        "source_origin": "local_prebuilt",
        "version": "1.0.0",
        "min_macos_major": 14,
        "supported_cpu": ["arm64"],
        "display_name": f"合成候補-{diarizer_method}-{quantization}",
        "asr": {
            "method": "mlx_whisper",
            "runtime_version": "1.0.0",
            "quantization": quantization,
            "segmentation": {"window_sec": 30},
            "thresholds": {"no_speech": 0.6},
        },
        "aligner": {
            "method": "mlx_aligner",
            "runtime_version": "1.0.0",
            "dictionary": "ja-v1",
            "thresholds": {"min_conf": 0.5},
        },
        "diarizer": (
            {"method": "none"}
            if diarizer_method == "none"
            else {"method": diarizer_method, "runtime_version": "3.1.0", "thresholds": {"max_speakers": 4}}
        ),
        "merge_rule": {
            "rule": "overlap_weighted" if diarizer_method != "none" else "asr_only",
            "version": "1.0",
            "params": {},
        },
        "device_policy": "metal",
        "artifacts": artifacts,
        "license_terms": {
            "required": diarizer_method == "pyannote_local",
            "acknowledged": True,
            "terms_id": "terms-v1",
        },
        "compile_cache_bytes": 1024,
        "test_audio_bytes": 512,
        "safety_margin_bytes": 1024,
    }


def _write_test_criteria(root: Path, *, max_age_days: int = 30) -> tuple[Path, dict]:
    level = {
        "corpus": contract.VISIT_SCRIPT,
        "cases": 80,
        "maximum": dict.fromkeys(contract.METRICS, 0.05),
        "scoring_version": "v2.0",
        "max_age_days": max_age_days,
    }
    path = root / "test_criteria_v2.json"
    path.write_text(json.dumps({approval.CODE_V2: level}, ensure_ascii=False), encoding="utf-8")
    path.chmod(0o600)
    return path, level


def _make_v2_report(
    level: dict | None,
    *,
    config_digest: str,
    diarizer_mode: str,
    diagnostic_only: bool = False,
    approval_origin: str | None = None,
) -> dict:
    return approval.build_v2_report(
        config_digest=config_digest,
        diarizer_mode=diarizer_mode,
        corpus=contract.VISIT_SCRIPT,
        criteria_level=level,
        cases=80,
        metrics=dict.fromkeys(contract.METRICS, 0.01),
        seconds=10.0,
        audio_pcm_sha256=payload_hash(f"synth-pcm-{config_digest}"),
        reference_sha256=payload_hash("synth-ref-e2e"),
        scoring_version="v2.0",
        run_conditions_sha256=payload_hash({"os": "15.0", "arch": "arm64", "device": "metal"}),
        output_sha256=payload_hash(f"synth-out-{config_digest}"),
        diagnostic_only=diagnostic_only,
        approval=approval_origin,
    )


def _create_visit(db, actor: int, patient: int, *, visit_date: str | None = None, start_time: str = "09:00") -> int:
    return visits.create(
        db,
        REGISTRY,
        {
            "patient_id": patient,
            "staff_id": actor,
            "kind": "pharmacy.home_visit",
            "visit_date": visit_date or visits.site_today(),
            "start_time": start_time,
            "status": "planned",
        },
        actor=actor,
    )["visit_id"]


def _grant_recording_consent(db, actor: int, patient: int, *, expected_version: int = 0) -> dict:
    return homecare_api.write(
        db,
        "audio-consent.record",
        {
            "actor": actor,
            "patient": patient,
            "expected_version": expected_version,
            "values": {"explained_on": visits.site_today(), "recipient": "self", "recording": "agreed"},
        },
        registry=REGISTRY,
        allowed=None,
    )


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


def _record_synthetic_audio(
    db,
    actor: int,
    visit_id: int,
    *,
    now: float = NOW_BASE,
    seconds: int = 2,
    pcm_byte: bytes = b"\x05",
    stop: bool = True,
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
        if stop:
            audio.stop_tx(
                db,
                visit_id,
                seg["audio_id"],
                seconds - 1,
                actor=actor, actor_context=ctx,
                reason="stopped",
                now=now + seconds,
            )
    return int(seg["audio_id"])


def _seed_existing_site_data(db, actor: int, patient: int) -> dict:
    """旧データあり導入先向けに、既存の訪問・処方・旧録音・旧文字起こしを投入する。"""
    today = visits.site_today()
    rx = historical_rx(
        db,
        {
            "patient_id": patient,
            "issued_on": today,
            "institution": "合成クリニック",
            "lines": [{"drug_name": "合成錠A", "usage": "1日1回朝食後"}],
        },
        actor=actor,
    )
    old_visit = _create_visit(db, actor, patient, visit_date=today, start_time="08:00")
    _set_flag(db, audio.ENABLED_KEY, True, actor)
    _grant_recording_consent(db, actor, patient, expected_version=0)
    old_audio = _record_synthetic_audio(db, actor, old_visit, now=NOW_BASE - 3600, seconds=1, pcm_byte=b"\x03")
    with transaction(db):
        db.execute(
            "INSERT INTO visit_transcripts(audio_id,audio_version,model_digest,state,version,segment_count,created_at,updated_at) "
            "VALUES(?,1,?,'ready',1,1,?,?)",
            (old_audio, "a" * 64, NOW_BASE - 3500, NOW_BASE - 3500),
        )
        db.execute(
            "INSERT INTO visit_transcript_segments(audio_id,n,start_sample,end_sample,text) "
            "VALUES(?,0,0,16000,?)",
            (old_audio, "以前の訪問では合成錠Aを毎朝飲んでいました。"),
        )
    # 導入前は音声設定をオフに戻して未導入状態を再現する。
    _set_flag(db, audio.ENABLED_KEY, False, actor)
    return {"rx_id": rx["prescription_id"], "old_visit": old_visit, "old_audio": old_audio}


def _eleven_field_utterances() -> list[tuple[str, str]]:
    """全11欄を1文ずつカバーする完全合成発言（誤解・推奨語を避けた事実記述）。"""
    return [
        ("adherence", "合成錠Aは毎朝忘れずに飲めています。"),
        ("storage", "薬は直射日光を避けて居間の棚に保管しています。"),
        ("leftover", "合成錠Aの残薬は三日分あります。"),
        ("concurrent", "市販の胃薬は併用していません。"),
        ("condition_change", "めまいやふらつきは今週ありません。"),
        ("support", "お薬カレンダーへ朝昼夕で分けてセットしています。"),
        ("guidance", "合成錠Aを朝食後に継続するよう案内しました。"),
        ("consultation", "家族から飲み忘れ対策の相談を受けました。"),
        ("points", "次回訪問時に血圧手帳と残薬数を再確認します。"),
        ("contact_physician", "合成錠Aの処方日数を処方医に相談します。"),
        ("contact_team", "残薬管理の状況をケアマネジャーへ連絡します。"),
    ]


def _make_eleven_field_stage_runner(*, fail_diarize: bool = False):
    utterances = _eleven_field_utterances()

    def runner(stage: str, ctx: pipeline.StageContext) -> pipeline.StageOutput:
        if stage == "diarize":
            if fail_diarize:
                raise RuntimeError("simulated_diarize_failure")
            step = ctx.total_samples // len(utterances)
            return pipeline.StageOutput(
                rows=[
                    {
                        "speaker_label": "SPEAKER_00" if i % 2 == 0 else "SPEAKER_01",
                        "start_sample": i * step,
                        "end_sample": (i + 1) * step,
                        "confidence": 0.9,
                    }
                    for i in range(len(utterances))
                ],
                released=True,
            )
        if stage == "asr":
            step = ctx.total_samples // len(utterances)
            return pipeline.StageOutput(
                rows=[
                    {"n": i, "start_sample": i * step, "end_sample": (i + 1) * step, "text": text}
                    for i, (_field, text) in enumerate(utterances)
                ],
                released=True,
            )
        if stage == "align":
            step = ctx.total_samples // len(utterances)
            return pipeline.StageOutput(
                rows=[
                    {
                        "word_index": i,
                        "segment_n": i,
                        "char_start": 0,
                        "char_end": len(text),
                        "start_sample": i * step,
                        "end_sample": (i + 1) * step,
                        "status": "aligned",
                    }
                    for i, (_field, text) in enumerate(utterances)
                ],
                released=True,
            )
        raise AssertionError(f"unexpected stage: {stage}")

    return runner


def _patch_arm64_mac(monkeypatch) -> None:
    monkeypatch.setattr(reg._platform, "machine", lambda: "arm64")
    monkeypatch.setattr(reg._platform, "mac_ver", lambda: ("15.0", ("", "", ""), ""))


@pytest.mark.parametrize("site_kind", ["empty_site", "existing_data_site"])
def test_e2e_lifecycle_empty_and_existing_data_sites(db, tmp_path, monkeypatch, site_kind):
    """空の導入先・旧データあり導入先の 2 系統で未導入→再検査→比較→未承認拒否→承認fixture→切替→訪問→原音→11欄下書き→確定→同意撤回を通す。"""
    _patch_arm64_mac(monkeypatch)
    site_root = tmp_path / f"site_{site_kind}"
    site_root.mkdir()
    criteria_path, level = _write_test_criteria(site_root)

    actor = records.create(
        db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]},
        actor=None, registry=REGISTRY,
    )["staff_id"]
    patient = records.create(
        db, "patient", {"name": "合成 太郎", "phone": "0"},
        actor=actor, registry=REGISTRY,
    )["patient_id"]
    links.link(db, patient, 11, actor=actor)

    existing = None
    if site_kind == "existing_data_site":
        monkeypatch.setattr(transcription, "ready", lambda *a, **kw: True)
        existing = _seed_existing_site_data(db, actor, patient)
        monkeypatch.setattr(
            transcription, "ready",
            lambda db_, **kw: pipeline.ready_v2(db_, root=site_root, criteria_path=criteria_path, now=NOW_BASE),
        )

    # 1. 未導入状態: 候補なし・承認なし・既存データ無傷
    assert reg.inspect(site_root, macos_version="15.0", arch="arm64").candidates == ()
    assert approval.check_v2_readiness(site_root, criteria_path=criteria_path, now=NOW_BASE).state == "no_report"
    assert pipeline.ready_v2(db, root=site_root, criteria_path=criteria_path, now=NOW_BASE) is False

    # 2. 再検査（事前配置しても設定は自動有効化されない）
    spec_diar = _make_bundle(tmp_path / f"src_diar_{site_kind}", diarizer_method="pyannote_local")
    staged_diar = staging.stage_bundle(
        site_root, tmp_path / f"src_diar_{site_kind}", spec_diar,
        macos_version="15.0", arch="arm64", disk_usage_fn=_ample_disk, now=NOW_BASE,
    )
    assert staged_diar.status == staging.STATUS_STAGED
    assert staged_diar.auto_enable_settings is False

    spec_none = _make_bundle(tmp_path / f"src_none_{site_kind}", diarizer_method="none")
    staged_none = staging.stage_bundle(
        site_root, tmp_path / f"src_none_{site_kind}", spec_none,
        macos_version="15.0", arch="arm64", disk_usage_fn=_ample_disk, now=NOW_BASE + 1,
    )
    assert staged_none.status == staging.STATUS_STAGED

    inspected = reg.inspect(site_root, macos_version="15.0", arch="arm64")
    assert {c.config_digest for c in inspected.candidates} == {staged_diar.config_digest, staged_none.config_digest}
    assert all(c.status == reg.STATUS_AVAILABLE for c in inspected.candidates)

    # 3. 比較（診断比較報告のみでは active.json も受領記録も作られない）
    diag = _make_v2_report(None, config_digest=staged_diar.config_digest, diarizer_mode="pyannote_local", diagnostic_only=True)
    diag_digest = approval.save_diagnostic_comparison(site_root, diag)
    assert (site_root / approval.REPORTS_DIR_REL / f"{diag_digest}.json").exists()
    assert not (site_root / approval.ACTIVE_POINTER_REL).exists()

    # 4. 未承認拒否（診断報告・mock・confirm_human=False はすべて拒否）
    with pytest.raises(ValueError, match="approval_path_invalid"):
        approval.accept_v2_approval(site_root, diag, confirm_human=True, reason="転用不可", criteria_path=criteria_path)
    mock_rep = _make_v2_report(level, config_digest=staged_diar.config_digest, diarizer_mode="pyannote_local", approval_origin="mock")
    with pytest.raises(ValueError, match="approval_path_invalid"):
        approval.accept_v2_approval(site_root, mock_rep, confirm_human=True, reason="mock不可", criteria_path=criteria_path)
    valid_rep = _make_v2_report(level, config_digest=staged_diar.config_digest, diarizer_mode="pyannote_local", approval_origin="manual")
    with pytest.raises(ValueError, match="confirm_human_required"):
        approval.accept_v2_approval(site_root, valid_rep, confirm_human=False, reason="人承認必須", criteria_path=criteria_path)

    # 5. 隔離 tmp_path 内の試験用承認済み fixture（approval == "owner_manual"）→ 切替
    rec_none = approval.accept_v2_approval(
        site_root,
        _make_v2_report(level, config_digest=staged_none.config_digest, diarizer_mode="none", approval_origin="manual"),
        confirm_human=True,
        reason="試験用fixture: 分離なし",
        criteria_path=criteria_path,
        activate=True,
        now=NOW_BASE + 10,
    )
    rec_diar = approval.accept_v2_approval(
        site_root,
        valid_rep,
        confirm_human=True,
        reason="試験用fixture: 話者分離あり",
        criteria_path=criteria_path,
        activate=False,
        now=NOW_BASE + 20,
    )
    saved_report = json.loads((site_root / approval.REPORTS_DIR_REL / f"{rec_diar.report_digest}.json").read_text("utf-8"))
    assert saved_report["approval"] == "owner_manual"
    # 承認済み構成へ明示切替
    approval.activate_v2(site_root, rec_diar.report_digest, criteria_path=criteria_path, now=NOW_BASE + 30)
    checked = approval.check_v2_readiness(site_root, criteria_path=criteria_path, now=NOW_BASE + 31)
    assert checked.ready is True and checked.config_digest == staged_diar.config_digest

    # 6. 訪問→録音→v2文字起こし→原音再生
    monkeypatch.setattr(
        transcription, "ready",
        lambda db_, **kw: pipeline.ready_v2(db_, root=site_root, criteria_path=criteria_path, now=NOW_BASE + 40),
    )
    monkeypatch.setattr(transcription, "enqueue", lambda *a, **kw: False)
    _set_flag(db, audio.ENABLED_KEY, True, actor)
    _set_flag(db, pipeline.ENABLED, True, actor)
    _set_flag(db, diarization.DIARIZATION_ENABLED_KEY, True, actor)
    if site_kind == "empty_site":
        _grant_recording_consent(db, actor, patient, expected_version=0)
    _grant_diarization_consent(db, actor, patient, expected_version=0)

    visit_id = _create_visit(db, actor, patient, start_time="10:00")
    audio_id = _record_synthetic_audio(db, actor, visit_id, now=NOW_BASE + 40, seconds=3)

    enq = pipeline.enqueue_v2(
        db, audio_id, root=site_root, criteria_path=criteria_path,
        now=NOW_BASE + 45, macos_version="15.0", arch="arm64",
    )
    assert enq is True

    run_res = pipeline.run_one_v2(
        db, root=site_root, stage_runner=_make_eleven_field_stage_runner(),
        now_fn=lambda: NOW_BASE + 50, criteria_path=criteria_path,
        macos_version="15.0", arch="arm64",
    )
    assert run_res is not None and run_res["status"] == "ready"

    # 原音再生（transcript 一覧から version を得て audio-clip を読む）
    transcript_list = homecare_api.read(
        db,
        "transcript",
        {"patient": str(patient), "visit": str(visit_id)},
        registry=REGISTRY,
        allowed=None,
        actor_context=_session(actor),
    )
    t_version = transcript_list["recordings"][0]["version"]
    clip = homecare_api.read(
        db,
        "audio-clip",
        {"patient": str(patient), "visit": str(visit_id), "audio": str(audio_id), "version": str(t_version), "segment": "0", "offset": "0"},
        registry=REGISTRY,
        allowed=None,
        actor_context=_session(actor),
    )
    assert clip["sample_rate"] == 16000 and len(base64.b64decode(clip["pcm"])) > 0

    # 7. 11欄下書き→保存→確定
    material, _versions = conversation.collect(db, {"id": visit_id})
    turns = json.loads(material["turns"])
    assert len(turns) == 11
    expected_pairs = _eleven_field_utterances()

    def stub_ask(_code, part):
        part_turns = json.loads(part["turns"])
        fields_out = []
        for row in part_turns:
            field_name, expected_text = expected_pairs[row["n"]]
            fields_out.append({
                "field": field_name,
                "text": expected_text,
                "refs": [{"turn": row["n"], "start": 0, "end": len(row["text"]), "quote": row["text"]}],
            })
        return "done", conversation.accept(part, {"fields": fields_out})

    draft_result = conversation.draft(turns, stub_ask)
    produced_fields = {item["field"]: item["text"] for item in draft_result["fields"]}
    assert set(produced_fields.keys()) == set(ALL_ELEVEN_FIELDS)

    with transaction(db):
        created = records_reports.create_tx(
            db,
            {
                **produced_fields,
                "visit_id": visit_id,
                "patient_id": patient,
                "patient_specific": "合成の個別確認所見を薬剤師が入力",
            },
            actor=actor,
        )
        confirmed = records_reports.confirm_tx(
            db, REGISTRY, created["record_id"], expected_version=1, actor=actor,
        )
    assert confirmed["status"] == "confirmed"

    # 8. 同意撤回: 原音は即時削除・新規録音/要約不可、文字起こしと確定済み記録は閲覧継続
    revoke_res = homecare_api.write(
        db,
        "audio-consent.revoke",
        {
            "actor": actor,
            "patient": patient,
            "expected_version": 1,
            "revoked_on": visits.site_today(),
        },
        registry=REGISTRY,
        allowed=None,
    )
    assert revoke_res["record"]["recording"] == "revoked"
    assert revoke_res["deleted_segments"] >= 1
    assert revoke_res["pending_segments"] == 0

    with pytest.raises(ValueError, match="not_found"):
        homecare_api.read(
            db,
            "audio-clip",
            {"patient": str(patient), "visit": str(visit_id), "audio": str(audio_id), "version": str(t_version), "segment": "0", "offset": "0"},
            registry=REGISTRY,
            allowed=None,
            actor_context=_session(actor),
        )
    with pytest.raises(ValueError, match="not_found"):
        conversation.collect(db, {"id": visit_id})
    # 文字と確定済み記録は閲覧可能
    segs = transcription.segments(db, visit_id, audio_id, t_version)
    assert len(segs) == 11
    rec_rows = records_reports.of_patient(db, patient, visit_id=visit_id)
    assert len(rec_rows) == 1 and rec_rows[0]["status"] == "confirmed"

    # 旧データあり系統では旧訪問・旧処方・旧文字が無傷のまま保持されていること
    if existing is not None:
        old_segs = transcription.segments(db, existing["old_visit"], existing["old_audio"], 1)
        assert len(old_segs) == 1 and "合成錠A" in old_segs[0]["text"]
        rx_row = db.execute(
            "SELECT prescription_id FROM pharmacy_prescriptions WHERE prescription_id=?",
            (existing["rx_id"],),
        ).fetchone()
        assert rx_row is not None
        assert rec_none.config_digest == staged_none.config_digest


def test_disable_diarizer_stop_rollback_and_manual_fallback_without_regen_or_db_rollback(db, tmp_path, monkeypatch):
    """モデル無効化・話者分離だけ停止・承認済み旧構成への復帰・復帰不可時の手入力継続を音声再生成なし・DB巻き戻しなしで検証する。"""
    _patch_arm64_mac(monkeypatch)
    site_root = tmp_path / "site_ops"
    site_root.mkdir()
    criteria_path, level = _write_test_criteria(site_root)

    # 3構成を事前配置・承認: A(pyannote q4), B(none q4: 同一ASR重み), C(pyannote fp16)
    spec_a = _make_bundle(tmp_path / "src_a", diarizer_method="pyannote_local", quantization="q4", weights_data=b"asr-shared")
    spec_b = _make_bundle(tmp_path / "src_b", diarizer_method="none", quantization="q4", weights_data=b"asr-shared")
    spec_c = _make_bundle(tmp_path / "src_c", diarizer_method="pyannote_local", quantization="fp16", weights_data=b"asr-fp16")

    stg_a = staging.stage_bundle(site_root, tmp_path / "src_a", spec_a, macos_version="15.0", arch="arm64", disk_usage_fn=_ample_disk, now=NOW_BASE)
    stg_b = staging.stage_bundle(site_root, tmp_path / "src_b", spec_b, macos_version="15.0", arch="arm64", disk_usage_fn=_ample_disk, now=NOW_BASE + 1)
    stg_c = staging.stage_bundle(site_root, tmp_path / "src_c", spec_c, macos_version="15.0", arch="arm64", disk_usage_fn=_ample_disk, now=NOW_BASE + 2)

    rec_a = approval.accept_v2_approval(
        site_root, _make_v2_report(level, config_digest=stg_a.config_digest, diarizer_mode="pyannote_local", approval_origin="manual"),
        confirm_human=True, reason="構成A承認", criteria_path=criteria_path, activate=True, now=NOW_BASE + 10,
    )
    rec_b = approval.accept_v2_approval(
        site_root, _make_v2_report(level, config_digest=stg_b.config_digest, diarizer_mode="none", approval_origin="manual"),
        confirm_human=True, reason="構成B(分離なし)承認", criteria_path=criteria_path, activate=False, now=NOW_BASE + 11,
    )
    rec_c = approval.accept_v2_approval(
        site_root, _make_v2_report(level, config_digest=stg_c.config_digest, diarizer_mode="pyannote_local", approval_origin="manual"),
        confirm_human=True, reason="構成C承認", criteria_path=criteria_path, activate=False, now=NOW_BASE + 12,
    )

    actor = records.create(db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]}, actor=None, registry=REGISTRY)["staff_id"]
    patient = records.create(db, "patient", {"name": "合成 花子", "phone": "0"}, actor=actor, registry=REGISTRY)["patient_id"]
    links.link(db, patient, 12, actor=actor)
    monkeypatch.setattr(
        transcription, "ready",
        lambda db_, **kw: pipeline.ready_v2(db_, root=site_root, criteria_path=criteria_path, now=NOW_BASE + 20),
    )
    monkeypatch.setattr(transcription, "enqueue", lambda *a, **kw: False)
    _set_flag(db, audio.ENABLED_KEY, True, actor)
    _set_flag(db, pipeline.ENABLED, True, actor)
    _set_flag(db, diarization.DIARIZATION_ENABLED_KEY, True, actor)
    _grant_recording_consent(db, actor, patient, expected_version=0)
    _grant_diarization_consent(db, actor, patient, expected_version=0)

    visit1 = _create_visit(db, actor, patient, start_time="09:00")
    aid1 = _record_synthetic_audio(db, actor, visit1, now=NOW_BASE + 20, seconds=2)
    audio_row = db.execute("SELECT storage_key FROM visit_audio WHERE audio_id=?", (aid1,)).fetchone()
    audio_file = audio.root_for(db) / audio_row["storage_key"]
    original_pcm_sha = hashlib.sha256(audio_file.read_bytes()).hexdigest()

    # 1. 話者分離だけ停止（diarize 失敗時に承認済み none 構成へフォールバック、音声再生成なし・DB 巻き戻しなし）
    enq1 = pipeline.enqueue_v2(db, aid1, root=site_root, criteria_path=criteria_path, now=NOW_BASE + 25, macos_version="15.0", arch="arm64")
    assert enq1 is True
    res1 = pipeline.run_one_v2(
        db, root=site_root, stage_runner=_make_eleven_field_stage_runner(fail_diarize=True),
        now_fn=lambda: NOW_BASE + 30, criteria_path=criteria_path, macos_version="15.0", arch="arm64",
    )
    assert res1 is not None and res1["status"] == "ready"
    assert res1["diarization_state"] == "failed"
    assert hashlib.sha256(audio_file.read_bytes()).hexdigest() == original_pcm_sha
    t_ver1 = db.execute("SELECT version FROM visit_transcripts WHERE audio_id=?", (aid1,)).fetchone()["version"]
    assert len(transcription.segments(db, visit1, aid1, t_ver1)) == 11

    # 2. 新構成 C へ切替 → 承認済み旧構成 A へ復帰（音声再生成なし・DB 巻き戻しなし）
    approval.activate_v2(site_root, rec_c.report_digest, criteria_path=criteria_path, now=NOW_BASE + 40)
    assert approval.check_v2_readiness(site_root, criteria_path=criteria_path, now=NOW_BASE + 41).config_digest == stg_c.config_digest
    approval.activate_v2(site_root, rec_a.report_digest, criteria_path=criteria_path, now=NOW_BASE + 50)
    assert approval.check_v2_readiness(site_root, criteria_path=criteria_path, now=NOW_BASE + 51).config_digest == stg_a.config_digest
    assert hashlib.sha256(audio_file.read_bytes()).hexdigest() == original_pcm_sha
    assert len(transcription.segments(db, visit1, aid1, t_ver1)) == 11

    # 3. モデル無効化（v2 OFF・分離 OFF）でも既存データ保持＆手入力記録がそのまま継続可能
    _set_flag(db, pipeline.ENABLED, False, actor)
    _set_flag(db, diarization.DIARIZATION_ENABLED_KEY, False, actor)
    assert pipeline.ready_v2(db, root=site_root, criteria_path=criteria_path, now=NOW_BASE + 60) is False
    assert len(transcription.segments(db, visit1, aid1, t_ver1)) == 11

    # 4. 復帰不可（全承認の期限切れ）でも手入力での訪問記録作成・更新・確定が継続できる
    expired_now = NOW_BASE + 40 * DAY
    assert approval.check_v2_readiness(site_root, criteria_path=criteria_path, now=expired_now).state == "expired"
    assert approval.check_v2_readiness(site_root, report_digest=rec_b.report_digest, criteria_path=criteria_path, now=expired_now).state == "expired"

    visit2 = _create_visit(db, actor, patient, start_time="11:00")
    with transaction(db):
        draft_rec = records_reports.create_tx(
            db,
            {"visit_id": visit2, "patient_id": patient, "guidance": "手入力での指導内容", "patient_specific": "手入力の個別確認"},
            actor=actor,
        )
        updated = records_reports.update_tx(
            db,
            draft_rec["record_id"],
            {"guidance": "手入力での指導内容（追記）", "patient_specific": "手入力の個別確認"},
            expected_version=1,
            actor=actor,
        )
        done = records_reports.confirm_tx(db, REGISTRY, updated["record_id"], expected_version=2, actor=actor)
    assert done["status"] == "confirmed"
    assert hashlib.sha256(audio_file.read_bytes()).hexdigest() == original_pcm_sha


def test_compare_cancel_update_wait_recording_retention_orphan_background_and_revoked_staff(db, tmp_path, monkeypatch):
    """比較中の切断/更新要求、予約中の新規録音、期限削除、孤立ジョブ回収、画面閉鎖後の進捗、権限失効を検証する。"""
    _patch_arm64_mac(monkeypatch)
    site_root = tmp_path / "site_resilience"
    site_root.mkdir()
    criteria_path, level = _write_test_criteria(site_root)

    spec_a = _make_bundle(tmp_path / "src_res", diarizer_method="none")
    stg_a = staging.stage_bundle(site_root, tmp_path / "src_res", spec_a, macos_version="15.0", arch="arm64", disk_usage_fn=_ample_disk, now=NOW_BASE)
    approval.accept_v2_approval(
        site_root,
        _make_v2_report(level, config_digest=stg_a.config_digest, diarizer_mode="none", approval_origin="manual"),
        confirm_human=True, reason="復旧検証用承認", criteria_path=criteria_path, activate=True, now=NOW_BASE + 5,
    )
    active_before = (site_root / approval.ACTIVE_POINTER_REL).read_bytes()

    # 1. 比較中の中止要求（切断想定）＆更新要求による保留で本番 active.json が無傷
    plan = series_bench.build_series_plan(
        candidates=series_bench.default_series_candidates(),
        device_profile={"arch": "arm64", "macos": "15.0", "memory_gb": 16, "device_policy": "auto_local"},
        chunking_version="chunk_v1",
        merge_version="turn_boundary_v1",
        warm_repeats=3,
        min_free_bytes=1024,
    )
    series_bench.write_plan(site_root, "run-e2e-cancel", plan)
    cancel_state = series_bench.request_cancel(site_root, "run-e2e-cancel")
    assert cancel_state["cancel_requested"] is True
    assert (site_root / approval.ACTIVE_POINTER_REL).read_bytes() == active_before

    data_dir = site_root / "data"
    data_dir.mkdir(exist_ok=True)
    with pytest.raises(locks.AudioDeferred) as exc_info:
        with locks.acquire_audio_host_lock(
            "audio_compare",
            data_dir=data_dir,
            runtime_home=site_root,
            switch_root=site_root / "no-switch",
            admission_enabled=False,
            llm_probe=lambda: {"idle": True},
            resource_probe=lambda: locks.ResourceSnapshot(pressure=1, headroom_bytes=4 * 1024**3, swap_bytes=64 * 1024**2, observed_at=1.0),
            update_check=lambda: "llm_update_pending",
            restart_check=lambda: False,
        ):
            pass
    assert exc_info.value.code == locks.DEFER_UPDATE
    assert (site_root / approval.ACTIVE_POINTER_REL).read_bytes() == active_before

    # 2. 予約中の新規録音・録音中音声の予約拒否
    actor = records.create(db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]}, actor=None, registry=REGISTRY)["staff_id"]
    patient = records.create(db, "patient", {"name": "合成 健一", "phone": "0"}, actor=actor, registry=REGISTRY)["patient_id"]
    links.link(db, patient, 21, actor=actor)
    monkeypatch.setattr(
        transcription, "ready",
        lambda db_, **kw: pipeline.ready_v2(db_, root=site_root, criteria_path=criteria_path, now=NOW_BASE + 20),
    )
    monkeypatch.setattr(transcription, "enqueue", lambda *a, **kw: False)
    _set_flag(db, audio.ENABLED_KEY, True, actor)
    _set_flag(db, pipeline.ENABLED, True, actor)
    _grant_recording_consent(db, actor, patient, expected_version=0)

    visit_q = _create_visit(db, actor, patient, start_time="09:00")
    aid_q = _record_synthetic_audio(db, actor, visit_q, now=NOW_BASE + 10, seconds=2, stop=True)
    assert pipeline.enqueue_v2(db, aid_q, root=site_root, criteria_path=criteria_path, now=NOW_BASE + 15, macos_version="15.0", arch="arm64") is True

    # 予約中でも別訪問の新規録音・停止が阻害されない（かつ録音中は enqueue 拒否）
    assert locks.is_exempt_operation("recording_stop") is True
    visit_live = _create_visit(db, actor, patient, start_time="10:00")
    aid_live = _record_synthetic_audio(db, actor, visit_live, now=NOW_BASE + 20, seconds=1, stop=False)
    live_enq = pipeline.enqueue_v2(db, aid_live, root=site_root, criteria_path=criteria_path, now=NOW_BASE + 21, macos_version="15.0", arch="arm64")
    assert live_enq is False
    with transaction(db):
        audio.stop_tx(db, visit_live, aid_live, 0, actor=actor, actor_context=_session(actor), reason="stopped", now=NOW_BASE + 22)

    # 3. 再起動後の孤立ジョブ回収＆画面を閉じた後のバックグラウンド進捗確認
    with transaction(db):
        db.execute("UPDATE visit_transcripts SET state='running', updated_at=? WHERE audio_id=?", (NOW_BASE - 7200, aid_q))
        db.execute(
            "UPDATE visit_transcript_jobs SET stage='asr', updated_at=? WHERE audio_id=?",
            (NOW_BASE - 7200, aid_q),
        )
    # 別ジョブ（aid_live）を予約し、run_one_v2 呼び出し時に孤立ジョブが回収されて後続ジョブが完走する
    assert pipeline.enqueue_v2(db, aid_live, root=site_root, criteria_path=criteria_path, now=NOW_BASE + 25, macos_version="15.0", arch="arm64") is True
    bg_result = pipeline.run_one_v2(
        db, root=site_root, stage_runner=_make_eleven_field_stage_runner(),
        now_fn=lambda: NOW_BASE + 30, criteria_path=criteria_path, macos_version="15.0", arch="arm64",
    )
    assert bg_result is not None and bg_result["status"] == "ready"
    orphan_row = db.execute("SELECT state FROM visit_transcripts WHERE audio_id=?", (aid_q,)).fetchone()
    assert orphan_row["state"] == "failed"

    # 画面を閉じた後でも進捗 API・transcript API から完了状態を取得できる
    job_statuses = pipeline.job_status_for_visit(db, visit_live)
    assert len(job_statuses) == 1 and job_statuses[0]["stage"] == "done"
    monkeypatch.setattr(transcription, "ready", lambda *a, **kw: True)
    listed = homecare_api.read(
        db, "transcript", {"patient": str(patient), "visit": str(visit_live)},
        registry=REGISTRY, allowed=None, actor_context=_session(actor),
    )
    assert listed["recordings"][0]["state"] == "ready"
    live_ver = listed["recordings"][0]["version"]

    # 4. 期限削除（未確定 30 日経過で音声のみ削除、文字起こしは残る）
    purge_stats = retention.purge(db, registry=REGISTRY, now=NOW_BASE + 31 * DAY)
    assert purge_stats["expired"] >= 1 and purge_stats["removed"] >= 1
    row_live = db.execute("SELECT state, deleted_reason FROM visit_audio WHERE audio_id=?", (aid_live,)).fetchone()
    assert row_live["state"] == "deleted" and row_live["deleted_reason"] == "expired"
    assert len(transcription.segments(db, visit_live, aid_live, live_ver)) == 11

    # 5. 権限失効（担当スコープ外および職員退職/無効化で即拒否）
    with pytest.raises(ValueError):
        homecare_api.read(
            db, "transcript", {"patient": str(patient), "visit": str(visit_live)},
            registry=REGISTRY, allowed={999}, actor_context=_session(actor),
        )
    with transaction(db):
        db.execute("UPDATE staff SET active=0 WHERE staff_id=?", (actor,))
    with pytest.raises(ValueError):
        homecare_api.read(
            db, "transcript-segments",
            {"patient": str(patient), "visit": str(visit_live), "audio": str(aid_live), "version": str(live_ver)},
            registry=REGISTRY, allowed=None, actor_context=_session(actor),
        )


def test_nondestructive_compatibility_with_legacy_llm_and_visit_record_autosave(db, tmp_path, monkeypatch):
    """旧 LLM 動作（v1 承認・通常 LLM 優先）と訪問記録自動保存（#435）への非破壊互換を検証する。"""
    _patch_arm64_mac(monkeypatch)
    site_root = tmp_path / "site_compat"
    site_root.mkdir()

    # 1. 通常 LLM 優先: 音声ジョブ・比較・切替は通常 LLM を止めず defer_audio で譲る
    for op in ("audio_job", "audio_compare", "audio_switch"):
        assert locks.conflict_relation(op, "llm_normal") == locks.RELATION_DEFER_AUDIO
        assert locks.conflicts(op, "llm_normal") is False

    # 2. v1 承認と v2 承認の完全分離（v2 配置・承認しても v1 承認が壊れず、逆流用も不可）
    v1_level = {"corpus": contract.VISIT_SCRIPT, "cases": 80, "maximum": dict.fromkeys(contract.METRICS, 0)}
    v2_level = {
        "corpus": contract.VISIT_SCRIPT,
        "cases": 80,
        "maximum": dict.fromkeys(contract.METRICS, 0.05),
        "scoring_version": "v2.0",
        "max_age_days": 30,
    }
    criteria = site_root / "criteria_combined.json"
    criteria.write_text(json.dumps({engine_v1.CODE: v1_level, approval.CODE_V2: v2_level}), encoding="utf-8")
    criteria.chmod(0o600)
    monkeypatch.setattr(contract, "CRITERIA", criteria)

    manifest = {"engine": "1" * 64, "model": "2" * 64}
    v1_dir = site_root / "data/homecare_transcription"
    v1_dir.mkdir(parents=True)
    (v1_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (v1_dir / "manifest.json").chmod(0o600)
    v1_report = {
        "purpose": engine_v1.CODE,
        "destination": "local",
        "approval": "owner_manual",
        "cases": 80,
        "seconds": 4,
        "metrics": dict.fromkeys(contract.METRICS, 0),
        "model": payload_hash(manifest),
        "contract": engine_v1.Protocol.digest(),
        "engine_sha256": manifest["engine"],
        "model_sha256": manifest["model"],
        "pcm_sha256": payload_hash("v1-pcm"),
        "result_sha256": payload_hash("v1-out"),
        "corpus": contract.VISIT_SCRIPT,
        "criteria": payload_hash(v1_level),
    }
    inf_dir = site_root / "data/homecare_inference"
    (inf_dir / "receipts").mkdir(parents=True)
    v1_digest = payload_hash(v1_report)
    (inf_dir / f"{engine_v1.CODE}.json").write_text(json.dumps(v1_report), encoding="utf-8")
    (inf_dir / f"{engine_v1.CODE}.json").chmod(0o600)
    (inf_dir / "receipts" / f"{v1_digest}.json").write_text(
        json.dumps({"report": v1_digest, "reason": payload_hash("v1承認"), "at": 1}),
        encoding="utf-8",
    )
    (inf_dir / "receipts" / f"{v1_digest}.json").chmod(0o600)

    spec_v2 = _make_bundle(tmp_path / "src_compat", diarizer_method="none")
    stg_v2 = staging.stage_bundle(site_root, tmp_path / "src_compat", spec_v2, macos_version="15.0", arch="arm64", disk_usage_fn=_ample_disk, now=NOW_BASE)
    approval.accept_v2_approval(
        site_root,
        _make_v2_report(v2_level, config_digest=stg_v2.config_digest, diarizer_mode="none", approval_origin="manual"),
        confirm_human=True, reason="v2承認", criteria_path=criteria, activate=True, now=NOW_BASE + 5,
    )
    assert engine_v1.approved(site_root) == manifest
    assert approval.check_v2_readiness(site_root, criteria_path=criteria, now=NOW_BASE + 10).ready is True

    # 3. 訪問記録の自動保存（#435）と非会話メモのクラウド互換、会話由来記録のクラウド除外
    actor = records.create(db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]}, actor=None, registry=REGISTRY)["staff_id"]
    patient = records.create(db, "patient", {"name": "合成 良子", "phone": "0"}, actor=actor, registry=REGISTRY)["patient_id"]
    links.link(db, patient, 31, actor=actor)
    _set_flag(db, audio.ENABLED_KEY, True, actor)
    _set_flag(db, pipeline.ENABLED, True, actor)

    visit_memo = _create_visit(db, actor, patient, start_time="13:00")
    memo_id = homecare_memos.add(db, visit_memo, "手入力の通常訪問メモです。", actor=actor)["memo_id"]
    with transaction(db):
        homecare_store.audit(db, actor, "inference.request", memo_id, None, {"purpose": memo_draft.CODE})
        memo_req = db.execute("SELECT last_insert_rowid()").fetchone()[0]
        homecare_store.audit(db, actor, "inference.result", memo_id, None, {"request": memo_req, "state": "done"})
        rec = records_reports.create_tx(
            db,
            {"visit_id": visit_memo, "patient_id": patient, "guidance": "初回自動保存の下書き", "patient_specific": "個別確認1"},
            actor=actor,
            inference_request=[{"request": memo_req, "fields": {"guidance": "accepted"}}],
        )
        # 2回目自動保存（version 1 -> 2）と旧版衝突拒否（#435 楽観排他）
        rec2 = records_reports.update_tx(
            db,
            rec["record_id"],
            {"guidance": "2回目自動保存の下書き", "patient_specific": "個別確認1"},
            expected_version=1,
            actor=actor,
        )
        with pytest.raises(Conflict):
            records_reports.update_tx(
                db,
                rec["record_id"],
                {"guidance": "古い版での上書き", "patient_specific": "個別確認1"},
                expected_version=1,
                actor=actor,
            )
        confirmed = records_reports.confirm_tx(db, REGISTRY, rec2["record_id"], expected_version=2, actor=actor)

    assert confirmed["status"] == "confirmed"
    # 非会話メモのみの確定記録はクラウド短縮の対象として維持される
    cloud_memo = transcript_sources.filter_for_cloud_or_share(
        db, confirmed["record_id"], {"guidance": "2回目自動保存の下書き", "consultation": "", "points": ""},
        destination="cloud_shorten",
    )
    assert cloud_memo["allowed"] is True and cloud_memo["excluded_count"] == 0

    # 会話候補を1度でも投入した記録はクラウド送信から除外される
    visit_conv = _create_visit(db, actor, patient, start_time="14:00")
    with transaction(db):
        conv_rec = records_reports.create_tx(
            db,
            {"visit_id": visit_conv, "patient_id": patient, "guidance": "会話下書き由来の指導", "patient_specific": "個別確認2"},
            actor=actor,
        )
        records_reports.confirm_tx(db, REGISTRY, conv_rec["record_id"], expected_version=1, actor=actor)
        transcript_sources.record_provenance_tx(
            db, patient_id=patient, visit_id=visit_conv, target_kind="record", target_id=conv_rec["record_id"],
            target_version=2, field="guidance", origin_kind="conversation_draft", actor=actor,
            excerpt="会話下書き由来の指導",
        )
    cloud_conv = transcript_sources.filter_for_cloud_or_share(
        db, conv_rec["record_id"], {"guidance": "会話下書き由来の指導"}, destination="cloud_shorten",
    )
    assert cloud_conv["allowed"] is False and cloud_conv["fields"]["guidance"] == ""

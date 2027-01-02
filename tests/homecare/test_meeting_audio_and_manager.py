"""会議録音統合（0091）・会議ローカル要約（core.meeting_summary）・統合録音管理クエリ（homecare_audio_manager）の合成検証。

完全合成の台帳・合成 PCM・スタブのみを使用し、実データ・外部通信・ローカルLLM実行は一切行わない。
"""
from __future__ import annotations

import base64
from dataclasses import replace
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import sys
import tempfile
import time
from types import SimpleNamespace
from urllib.parse import quote

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "mcs") not in sys.path:
    sys.path.insert(0, str(ROOT / "mcs"))
import _mcs_path  # noqa: E402,F401

import homecare_api  # noqa: E402
import homecare_audio as audio  # noqa: E402
import homecare_audio_consent as consent  # noqa: E402
import homecare_audio_manager as manager  # noqa: E402
import homecare_audio_retention as retention  # noqa: E402
import homecare_catalog  # noqa: E402
import homecare_inference_contract as inf_contract  # noqa: E402
import homecare_inference_runs as inf_runs  # noqa: E402
import homecare_links as links  # noqa: E402
import homecare_meeting_summary as meeting_summary  # noqa: E402
import homecare_meetings as meetings  # noqa: E402
import homecare_modules  # noqa: E402
import homecare_records as records  # noqa: E402
import homecare_schema_contract as schema_contract  # noqa: E402
import homecare_store as store  # noqa: E402
import homecare_team as team  # noqa: E402
import local_chat_homecare as http  # noqa: E402
import homecare_transcript_curation as curation  # noqa: E402
import homecare_transcript_projections as projections  # noqa: E402
import homecare_transcription as transcription  # noqa: E402
import homecare_transcription_engine as engine  # noqa: E402
import homecare_visits as visits  # noqa: E402
from homecare_schema_contract import APPEND_ONLY, Table  # noqa: E402
from homecare_store import Conflict, transaction  # noqa: E402

TAG_A = "a" * 32
TAG_B = "b" * 32
DIGEST64 = "1" * 64


def _extended_core():
    """親が homecare_tables / homecare_modules / homecare_settings へ配線した想定の CORE 定義。"""
    return replace(
        homecare_modules.CORE,
        tables={**homecare_modules.CORE.tables, "meeting_audio_refusals": Table(APPEND_ONLY)},
        settings={**homecare_modules.CORE.settings, meeting_summary.SETTING: meeting_summary.SETTING_DECLARATION},
        api=SimpleNamespace(INFERENCES={meeting_summary.CODE: meeting_summary.PURPOSE}),
    )


def _registry_with_meeting_summary():
    """core.meeting_summary と職種モジュールを併載したテスト用 Registry。"""
    reg = homecare_catalog.registry(["pharmacy"])
    reg.inferences = {**reg.inferences, meeting_summary.CODE: meeting_summary.PURPOSE}
    reg.modules = (
        replace(
            reg.modules[0],
            settings={**reg.modules[0].settings, meeting_summary.SETTING: meeting_summary.SETTING_DECLARATION},
        ),
        *reg.modules[1:],
    )
    return reg


def _pcm(samples: int = 16000, fill: int = 7) -> str:
    return base64.b64encode(bytes([fill]) * (samples * 2)).decode("ascii")


def _session(staff_id: int, tag: str = TAG_A) -> dict:
    return {"staff_id": staff_id, "resident": True, "auth_method": "session", "session_tag": tag}


def _enable_setting(db, key: str, actor: int, value: bool = True) -> None:
    row = db.execute("SELECT setting_id FROM homecare_settings WHERE key=?", (key,)).fetchone()
    val = "true" if value else "false"
    now = time.time()
    if row is None:
        db.execute(
            "INSERT INTO homecare_settings(key,module,value_json,updated_by,updated_at,created_at) "
            "VALUES(?,'core',?,?,?,?)",
            (key, val, actor, now, now),
        )
    else:
        db.execute(
            "UPDATE homecare_settings SET value_json=?,version=version+1,updated_by=?,updated_at=? "
            "WHERE setting_id=?",
            (val, actor, now, row["setting_id"]),
        )


def _seed_world(tmp_path: Path):
    reg = _registry_with_meeting_summary()
    db_path = tmp_path / "homecare.db"
    db = store.connect(db_path, reg.modules)
    admin = records.create(
        db, "staff",
        {"name": "合成 管理者", "admin": True, "qualifications": ["pharmacy.pharmacist"]},
        actor=None, registry=reg,
    )["staff_id"]
    staff2 = records.create(
        db, "staff",
        {"name": "合成 担当二", "qualifications": ["pharmacy.pharmacist"]},
        actor=admin, registry=reg,
    )["staff_id"]
    p1 = records.create(
        db, "patient",
        {"name": "合成 花子", "kana": "ゴウセイ ハナコ", "phone": "000-0000-0001"},
        actor=admin, registry=reg,
    )["patient_id"]
    p2 = records.create(
        db, "patient",
        {"name": "合成 次郎", "kana": "ゴウセイ ジロウ", "phone": "000-0000-0002"},
        actor=admin, registry=reg,
    )["patient_id"]
    links.link(db, p1, 101, actor=admin)
    links.link(db, p2, 202, actor=admin)
    with transaction(db):
        _enable_setting(db, audio.ENABLED_KEY, admin, True)
        _enable_setting(db, transcription.ENABLED, admin, True)
    with audio.consent_change(db, reg):
        c1, _ = consent.record_tx(
            db, p1, {"explained_on": visits.site_today(), "recipient": "self", "recording": "agreed"},
            expected_version=0, actor=admin,
        )
        c2, _ = consent.record_tx(
            db, p2, {"explained_on": visits.site_today(), "recipient": "family", "recording": "agreed"},
            expected_version=0, actor=admin,
        )
    return db, reg, admin, staff2, p1, p2, c1["consent_id"], c2["consent_id"]


def _create_meeting(db, reg, patient_id: int, actor: int, *, staff_ids=None, day=None, kind="core.discharge_conference"):
    with transaction(db):
        return meetings.create_tx(
            db, reg, patient_id,
            {
                "kind": kind,
                "meeting_date": day or visits.site_today(),
                "start_time": "14:00",
                "end_time": "15:00",
                "place": "合成病院 会議室",
                "staff_ids": [actor] if staff_ids is None else list(staff_ids),
            },
            actor=actor,
        )


def _create_visit(db, reg, patient_id: int, actor: int, *, day=None, start_time="10:00"):
    return visits.create(
        db, reg,
        {
            "patient_id": patient_id,
            "staff_id": actor,
            "kind": "pharmacy.home_visit",
            "visit_date": day or visits.site_today(),
            "start_time": start_time,
            "status": "planned",
        },
        actor=actor,
    )


def _insert_transcript(db, audio_id: int, lines: list[str], *, state: str = "ready", version: int = 1):
    now = time.time()
    a_row = db.execute("SELECT version,samples FROM visit_audio WHERE audio_id=?", (audio_id,)).fetchone()
    seg_count = len(lines) if state == "ready" else 0
    with transaction(db):
        db.execute(
            "INSERT INTO visit_transcripts(audio_id,version,audio_version,model_digest,state,segment_count,"
            "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
            (audio_id, version, a_row["version"], DIGEST64, state, seg_count, now, now),
        )
        if state == "ready":
            step = max(1, a_row["samples"] // max(1, len(lines)))
            for idx, text in enumerate(lines):
                s0 = idx * step
                s1 = min(a_row["samples"], (idx + 1) * step) if idx + 1 < len(lines) else a_row["samples"]
                if s1 <= s0:
                    s1 = s0 + 1
                db.execute(
                    "INSERT INTO visit_transcript_segments(audio_id,n,start_sample,end_sample,text) "
                    "VALUES(?,?,?,?,?)",
                    (audio_id, idx, s0, s1, text),
                )


def _audio_files(db) -> list[str]:
    root = audio.root_for(db)
    if not root.exists():
        return []
    return [name for name in sorted(os.listdir(root)) if name != ".ledger-mark"]


# ---- 1. Migration 0091: forward upgrade, FK survival across all 7 child tables, schema contract ----

def test_migration_0091_forward_upgrade_preserves_all_child_fks_and_passes_contract(tmp_path):
    core_dir = homecare_modules.CORE.migrations
    staged = tmp_path / "core_0090"
    staged.mkdir()
    for sql_file in sorted(core_dir.glob("*.sql")):
        if int(sql_file.name[:4]) <= 90:
            shutil.copy(sql_file, staged / sql_file.name)

    reg_old = homecare_catalog.registry(["pharmacy"])
    old_modules = (replace(homecare_modules.CORE, migrations=staged), *reg_old.modules[1:])
    upgraded_path = tmp_path / "upgraded.db"
    db = store.connect(upgraded_path, old_modules)
    try:
        admin = records.create(
            db, "staff",
            {"name": "合成 管理者", "admin": True, "qualifications": ["pharmacy.pharmacist"]},
            actor=None, registry=reg_old,
        )["staff_id"]
        patient = records.create(
            db, "patient", {"name": "合成 太郎", "phone": "0"}, actor=admin, registry=reg_old,
        )["patient_id"]
        visit = _create_visit(db, reg_old, patient, admin)
        now = time.time()
        with transaction(db):
            c_id = db.execute(
                "INSERT INTO audio_consents(patient_id,version,explained_on,recipient,recording,actor,created_at) "
                "VALUES(?,1,?,'self','agreed',?,?)",
                (patient, visits.site_today(), admin, now),
            ).lastrowid
            a_id = db.execute(
                "INSERT INTO visit_audio(visit_id,patient_id,consent_id,actor,visit_date,session_tag,state,"
                "samples,storage_key,created_at,updated_at,delete_after) "
                "VALUES(?,?,?,?,?,?,'sealed',16000,?,?,?,?)",
                (visit["visit_id"], patient, c_id, admin, visits.site_today(), TAG_A, "c" * 32, now, now, now + 86400),
            ).lastrowid
            db.execute(
                "INSERT INTO visit_transcripts(audio_id,version,audio_version,model_digest,state,segment_count,"
                "created_at,updated_at) VALUES(?,1,1,?,'ready',1,?,?)",
                (a_id, DIGEST64, now, now),
            )
            raw_text = "退院後の予定を確認しました。"
            db.execute(
                "INSERT INTO visit_transcript_segments(audio_id,n,start_sample,end_sample,text) "
                "VALUES(?,0,0,16000,?)",
                (a_id, raw_text),
            )
            db.execute(
                "INSERT INTO visit_transcript_jobs(audio_id,audio_version,recording_consent_id,config_digest,"
                "diarizer_mode,stage,diarization_state,updated_at) VALUES(?,1,?,?,'none','done','none',?)",
                (a_id, c_id, DIGEST64, now),
            )
            mark_id = db.execute(
                "INSERT INTO visit_audio_marks(audio_id,visit_id,patient_id,sample_offset,received_samples,"
                "operation_id,label,actor,created_at) VALUES(?,?,?,8000,16000,'op-mark-0001','要点',?,?)",
                (a_id, visit["visit_id"], patient, admin, now),
            ).lastrowid
            db.execute(
                "INSERT INTO visit_transcript_reviews(staff_id,patient_id,visit_id,audio_id,transcript_version,"
                "state,last_segment_n,last_mark_id,version,created_at,updated_at) "
                "VALUES(?,?,?,?,1,'reviewed',0,?,1,?,?)",
                (admin, patient, visit["visit_id"], a_id, mark_id, now, now),
            )
            d_id = db.execute(
                "INSERT INTO visit_transcript_diarizations(audio_id,transcript_version,diarization_version,"
                "config_digest,state,segment_count,version,created_at,updated_at) "
                "VALUES(?,1,1,?,'ready',1,1,?,?)",
                (a_id, DIGEST64, now, now),
            ).lastrowid
            db.execute(
                "INSERT INTO visit_transcript_speaker_spans(diarization_id,audio_id,segment_n,char_start,char_end,"
                "start_sample,end_sample,speaker_label,kind,candidates_json) "
                "VALUES(?,?,0,0,?,?,16000,'S1','single','[]')",
                (d_id, a_id, len(raw_text), 0),
            )
            db.execute(
                "INSERT INTO visit_transcript_speaker_roles(audio_id,visit_id,patient_id,transcript_version,"
                "speaker_label,role,display_name,operation_id,version,actor,created_at) "
                "VALUES(?,?,?,1,'S1','patient','本人','op-role-0001',1,?,?)",
                (a_id, visit["visit_id"], patient, admin, now),
            )
            db.execute(
                "INSERT INTO visit_transcript_segment_speakers(audio_id,visit_id,patient_id,transcript_version,"
                "segment_n,char_start,char_end,speaker_label,role,operation_id,version,actor,created_at) "
                "VALUES(?,?,?,1,0,0,?,'S1','patient','op-segsp-0001',1,?,?)",
                (a_id, visit["visit_id"], patient, len(raw_text), admin, now),
            )
            orig_digest = curation.original_span_digest(raw_text, 0, len(raw_text))
            db.execute(
                "INSERT INTO visit_transcript_corrections(audio_id,visit_id,patient_id,transcript_version,"
                "segment_n,char_start,char_end,original_digest,action,corrected_text,operation_id,version,actor,created_at) "
                "VALUES(?,?,?,1,0,0,?,?,'correct','退院後の日程を確認しました。','op-corr-0001',1,?,?)",
                (a_id, visit["visit_id"], patient, len(raw_text), orig_digest, admin, now),
            )
    finally:
        db.close()

    # 0091 へ前進マイグレーションを実行
    reg_new = homecare_catalog.registry(["pharmacy"])
    upgraded = store.connect(upgraded_path, reg_new.modules)
    fresh = store.connect(tmp_path / "fresh.db", reg_new.modules)
    try:
        assert upgraded.execute("PRAGMA foreign_key_check").fetchall() == []
        row = upgraded.execute("SELECT audio_id,visit_id,meeting_id,state FROM visit_audio").fetchone()
        assert (row["audio_id"], row["visit_id"], row["meeting_id"], row["state"]) == (a_id, visit["visit_id"], None, "sealed")
        # 全7子テーブルの行がそのまま参照整合性を維持していること
        for child_table in (
            "visit_transcripts", "visit_audio_marks", "visit_transcript_reviews",
            "visit_transcript_diarizations", "visit_transcript_speaker_roles",
            "visit_transcript_segment_speakers", "visit_transcript_corrections",
        ):
            assert upgraded.execute(f"SELECT count(*) FROM {child_table}").fetchone()[0] == 1

        # visit_id と meeting_id の排他 CHECK（両方 NULL / 両方 NOT NULL は拒否）
        m = _create_meeting(upgraded, reg_new, patient, admin)
        for bad_visit, bad_meeting in ((None, None), (visit["visit_id"], m["meeting_id"])):
            raised = False
            try:
                with transaction(upgraded):
                    upgraded.execute(
                        "INSERT INTO visit_audio(visit_id,meeting_id,patient_id,consent_id,actor,visit_date,"
                        "session_tag,state,storage_key,created_at,updated_at,delete_after) "
                        "VALUES(?,?,?,?,?,?,?,'sealed',?,?,?,?)",
                        (bad_visit, bad_meeting, patient, c_id, admin, visits.site_today(), TAG_A,
                         "d" * 32, now, now, now + 86400),
                    )
            except sqlite3.IntegrityError:
                raised = True
            assert raised, f"CHECK failed to reject ({bad_visit}, {bad_meeting})"

        # meeting_audio_refusals の APPEND_ONLY トリガー確認
        with transaction(upgraded):
            upgraded.execute(
                "INSERT INTO meeting_audio_refusals(meeting_id,patient_id,actor,created_at) VALUES(?,?,?,?)",
                (m["meeting_id"], patient, admin, now),
            )
        for sql in (
            "UPDATE meeting_audio_refusals SET actor=1",
            "DELETE FROM meeting_audio_refusals",
        ):
            raised = False
            try:
                with transaction(upgraded):
                    upgraded.execute(sql)
            except sqlite3.IntegrityError as exc:
                raised = "append_only" in str(exc)
            assert raised, f"append_only trigger did not fire for: {sql}"

        # schema_contract lint と fresh == upgraded スキーマ一致
        extended_modules = (_extended_core(), *reg_new.modules[1:])
        assert schema_contract.lint_migration_files(extended_modules) == []
        assert schema_contract.lint_tables(upgraded, extended_modules) == []
        assert schema_contract.schema_dump(fresh) == schema_contract.schema_dump(upgraded)
    finally:
        upgraded.close()
        fresh.close()


# ---- 2. Conference recording full lifecycle + retention + transcription ----

def test_meeting_recording_lifecycle_refusal_revoke_and_transcription(tmp_path):
    db, reg, admin, staff2, p1, _p2, c1, _c2 = _seed_world(tmp_path)
    try:
        m = _create_meeting(db, reg, p1, admin, staff_ids=[admin])
        mid = m["meeting_id"]

        # 会議日違い -> not_today
        past_m = _create_meeting(db, reg, p1, admin, staff_ids=[admin], day="2020-01-01")
        st_past = audio.meeting_status(db, past_m["meeting_id"], actor_context=_session(admin), transcription_ready=True)
        assert st_past["blocked"] == "not_today" and not st_past["can_start"]

        # 出席者未登録 -> unassigned / 非出席者 -> not_assigned / 未サインイン -> auth_required
        empty_m = _create_meeting(db, reg, p1, admin, staff_ids=[])
        assert audio.meeting_status(db, empty_m["meeting_id"], actor_context=_session(admin), transcription_ready=True)["caller_blocked"] == "unassigned"
        assert audio.meeting_status(db, mid, actor_context=_session(staff2), transcription_ready=True)["caller_blocked"] == "not_assigned"
        assert audio.meeting_status(db, mid, actor_context=None, transcription_ready=True)["caller_blocked"] == "auth_required"
        assert audio.meeting_status(db, mid, actor_context=_session(admin), transcription_ready=False)["blocked"] == "transcription_not_ready"

        # 開始可能
        st = audio.meeting_status(db, mid, actor_context=_session(admin), transcription_ready=True)
        assert st["can_start"] is True
        assert st["meeting_id"] == mid and st["patient_id"] == p1 and st["patient_name"] == "合成 花子"
        assert st["meeting_kind"] == "core.discharge_conference" and st["meeting_version"] == 1

        # 録音開始 -> PCM追加 -> 同一片再送（べき等） -> 停止
        t0 = time.time()
        with transaction(db):
            seg = audio.start_meeting_tx(
                db, reg, mid, st["meeting_version"], c1,
                actor=admin, actor_context=_session(admin), now=t0, transcription_ready=True,
            )
        aid = seg["audio_id"]
        assert seg["visit_id"] is None and seg["meeting_id"] == mid and seg["state"] == "recording"
        assert "storage_key" not in seg and len(_audio_files(db)) == 1
        assert stat.S_IMODE(audio.root_for(db).stat().st_mode) == 0o700

        # 同じ端末（session_tag）で別訪問の同時録音は audio_busy で拒否
        v1 = _create_visit(db, reg, p1, admin)
        orig_ready = transcription.ready
        transcription.ready = lambda _db, **kw: True
        try:
            busy_raised = False
            try:
                with transaction(db):
                    audio.start_tx(
                        db, v1["visit_id"], actor=admin, actor_context=_session(admin),
                        expected_version=v1["version"], consent_id=c1, now=t0 + 1,
                    )
            except Conflict as exc:
                busy_raised = str(exc) == "audio_busy"
            assert busy_raised
        finally:
            transcription.ready = orig_ready

        p0 = _pcm(16000, 3)
        with transaction(db):
            r0 = audio.piece_meeting_tx(db, mid, aid, 0, p0, actor=admin, actor_context=_session(admin), now=t0 + 1)
            r0_dup = audio.piece_meeting_tx(db, mid, aid, 0, p0, actor=admin, actor_context=_session(admin), now=t0 + 1.2)
            r1 = audio.piece_meeting_tx(db, mid, aid, 1, _pcm(8000, 4), actor=admin, actor_context=_session(admin), now=t0 + 2)
        assert r0 == r0_dup == {"audio_id": aid, "next_seq": 1, "seconds": 1}
        assert r1 == {"audio_id": aid, "next_seq": 2, "seconds": 1}

        with transaction(db):
            stopped = audio.stop_meeting_tx(
                db, mid, aid, 1, actor=admin, actor_context=_session(admin), reason="stopped", now=t0 + 2.5,
            )
        assert stopped["state"] == "sealed" and stopped["has_gap"] is False and stopped["samples"] == 24000

        # 会議文字起こしキュー登録・v1 実行・segments/clip/meeting_transcript の確認
        fake_manifest = {"engine_sha256": "a" * 64, "model_sha256": "b" * 64}
        orig_approved = engine.approved
        orig_command = engine.command
        orig_transcribe = engine.transcribe
        engine.approved = lambda root=None: fake_manifest
        engine.command = lambda root, manifest: ["synthetic-asr"]
        engine.transcribe = lambda pcm, argv, deadline, current, launch_guard=None: [
            {"n": 0, "start_sample": 0, "end_sample": 12000, "text": "退院予定日は5月12日に決まりました。"},
            {"n": 1, "start_sample": 12000, "end_sample": 24000, "text": "訪問日程は週2回で調整します。"},
        ]
        try:
            with transaction(db):
                queued = transcription.enqueue_meeting_tx(
                    db, mid, aid, actor=admin, actor_context=_session(admin),
                )
            assert queued == {"audio_id": aid, "meeting_id": mid, "queued": True}
            transcription.run_one(db)

            mt = transcription.meeting_transcript(db, mid, actor=admin, actor_context=_session(admin))
            assert mt["meeting_id"] == mid and len(mt["recordings"]) == 1
            rec = mt["recordings"][0]
            assert rec["state"] == "ready" and rec["segment_count"] == 2 and rec["playable"] is True

            segs_m = transcription.segments(db, None, aid, rec["version"], meeting_id=mid)
            segs_auto = transcription.segments(db, None, aid, rec["version"])
            assert len(segs_m) == 2 and segs_m == segs_auto
            clip = transcription.clip(db, aid, rec["version"], 0, meeting_id=mid)
            assert clip["start_sample"] == 0 and clip["end_sample"] == 12000 and len(base64.b64decode(clip["pcm"])) == 24000
        finally:
            engine.approved = orig_approved
            engine.command = orig_command
            engine.transcribe = orig_transcribe

        # 会議録音拒否（refuse_meeting_tx）: ledger_mark増加 + 会議音声のみ削除、訪問音声は保持
        orig_ready2 = transcription.ready
        transcription.ready = lambda _db, **kw: True
        try:
            with transaction(db):
                v_seg = audio.start_tx(
                    db, v1["visit_id"], actor=admin, actor_context=_session(admin),
                    expected_version=v1["version"], consent_id=c1, now=t0 + 5,
                )
                audio.piece_tx(db, v1["visit_id"], v_seg["audio_id"], 0, _pcm(16000, 5),
                               actor=admin, actor_context=_session(admin), now=t0 + 6)
                audio.stop_tx(db, v1["visit_id"], v_seg["audio_id"], 0, actor=admin, actor_context=_session(admin, TAG_A), reason="stopped", now=t0 + 6.5)
        finally:
            transcription.ready = orig_ready2

        mark_before = audio.ledger_mark(db)
        with audio.consent_change(db, reg):
            refused_res = audio.refuse_meeting_tx(db, reg, mid, actor=admin, actor_context=_session(admin), now=t0 + 10)
        assert refused_res["refused"] is True and refused_res["deleted_audio_ids"] == [aid]
        assert audio.ledger_mark(db) == mark_before + 1
        assert retention.purge_ids(db, refused_res["deleted_audio_ids"], now=t0 + 10) == 0
        assert db.execute("SELECT state,deleted_reason,purged_at FROM visit_audio WHERE audio_id=?", (aid,)).fetchone()["deleted_reason"] == "refused"
        assert db.execute("SELECT state FROM visit_audio WHERE audio_id=?", (v_seg["audio_id"],)).fetchone()["state"] == "sealed"
        assert len(_audio_files(db)) == 1  # 訪問の音声だけ残る

        # 別会議を録音後、患者の録音同意取消しで訪問＋会議の音声が同時に消去されること
        m2 = _create_meeting(db, reg, p1, admin, staff_ids=[admin])
        with transaction(db):
            m2_seg = audio.start_meeting_tx(
                db, reg, m2["meeting_id"], m2["version"], c1,
                actor=admin, actor_context=_session(admin), now=t0 + 20, transcription_ready=True,
            )
            audio.piece_meeting_tx(db, m2["meeting_id"], m2_seg["audio_id"], 0, _pcm(16000, 6),
                                   actor=admin, actor_context=_session(admin), now=t0 + 21)
            audio.stop_meeting_tx(db, m2["meeting_id"], m2_seg["audio_id"], 0,
                                  actor=admin, actor_context=_session(admin), reason="stopped", now=t0 + 21.5)
        assert len(_audio_files(db)) == 2
        with audio.consent_change(db, reg):
            consent.revoke_tx(db, p1, revoked_on=visits.site_today(), expected_version=1, actor=admin)
            deleted = retention.discard_tx(db, reason="revoked", patient_id=p1, actor=admin, registry=reg, now=t0 + 25)
        assert set(deleted) == {v_seg["audio_id"], m2_seg["audio_id"]}
        assert retention.purge_ids(db, deleted, now=t0 + 25) == 0
        assert _audio_files(db) == []

        # 期限切れ一括パージでも会議音声が訪問音声と同様に削除されること
        with audio.consent_change(db, reg):
            c1_new, _ = consent.record_tx(
                db, p1, {"explained_on": visits.site_today(), "recipient": "self", "recording": "agreed"},
                expected_version=2, actor=admin,
            )
        m3 = _create_meeting(db, reg, p1, admin, staff_ids=[admin])
        with transaction(db):
            m3_seg = audio.start_meeting_tx(
                db, reg, m3["meeting_id"], m3["version"], c1_new["consent_id"],
                actor=admin, actor_context=_session(admin), now=1000.0, transcription_ready=True,
            )
            audio.piece_meeting_tx(db, m3["meeting_id"], m3_seg["audio_id"], 0, _pcm(16000, 2),
                                   actor=admin, actor_context=_session(admin), now=1001.0)
            audio.stop_meeting_tx(db, m3["meeting_id"], m3_seg["audio_id"], 0,
                                  actor=admin, actor_context=_session(admin), reason="stopped", now=1001.5)
        purged = retention.purge(db, registry=reg, now=1000.0 + 31 * 86400)
        assert purged["expired"] == 1 and purged["removed"] == 1 and _audio_files(db) == []
    finally:
        db.close()


# ---- 3. core.meeting_summary local-only contract & quote/number grounding ----

def test_meeting_summary_local_only_contract_and_grounding(tmp_path):
    # ローカル限定・既定OFF・contract適合
    assert meeting_summary.CODE == "core.meeting_summary"
    assert meeting_summary.SETTING == "core.inference.meeting_summary"
    assert meeting_summary.SETTING_DECLARATION["default"] is False
    assert meeting_summary.PURPOSE.cloud_read is None
    declared = inf_contract.declarations(_extended_core())
    assert declared == {meeting_summary.CODE: meeting_summary.PURPOSE}

    # 職種中立性（core 配下の対象ファイルに禁止語が無いこと）
    forbidden = ("薬剤師", "薬局", "pharmacy")
    for rel in (
        "mcs/homecare/core/homecare_meeting_summary.py",
        "mcs/homecare/core/homecare_audio_manager.py",
        "mcs/homecare/core/homecare_audio.py",
        "mcs/homecare/core/homecare_audio_retention.py",
        "mcs/homecare/core/homecare_transcription.py",
    ):
        text = (ROOT / rel).read_text(encoding="utf-8").lower()
        for word in forbidden:
            assert word.lower() not in text, f"Forbidden term {word!r} found in {rel}"

    db, reg, admin, _staff2, p1, _p2, c1, _c2 = _seed_world(tmp_path)
    try:
        m = _create_meeting(db, reg, p1, admin, staff_ids=[admin])
        t0 = time.time()
        with transaction(db):
            seg = audio.start_meeting_tx(
                db, reg, m["meeting_id"], m["version"], c1,
                actor=admin, actor_context=_session(admin), now=t0, transcription_ready=True,
            )
            audio.piece_meeting_tx(db, m["meeting_id"], seg["audio_id"], 0, _pcm(16000, 1),
                                   actor=admin, actor_context=_session(admin), now=t0 + 1)
            audio.stop_meeting_tx(db, m["meeting_id"], seg["audio_id"], 0,
                                  actor=admin, actor_context=_session(admin), reason="stopped", now=t0 + 1.5)
        lines = [
            "退院予定日は5月12日に決まりました。",
            "家族へ緊急連絡先を伝えました。",
            "訪問は週2回で調整します。",
            "段差の解消が必要か確認しますか？",
            "いえ、さっきの時刻は間違いです。",
        ]
        _insert_transcript(db, seg["audio_id"], lines)

        prepared = meeting_summary.prepare(db, m["meeting_id"], allowed={101})
        assert prepared["patient_id"] == p1 and len(prepared["parts"]) == 1
        part = prepared["parts"][0]
        assert len(meeting_summary.PURPOSE.prompt_text(part)) <= meeting_summary.PURPOSE.max_chars

        # 根拠に無い語の言い換え + 正当項目（抜き出し） + 根拠外数値 + 捏造引用 + 否定反転 + 問いのみ
        answer = {
            "fields": [
                {
                    "field": "decided",
                    "text": "退院予定日は5月12日に決定。",
                    "refs": [{"turn": 0, "quote": lines[0]}],
                },
                {
                    "field": "conveyed",
                    "text": "家族へ緊急連絡先を伝えました",
                    "refs": [{"turn": 1, "quote": lines[1]}],
                },
                {
                    # 根拠外数値（2 -> 5）は言い換えを使わず、引用した原文を載せること
                    "field": "next_steps",
                    "text": "訪問は週5回で調整する。",
                    "refs": [{"turn": 2, "quote": lines[2]}],
                },
                {
                    # 捏造引用は拒否されること
                    "field": "overview",
                    "text": "退院後に毎日訪問する。",
                    "refs": [{"turn": 2, "quote": "存在しない発言です。"}],
                },
                {
                    # 否定の反転も言い換えを使わず、引用した原文を載せること
                    "field": "issues",
                    "text": "退院予定日は5月12日に決まっていない。",
                    "refs": [{"turn": 0, "quote": lines[0]}],
                },
                {
                    # 問いかけのみは拒否されること
                    "field": "issues",
                    "text": "段差の解消を確認する。",
                    "refs": [{"turn": 3, "quote": lines[3]}],
                },
            ]
        }
        accepted = meeting_summary.accept(part, answer)
        assert [(f["field"], f["text"], f["verbatim"]) for f in accepted["fields"]] == [
            ("decided", lines[0], True),
            ("issues", lines[0], True),
            ("conveyed", "家族へ緊急連絡先を伝えました", False),
            ("next_steps", lines[2], True),
        ]
        assert [(ref["turn"], ref["start"], ref["end"], ref["quote"], ref["audio_id"])
                for f in accepted["fields"] for ref in f["refs"]] == [
            (n, 0, len(lines[n]), lines[n], seg["audio_id"]) for n in (0, 0, 1, 2)]
        merged = meeting_summary.merge([accepted, accepted])
        assert merged["fields"] == accepted["fields"]  # 重複排除

        # 範囲外患者では prepare が project_not_allowed で拒否
        out_of_scope = False
        try:
            meeting_summary.prepare(db, m["meeting_id"], allowed={999})
        except ValueError as exc:
            out_of_scope = str(exc) == "project_not_allowed"
        assert out_of_scope
    finally:
        db.close()


# ---- 4. homecare_audio_manager: unified list + detail + scope + auth + restored + offsite_excluded ----

def test_audio_manager_list_detail_scope_restored_and_offsite(tmp_path):
    db, reg, admin, staff2, p1, p2, c1, c2 = _seed_world(tmp_path)
    try:
        t0 = time.time()
        v1 = _create_visit(db, reg, p1, admin, start_time="09:00")
        v2 = _create_visit(db, reg, p2, staff2, start_time="11:00")
        m1 = _create_meeting(db, reg, p1, admin, staff_ids=[admin, staff2])

        orig_ready = transcription.ready
        transcription.ready = lambda _db, **kw: True
        try:
            with transaction(db):
                seg_v1 = audio.start_tx(
                    db, v1["visit_id"], actor=admin, actor_context=_session(admin, TAG_A),
                    expected_version=v1["version"], consent_id=c1, now=t0,
                )
                audio.piece_tx(db, v1["visit_id"], seg_v1["audio_id"], 0, _pcm(16000, 1),
                               actor=admin, actor_context=_session(admin, TAG_A), now=t0 + 1)
                audio.stop_tx(db, v1["visit_id"], seg_v1["audio_id"], 0, actor=admin, actor_context=_session(admin, TAG_A), reason="stopped", now=t0 + 1.5)

                seg_v2 = audio.start_tx(
                    db, v2["visit_id"], actor=staff2, actor_context=_session(staff2, TAG_B),
                    expected_version=v2["version"], consent_id=c2, now=t0 + 2,
                )
                audio.piece_tx(db, v2["visit_id"], seg_v2["audio_id"], 0, _pcm(16000, 2),
                               actor=staff2, actor_context=_session(staff2, TAG_B), now=t0 + 3)
                audio.stop_tx(db, v2["visit_id"], seg_v2["audio_id"], 0, actor=staff2, actor_context=_session(staff2, TAG_B), reason="stopped", now=t0 + 3.5)

                seg_m1 = audio.start_meeting_tx(
                    db, reg, m1["meeting_id"], m1["version"], c1,
                    actor=admin, actor_context=_session(admin, TAG_A), now=t0 + 4, transcription_ready=True,
                )
                audio.piece_meeting_tx(db, m1["meeting_id"], seg_m1["audio_id"], 0, _pcm(16000, 3),
                                       actor=admin, actor_context=_session(admin, TAG_A), now=t0 + 5)
                audio.stop_meeting_tx(db, m1["meeting_id"], seg_m1["audio_id"], 0,
                                      actor=admin, actor_context=_session(admin, TAG_A), reason="stopped", now=t0 + 5.5)
        finally:
            transcription.ready = orig_ready

        _insert_transcript(db, seg_v1["audio_id"], ["朝の体調は落ち着いています。"])
        _insert_transcript(db, seg_v2["audio_id"], ["別の患者の合成発言です。"])
        _insert_transcript(db, seg_m1["audio_id"], ["退院日は5月12日に決定しました。"])

        # 確認訂正を seg_v1 に追加
        with transaction(db):
            orig = "朝の体調は落ち着いています。"
            curation.add_correction_tx(
                db, patient_id=p1, visit_id=v1["visit_id"], audio_id=seg_v1["audio_id"],
                transcript_version=1, segment_n=0, char_start=0, char_end=len(orig),
                action="correct", corrected_text="朝の体調は安定しています。",
                original_digest=curation.original_span_digest(orig, 0, len(orig)),
                expected_version=0, operation_id="op-mgr-corr-01",
                actor=admin, actor_context=_session(admin, TAG_A),
            )
            _enable_setting(db, meeting_summary.SETTING, admin, True)

        # メモリ上の完了済みローカル要約ランを合成（Runs インスタンスと同じ形）
        _, revision = inf_runs._material(db, reg.inferences[meeting_summary.CODE], p1, m1["meeting_id"], None)
        live_runs = SimpleNamespace(
            lock=None,
            jobs={
                "tok-meeting-1": inf_runs.Run(
                    actor=admin, patient=p1, code=meeting_summary.CODE, target=m1["meeting_id"],
                    revision=revision, request=1, started=time.monotonic(), state="done",
                    value={"fields": [{"field": "decided", "label": "決まったこと", "text": "退院日は5月12日に決定。", "refs": []}],
                           "issues": [], "incomplete": False},
                    expires=time.monotonic() + 300,
                ),
            },
        )

        # 担当者本人の確認状態を1件保存する
        with transaction(db):
            projections.set_review_state_tx(
                db, staff_id=admin, patient_id=p1, visit_id=v1["visit_id"], audio_id=seg_v1["audio_id"],
                transcript_version=1, state="reviewed", expected_version=0, actor_context=_session(admin, TAG_A),
            )

        team.assign(db, reg, p1, admin, "pharmacy.primary_pharmacist", expected_assignments=[], actor=admin)
        audit_count_before_manager = db.execute("SELECT count(*) FROM audit_events").fetchone()[0]
        # 全体一覧（allowed=None）
        all_res = manager.list_recordings(
            db, registry=reg, allowed=None, actor=admin, actor_context=_session(admin),
            inference_runs=live_runs,
        )
        assert all_res["counts"]["total"] == 3
        assert all_res["counts"]["visit"] == 2 and all_res["counts"]["meeting"] == 1
        assert all_res["counts"]["ready"] == 3

        # 起動スコープ隔離（allowed={101} -> p1 のみ、p2 は一覧にも counts にも一切出ない）
        scoped = manager.list_recordings(
            db, registry=reg, allowed={101}, actor=admin, actor_context=_session(admin),
            inference_runs=live_runs,
        )
        assert scoped["counts"]["total"] == 2
        assert scoped["counts"]["visit"] == 1 and scoped["counts"]["meeting"] == 1
        assert {item["patient_id"] for item in scoped["items"]} == {p1}

        def recordings(query, *, allowed=None, headers=()):
            params = http._read_params("audio-recordings", query, search_headers=headers)
            return homecare_api.read(db, "audio-recordings", params, allowed=allowed, registry=reg,
                                     actor_context=_session(admin))

        mine = f"scope=mine&actor={admin}&limit=1&search=1"
        first = recordings(mine, headers=[quote("花子")])
        second = recordings(mine + "&offset=1", headers=[quote("花子")])
        assert first["matched"] == second["matched"] == first["counts"]["total"] == 2
        assert first["more"] and not second["more"]
        assert first["items"][0]["audio_id"] != second["items"][0]["audio_id"]
        assert {r["patient_id"] for r in first["items"] + second["items"]} == {p1}
        filtered = recordings(mine, headers=[quote("次郎")])
        assert filtered["matched"] == 0 and filtered["counts"]["total"] == 2
        empty = recordings(mine, allowed={202}, headers=[quote("合成")])
        assert empty["matched"] == empty["counts"]["total"] == 0 and not empty["items"]
        assert recordings(f"scope=person:{p2}&q={quote('次郎')}")["matched"] == 1
        for query in ["scope=mine", "scope=unknown", "search=1", "patient_scope=mine"]:
            with pytest.raises(ValueError):
                recordings(query)
        for query, headers in [("search=1&q=x", ["y"]), ("search=1", ["x", "y"]),
                               ("search=1", ["%zz"]), ("search=1", [""]), ("search=0", ["x"])]:
            with pytest.raises(ValueError):
                recordings(query, headers=headers)

        # context / query 絞り込み
        # サインインの無い一覧には、職員個人の確認状態を混ぜない。
        def review_states(result):
            return {item["audio_id"]: item["review_state"] for item in result["items"]}

        assert review_states(all_res)[seg_v1["audio_id"]] == "reviewed"
        unsigned = manager.list_recordings(db, registry=reg, allowed=None, actor=admin, inference_runs=live_runs)
        assert {item["review_state"] for item in unsigned["items"]} == {"unreviewed"}

        only_meetings = manager.list_recordings(
            db, registry=reg, allowed={101}, actor=admin, actor_context=_session(admin),
            context="meeting", query="退院前", inference_runs=live_runs,
        )
        assert len(only_meetings["items"]) == 1
        m_item = only_meetings["items"][0]
        assert m_item["context_kind"] == "meeting"
        assert m_item["meeting_id"] == m1["meeting_id"]
        assert m_item["attendee_ids"] == [admin, staff2]
        assert m_item["summary_status"] == "ready"
        assert m_item["summary_purpose"] == meeting_summary.CODE
        assert "5月12日" in m_item["summary_preview"]

        # 詳細照会: 範囲外は project_not_allowed、全体モードで不存在は not_found
        for aid_check, scope_arg, expected_err in (
            (seg_v2["audio_id"], {101}, "project_not_allowed"),
            (999999, None, "not_found"),
        ):
            err = None
            try:
                manager.get_recording_detail(
                    db, aid_check, registry=reg, allowed=scope_arg, actor=admin, actor_context=_session(admin),
                )
            except ValueError as exc:
                err = str(exc)
            assert err == expected_err

        # 詳細照会: 未サインイン時は文字本文・要約本文を露出しない
        unauth = manager.get_recording_detail(
            db, seg_v1["audio_id"], registry=reg, allowed={101}, actor_context=None,
        )
        assert unauth["transcript"]["auth_required"] is True and unauth["transcript"]["items"] == []
        assert unauth["summary"]["auth_required"] is True and unauth["summary"]["fields"] == []

        # 詳細照会: サインイン時は確認訂正済み本文と動的発見された訪問要約用途を返す
        v_detail = manager.get_recording_detail(
            db, seg_v1["audio_id"], registry=reg, allowed={101}, actor=admin, actor_context=_session(admin),
        )
        assert v_detail["transcript"]["auth_required"] is False
        assert len(v_detail["transcript"]["items"]) == 1
        seg0 = v_detail["transcript"]["items"][0]
        assert seg0["raw_text"] == "朝の体調は落ち着いています。"
        assert seg0["confirmed_text"] == "朝の体調は安定しています。"
        assert seg0["is_corrected"] is True
        assert v_detail["summary"]["purpose"] == "pharmacy.visit_conversation"
        assert v_detail["summary"]["target_id"] == v1["visit_id"]

        # 詳細照会（会議）: core.meeting_summary + live_runs の構造化項目 + 評価が承認済みなら can_start=True
        orig_readiness = manager._summary_readiness
        manager._summary_readiness = lambda *_args: "ready"
        try:
            m_detail = manager.get_recording_detail(
                db, seg_m1["audio_id"], registry=reg, allowed={101}, actor=admin, actor_context=_session(admin),
                inference_runs=live_runs,
            )
        finally:
            manager._summary_readiness = orig_readiness
        assert m_detail["recording"]["context_kind"] == "meeting"
        assert m_detail["summary"]["purpose"] == meeting_summary.CODE
        assert m_detail["summary"]["can_start"] is True
        assert m_detail["summary"]["unavailable_reason"] is None
        assert len(m_detail["summary"]["fields"]) == 1

        # restored(db) 保留: playable=False, can_start_summary=False, diarization_visible=False, 既確定文字は閲覧可能
        assert audio.hold_mark(db) is True
        assert audio.restored(db) is True
        restored_detail = manager.get_recording_detail(
            db, seg_m1["audio_id"], registry=reg, allowed={101}, actor=admin, actor_context=_session(admin),
            inference_runs=live_runs,
        )
        assert restored_detail["recording"]["playable"] is False
        assert restored_detail["recording"]["restored"] is True
        assert restored_detail["summary"]["can_start"] is False
        assert restored_detail["summary"]["blocked_reason"] == "restored"
        assert restored_detail["transcript"]["diarization_visible"] is False
        assert len(restored_detail["transcript"]["items"]) == 1  # 保存済み文字は引き続き読める

        # offsite_excluded の明示
        with transaction(db):
            db.execute("DELETE FROM visit_transcript_segments WHERE audio_id=?", (seg_v1["audio_id"],))
            db.execute(
                "UPDATE visit_transcripts SET state='offsite_excluded',segment_count=0,version=version+1 "
                "WHERE audio_id=?",
                (seg_v1["audio_id"],),
            )
        offsite_detail = manager.get_recording_detail(
            db, seg_v1["audio_id"], registry=reg, allowed={101}, actor=admin, actor_context=_session(admin),
        )
        assert offsite_detail["transcript"]["offsite_excluded"] is True
        assert offsite_detail["transcript"]["items"] == []
        assert offsite_detail["summary"]["can_start"] is False

        # 録音管理クエリは読取り専用であり、監査ログへ新規書き込みを一切行わないこと
        assert db.execute("SELECT count(*) FROM audit_events").fetchone()[0] == audit_count_before_manager
        # 音声・文字起こし・推論系の監査ログへ会話本文や患者氏名が一切書かれていないこと
        audit_dump = json.dumps(
            [
                dict(r)
                for r in db.execute(
                    "SELECT * FROM audit_events WHERE kind LIKE 'audio%' "
                    "OR kind LIKE 'transcription%' OR kind LIKE 'inference%'"
                )
            ],
            ensure_ascii=False,
        )
        for secret in ("合成 花子", "合成 次郎", "朝の体調は落ち着いています", "朝の体調は安定しています", "退院日は5月12日"):
            assert secret not in audit_dump, f"Sensitive text leaked into audio/transcript audit_events: {secret}"
    finally:
        db.close()


def _run_all():
    tests = [
        test_migration_0091_forward_upgrade_preserves_all_child_fks_and_passes_contract,
        test_meeting_recording_lifecycle_refusal_revoke_and_transcription,
        test_meeting_summary_local_only_contract_and_grounding,
        test_audio_manager_list_detail_scope_restored_and_offsite,
    ]
    for fn in tests:
        with tempfile.TemporaryDirectory() as tmp:
            fn(Path(tmp))
        print(f"PASS: {fn.__name__}")


if __name__ == "__main__":
    _run_all()


def test_a_meeting_recording_starts_only_when_it_can_be_turned_into_text(tmp_path, monkeypatch):
    db, reg, admin, _staff2, p1, _p2, c1, _c2 = _seed_world(tmp_path)
    try:
        meeting = _create_meeting(db, reg, p1, admin, staff_ids=[admin])
        asked = []

        def start(ready):
            monkeypatch.setattr(transcription, "ready", lambda _db, **kw: asked.append(kw) or ready)
            with transaction(db):
                return audio.start_meeting_tx(db, reg, meeting["meeting_id"], meeting["version"], c1,
                                              actor=admin, actor_context=_session(admin), now=time.time())

        with pytest.raises(Conflict, match="audio_not_allowed"):
            start(False)
        assert db.execute("SELECT count(*) FROM visit_audio").fetchone()[0] == 0
        assert start(True)["state"] == "recording"
        assert all(kw == {"meeting": True, "patient_id": p1} for kw in asked) and asked
    finally:
        db.close()


def test_meeting_checks_the_patients_usable_configuration_before_recording(tmp_path, monkeypatch):
    db, reg, admin, _staff2, p1, _p2, c1, _c2 = _seed_world(tmp_path)
    try:
        meeting = _create_meeting(db, reg, p1, admin, staff_ids=[admin])
        mid = meeting["meeting_id"]
        pipeline = transcription._pipeline_v2()
        active = SimpleNamespace(diarizer_mode="fluidaudio_diarizer")
        monkeypatch.setattr(pipeline, "resolve_active_config", lambda *_a, **_kw: (active, None))
        monkeypatch.setattr(pipeline, "find_approved_fallback_none", lambda *_a, **_kw: None)
        monkeypatch.setattr(engine, "approved", lambda _root: None)

        def block():
            return audio.meeting_status(db, mid, actor_context=_session(admin))["blocked"]

        # 録音に同意済みでも、話者分離の同意も分離なし構成もなければ文字にできない。
        assert block() == "transcription_not_ready"
        with pytest.raises(Conflict, match="audio_not_allowed"):
            with transaction(db):
                audio.start_meeting_tx(db, reg, mid, meeting["version"], c1,
                                       actor=admin, actor_context=_session(admin))
        assert db.execute("SELECT count(*) FROM visit_audio").fetchone()[0] == 0
        # 会議では旧方式の承認、または独立に承認した分離なし構成が使える。
        monkeypatch.setattr(engine, "approved", lambda _root: {"engine": DIGEST64})
        assert block() is None
        monkeypatch.setattr(engine, "approved", lambda _root: None)
        fallback = SimpleNamespace(diarizer_mode="none", config_digest=DIGEST64)
        monkeypatch.setattr(pipeline, "find_approved_fallback_none", lambda *_a, **_kw: (fallback, None))
        assert block() is None
        with transaction(db):
            started = audio.start_meeting_tx(db, reg, mid, meeting["version"], c1,
                                             actor=admin, actor_context=_session(admin))
        assert started["state"] == "recording"
    finally:
        db.close()


def test_a_meeting_stop_from_another_sign_in_keeps_a_gap(tmp_path):
    db, reg, admin, _staff2, p1, _p2, c1, _c2 = _seed_world(tmp_path)
    try:
        meeting = _create_meeting(db, reg, p1, admin, staff_ids=[admin])
        with transaction(db):
            seg = audio.start_meeting_tx(db, reg, meeting["meeting_id"], meeting["version"], c1, actor=admin,
                                         actor_context=_session(admin), now=1000.0, transcription_ready=True)
            audio.piece_meeting_tx(db, meeting["meeting_id"], seg["audio_id"], 0, _pcm(), actor=admin,
                                   actor_context=_session(admin), now=1001.0)
        with transaction(db):
            stopped = audio.stop_meeting_tx(db, meeting["meeting_id"], seg["audio_id"], 0, actor=admin,
                                            actor_context=_session(admin, TAG_B), reason="stopped", now=1001.5)
        assert (stopped["state"], stopped["has_gap"]) == ("interrupted", True)
    finally:
        db.close()


@pytest.mark.parametrize("text_state", ["ready", "failed"])
def test_the_list_and_the_meeting_text_show_the_same_speaker_state(tmp_path, text_state):
    db, reg, admin, _staff2, p1, _p2, c1, _c2 = _seed_world(tmp_path)
    try:
        meeting = _create_meeting(db, reg, p1, admin, staff_ids=[admin])
        now = time.time() - 60.0
        with transaction(db):
            seg = audio.start_meeting_tx(db, reg, meeting["meeting_id"], meeting["version"], c1, actor=admin,
                                         actor_context=_session(admin), now=now, transcription_ready=True)
            audio.piece_meeting_tx(db, meeting["meeting_id"], seg["audio_id"], 0, _pcm(), actor=admin,
                                   actor_context=_session(admin), now=now + 1)
            audio.stop_meeting_tx(db, meeting["meeting_id"], seg["audio_id"], 0, actor=admin,
                                  actor_context=_session(admin), reason="stopped", now=now + 1.5)
        _insert_transcript(db, seg["audio_id"], ["合成の発言です"], state=text_state)
        db.execute(
            "INSERT INTO visit_transcript_jobs(audio_id,audio_version,recording_consent_id,config_digest,"
            "diarizer_mode,stage,diarization_state,updated_at) VALUES(?,1,?,?,'none','done','failed',?)",
            (seg["audio_id"], c1, DIGEST64, now + 2))
        listed = manager.list_recordings(db, registry=reg, allowed=None, actor=admin,
                                         actor_context=_session(admin))["items"]
        shown = transcription.meeting_transcript(db, meeting["meeting_id"], actor=admin,
                                                 actor_context=_session(admin))["recordings"]
        assert [item["diarization_state"] for item in listed] == ["failed"]
        assert [item["diarization_state"] for item in shown] == ["failed"]
    finally:
        db.close()

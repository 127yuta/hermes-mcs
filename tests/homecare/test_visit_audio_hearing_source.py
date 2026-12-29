"""完全合成データで source_kind='transcript' 聞き取り出典・0082移行・再利用初期無効を検証する（#1697）。"""
from __future__ import annotations

from dataclasses import replace
import hashlib
import json
import secrets
import sqlite3
import time

import pytest

import homecare_api
import homecare_audio as audio
import homecare_audio_consent as consent
import homecare_memos
import homecare_schema_contract as schema_contract
import homecare_store
import homecare_testkit as kit
import homecare_transcript_curation as curation
import homecare_visits
import pharmacy_hearing_origins as origins
import pharmacy_records_reports as records
import pharmacy_transcript_sources as ts

DAY = "2026-12-10"
BODY_V0 = "朝に合成薬AAを飲み忘れることがあります。"
BODY_V1 = "朝に合成薬AAを飲み忘れることが週1回あります。"


def _seed_transcript(db, actor, patient, visit, body, *, audio_id=None, transcript_version=1, segment_n=0, has_gap=0):
    now = time.time()
    c_row = consent.recording_consent(db, patient)
    if c_row is None:
        with homecare_store.transaction(db):
            c_row, _ = consent.record_tx(
                db, patient, {"explained_on": DAY, "recipient": "self", "recording": "agreed"},
                expected_version=0, actor=actor,
            )
    with homecare_store.transaction(db):
        if audio_id is None:
            aid = db.execute(
                "INSERT INTO visit_audio(visit_id,patient_id,consent_id,actor,visit_date,session_tag,state,"
                "storage_key,samples,has_gap,created_at,updated_at,delete_after) "
                "VALUES(?,?,?,?,?,?,'sealed',?,16000,?,?,?,?)",
                (visit, patient, c_row["consent_id"], actor, DAY, "a" * 32, secrets.token_hex(16), has_gap, now, now, now + 86400),
            ).lastrowid
        else:
            aid = audio_id
        db.execute(
            "INSERT INTO visit_transcripts(audio_id,audio_version,model_digest,state,version,segment_count,created_at,updated_at) "
            "VALUES(?,1,?,'ready',?,1,?,?)",
            (aid, "c" * 64, transcript_version, now, now),
        )
        db.execute(
            "INSERT INTO visit_transcript_segments(audio_id,n,start_sample,end_sample,text) VALUES(?,?,0,16000,?)",
            (aid, segment_n, body),
        )
    audio.open_root(db, create=True)
    audio._write_mark(audio.open_root(db), str(audio.ledger_mark(db)))
    return aid


def _insert_transcript_fact(db, actor, patient, visit, audio_id, transcript_version, segment_n, correction_version, body,
                            *, start=0, end=None, supersedes=None, withdrawn=0, version=1, reason=""):
    end = len(body) if end is None else end
    field = ts.format_transcript_field(segment_n, correction_version)
    digest = ts.transcript_source_digest(audio_id, transcript_version, segment_n, correction_version, body)
    key = hashlib.sha256(
        json.dumps([patient, visit, audio_id, transcript_version, field, start, end, version, withdrawn, supersedes]).encode()
    ).hexdigest()
    with homecare_store.transaction(db):
        fact_id = db.execute(
            "INSERT INTO pharmacy_hearing_facts("
            "patient_id,visit_id,visit_date,visit_version,source_kind,source_id,source_version,field,"
            "start,end,source_digest,speaker,speaker_name,subject,subject_name,kind,certainty,"
            "observed_on,starts_on,ends_on,purposes,actor,created_at,supersedes,supplements,"
            "version,withdrawn,reason,identity_key"
            ") VALUES(?,?,?,1,'transcript',?,?,?,?,?,?,'patient','','patient','','statement','direct',?,'','','[\"record\"]',?,?,?,?,?,?,?,?)",
            (patient, visit, DAY, audio_id, transcript_version, field, start, end, digest, DAY,
             actor, time.time(), supersedes, None, version, withdrawn, reason, key),
        ).lastrowid
    return dict(db.execute("SELECT * FROM pharmacy_hearing_facts WHERE fact_id=?", (fact_id,)).fetchone())


def test_parse_and_format_transcript_field():
    assert ts.format_transcript_field(3, 0) == "seg:3:c:0"
    assert ts.format_transcript_field(12, 2) == "seg:12:c:2"
    assert ts.parse_transcript_field("seg:3:c:0") == (3, 0)
    assert ts.parse_transcript_field("seg:0:c:4") == (0, 4)

    for bad in ("", "body", "seg:-1:c:0", "seg:01:c:0", "seg:1:c:01", "seg:1", "seg:1:c:", 123):
        with pytest.raises(ValueError, match="invalid_fields"):
            ts.parse_transcript_field(bad)
    for pair in ((-1, 0), (0, -1), (True, 0), (0, False), ("0", 0)):
        with pytest.raises(ValueError, match="invalid_fields"):
            ts.format_transcript_field(*pair)


def test_anonymous_speaker_rejected_for_hearing_facts():
    ts.validate_hearing_speaker_not_anonymous("patient", "", subject="patient", subject_name="")
    ts.validate_hearing_speaker_not_anonymous("family", "娘", subject="patient", subject_name="本人")

    for bad_speaker in ("S1", "speaker_1", "話者1", "overlap"):
        with pytest.raises(ValueError, match="invalid_fields"):
            ts.validate_hearing_speaker_not_anonymous(bad_speaker)
    for bad_name in ("S1", "s2", "Ｓ１", "speaker_1", "SPK_2", "話者1", "話者A", "仮話者1", "overlap", "unknown"):
        with pytest.raises(ValueError, match="invalid_fields"):
            ts.validate_hearing_speaker_not_anonymous("other", bad_name)
        with pytest.raises(ValueError, match="invalid_fields"):
            ts.validate_hearing_speaker_not_anonymous("patient", "", subject="other", subject_name=bad_name)


def test_resolve_with_stub_3c_and_same_day_visit_isolation(tmp_path):
    db = kit.connect(tmp_path / "homecare.db")
    try:
        actor, patient = kit.staff_and_patient(db)
        visit_am = homecare_visits.create(
            db, kit.REGISTRY,
            {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": DAY, "start_time": "09:00"},
            actor=actor,
        )["visit_id"]
        visit_pm = homecare_visits.create(
            db, kit.REGISTRY,
            {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": DAY, "start_time": "14:00"},
            actor=actor,
        )["visit_id"]
        aid_am = _seed_transcript(db, actor, patient, visit_am, BODY_V0, has_gap=1)
        _seed_transcript(db, actor, patient, visit_pm, "午後は飲み忘れありませんでした。")
        actor_ctx = {"staff_id": actor, "auth_method": "session"}

        # ローカルフォールバックで同日の午前・午後訪問を厳密区別する。
        d_am = ts.transcript_source_digest(aid_am, 1, 0, 0, BODY_V0)
        ok_am = ts.resolve_hearing_transcript_source(
            db, patient_id=patient, visit_id=visit_am, audio_id=aid_am, transcript_version=1,
            segment_n=0, correction_version=0, start=0, end=10, digest=d_am,
            actor_context=actor_ctx, allowed=None,
        )
        assert ok_am["ok"] is True and ok_am["stale"] is False and ok_am["has_gap"] is True
        assert ok_am["quote"] == BODY_V0[:10] and ok_am["field"] == "seg:0:c:0"

        wrong_visit = ts.resolve_hearing_transcript_source(
            db, patient_id=patient, visit_id=visit_pm, audio_id=aid_am, transcript_version=1,
            segment_n=0, correction_version=0, start=0, end=10, digest=d_am,
            actor_context=actor_ctx, allowed=None,
        )
        assert wrong_visit["ok"] is False and "body" not in wrong_visit and "quote" not in wrong_visit

        # 3C スタブ経由の訂正版 c:2 解決・stale/改ざん拒否を検証する。
        d_v1 = ts.transcript_source_digest(aid_am, 1, 0, 2, BODY_V1)

        def stub_resolver(_db, **kw):
            if kw["correction_version"] == 2 and kw["visit_id"] == visit_am:
                return {
                    "ok": True, "stale": False, "reason": None,
                    "patient_id": patient, "visit_id": visit_am, "audio_id": aid_am,
                    "transcript_version": 1, "segment_n": 0, "correction_version": 2,
                    "body": BODY_V1, "excerpt": BODY_V1[0:10], "source_digest": d_v1,
                    "is_corrected": True, "has_gap": True, "playable": True, "recorded_at": 1000.0,
                }
            return {
                "ok": False, "stale": True, "reason": "superseded_correction",
                "patient_id": patient, "visit_id": visit_am, "audio_id": aid_am,
                "transcript_version": 1, "segment_n": 0, "correction_version": kw["correction_version"],
                "body": "", "excerpt": "", "source_digest": "",
                "is_corrected": True, "has_gap": False, "playable": False, "recorded_at": None,
            }

        res_c2 = ts.resolve_hearing_transcript_source(
            db, patient_id=patient, visit_id=visit_am, audio_id=aid_am, transcript_version=1,
            segment_n=0, correction_version=2, start=0, end=10, digest=d_v1,
            actor_context=actor_ctx, allowed=None, resolver=stub_resolver,
        )
        assert res_c2["ok"] is True and res_c2["is_corrected"] is True and res_c2["field"] == "seg:0:c:2"

        res_stale = ts.resolve_hearing_transcript_source(
            db, patient_id=patient, visit_id=visit_am, audio_id=aid_am, transcript_version=1,
            segment_n=0, correction_version=0, start=0, end=10, digest=d_am,
            actor_context=actor_ctx, allowed=None, resolver=stub_resolver,
        )
        assert res_stale["ok"] is False and res_stale["stale"] is True and "body" not in res_stale
    finally:
        db.close()


def test_transcript_hearing_origins_and_matches_across_correction_and_withdrawal(tmp_path):
    db = kit.connect(tmp_path / "homecare.db")
    try:
        actor, patient = kit.staff_and_patient(db)
        visit = homecare_visits.create(
            db, kit.REGISTRY,
            {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": DAY},
            actor=actor,
        )["visit_id"]
        aid = _seed_transcript(db, actor, patient, visit, BODY_V0)
        with homecare_store.transaction(db):
            rec = records.create_tx(
                db, {"visit_id": visit, "patient_id": patient, "adherence": BODY_V0}, actor=actor,
            )["record_id"]
        f1 = _insert_transcript_fact(db, actor, patient, visit, aid, 1, 0, 0, BODY_V0)
        f2 = _insert_transcript_fact(
            db, actor, patient, visit, aid, 1, 0, 0, BODY_V0,
            supersedes=f1["fact_id"], withdrawn=1, version=2, reason="撤回試験",
        )
        actor_ctx = {"staff_id": actor, "auth_method": "session"}

        # 過去版照合は True、現行版必須（require_current=True）は撤回・置換済みのため False。
        assert ts.matches_transcript_origin(db, f1, BODY_V0) is True
        assert ts.matches_transcript_origin(db, f1, BODY_V0, actor_context=actor_ctx, require_current=True) is False
        assert ts.matches_transcript_origin(db, f2, BODY_V0, actor_context=actor_ctx, require_current=True) is False

        origin_rows = ts.transcript_hearing_origins(db, [rec], include_withdrawn=True)
        assert len(origin_rows) == 2
        assert origin_rows[0]["fact_id"] == f1["fact_id"] and origin_rows[0]["replaced_by"] == f2["fact_id"]
        assert origin_rows[0]["stale"] is True and origin_rows[0]["archived"] == BODY_V0
        assert origin_rows[1]["withdrawn"] == 1 and origin_rows[1]["stale"] is True
    finally:
        db.close()


def test_transcript_reuse_disabled_by_default_and_gated_by_va39(tmp_path):
    db = kit.connect(tmp_path / "homecare.db")
    try:
        actor, patient = kit.staff_and_patient(db)
        visit = homecare_visits.create(
            db, kit.REGISTRY,
            {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": DAY},
            actor=actor,
        )["visit_id"]
        aid = _seed_transcript(db, actor, patient, visit, BODY_V0)
        fact = _insert_transcript_fact(db, actor, patient, visit, aid, 1, 0, 0, BODY_V0)
        actor_ctx = {"staff_id": actor, "auth_method": "session"}
        reselect_ok = {
            "confirmed_record": True, "human_selected": True, "recipient_reverified": True,
            "purpose_reverified": True, "procedure_reverified": True,
        }

        assert ts.transcript_reuse_enabled(db) is False
        denied_default = ts.can_reuse_transcript_hearing(
            db, patient_id=patient, visit_id=visit, fact_id=fact["fact_id"],
            destination="manual_confirmed_record_reselect", actor_context=actor_ctx, reselect=reselect_ok,
        )
        assert denied_default == {"allowed": False, "reason": "transcript_reuse_disabled"}

        # 設定を有効にしても、VA39 で拒否された宛先（cloud_shorten 等）は拒否される。
        now = time.time()
        with homecare_store.transaction(db):
            db.execute(
                "INSERT INTO homecare_settings(key,module,value_json,version,updated_by,created_at,updated_at) "
                "VALUES(?,'pharmacy',?,1,?,?,?)",
                (ts.TRANSCRIPT_REUSE_SETTING, "true", actor, now, now),
            )
        assert ts.transcript_reuse_enabled(db) is True
        denied_cloud = ts.can_reuse_transcript_hearing(
            db, patient_id=patient, visit_id=visit, fact_id=fact["fact_id"],
            destination="cloud_shorten", actor_context=actor_ctx, reselect=reselect_ok,
        )
        assert denied_cloud["allowed"] is False

        allowed_manual = ts.can_reuse_transcript_hearing(
            db, patient_id=patient, visit_id=visit, fact_id=fact["fact_id"],
            destination="manual_confirmed_record_reselect", actor_context=actor_ctx, reselect=reselect_ok,
        )
        assert allowed_manual == {"allowed": True, "reason": None}
    finally:
        db.close()


def test_migration_0081_to_0082_preserves_fk_children_and_enforces_append_only(tmp_path):
    assert schema_contract.lint_migration_files(kit.REGISTRY.modules) == []

    # 0081 までの旧 DB を作り、pharmacy_hearing_facts と FK 子行（uses / indexes）を入れてから 0082 へ前進移行する。
    core_mod, pharm_mod = kit.REGISTRY.modules
    old_pharm = kit.through(pharm_mod, "hearing_transcript_source", tmp_path / "pharm_0081", before=True)
    db_path = tmp_path / "upgrade.db"
    old_db = homecare_store.connect(db_path, (core_mod, old_pharm))
    try:
        actor, patient = kit.staff_and_patient(old_db)
        visit = homecare_visits.create(
            old_db, kit.REGISTRY,
            {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": DAY},
            actor=actor,
        )["visit_id"]
        memo_id = homecare_memos.add(old_db, visit, "既存のメモ発言。", actor=actor)["memo_id"]
        digest = origins.digest(["memo", memo_id, memo_id, "body", "既存のメモ発言。"])
        with homecare_store.transaction(old_db):
            f1 = old_db.execute(
                "INSERT INTO pharmacy_hearing_facts("
                "patient_id,visit_id,visit_date,visit_version,source_kind,source_id,source_version,field,"
                "start,end,source_digest,speaker,speaker_name,subject,subject_name,kind,certainty,"
                "observed_on,starts_on,ends_on,purposes,actor,created_at,version,withdrawn,reason,identity_key"
                ") VALUES(?,?,?,1,'memo',?,?,'body',0,7,?,'patient','','patient','','statement','direct',?,'','','[\"record\"]',?,?,1,0,'',?)",
                (patient, visit, DAY, memo_id, memo_id, digest, DAY, actor, time.time(), "1" * 64),
            ).lastrowid
            f2 = old_db.execute(
                "INSERT INTO pharmacy_hearing_facts("
                "patient_id,visit_id,visit_date,visit_version,source_kind,source_id,source_version,field,"
                "start,end,source_digest,speaker,speaker_name,subject,subject_name,kind,certainty,"
                "observed_on,starts_on,ends_on,purposes,actor,created_at,supersedes,version,withdrawn,reason,identity_key"
                ") VALUES(?,?,?,1,'memo',?,?,'body',0,7,?,'family','','patient','','statement','direct',?,'','','[\"record\"]',?,?,?,2,0,'訂正',?)",
                (patient, visit, DAY, memo_id, memo_id, digest, DAY, actor, time.time(), f1, "2" * 64),
            ).lastrowid
            homecare_store.audit(old_db, actor, "pharmacy.hearing.index", f2, None, {})
            req_event = old_db.execute("SELECT last_insert_rowid()").fetchone()[0]
            old_db.execute(
                "INSERT INTO pharmacy_hearing_indexes(fact_id,revision,request,attempt,state,indices,updated_at) "
                "VALUES(?,?,?,1,'done','[]',?)",
                (f2, "3" * 64, req_event, time.time()),
            )
            old_db.execute(
                "INSERT INTO pharmacy_hearing_uses("
                "operation_id,request_digest,patient_id,visit_id,visit_version,fact_id,fact_version,wish_id,"
                "start,end,purpose,target_id,target_version,field,status,offset,length,inserted_digest,field_digest,actor,created_at"
                ") VALUES(?,?,?,?,1,?,2,1,0,7,'record',1,1,'adherence','saved',0,7,?,?,?,?)",
                ("op-" + "a" * 20, "4" * 64, patient, visit, f2, "5" * 64, "6" * 64, actor, time.time()),
            )
    finally:
        old_db.close()

    upgraded = homecare_store.connect(db_path, (core_mod, pharm_mod))
    fresh = homecare_store.connect(tmp_path / "fresh.db", (core_mod, pharm_mod))
    try:
        assert upgraded.execute("PRAGMA foreign_key_check").fetchall() == []
        assert upgraded.execute("SELECT count(*) FROM pharmacy_hearing_facts").fetchone()[0] == 2
        assert upgraded.execute("SELECT count(*) FROM pharmacy_hearing_indexes").fetchone()[0] == 1
        assert upgraded.execute("SELECT count(*) FROM pharmacy_hearing_uses").fetchone()[0] == 1
        assert schema_contract.schema_dump(upgraded) == schema_contract.schema_dump(fresh)

        # 新規 source_kind='transcript' の挿入と append_only 保護を確認する。
        with homecare_store.transaction(upgraded):
            t_fact = upgraded.execute(
                "INSERT INTO pharmacy_hearing_facts("
                "patient_id,visit_id,visit_date,visit_version,source_kind,source_id,source_version,field,"
                "start,end,source_digest,speaker,speaker_name,subject,subject_name,kind,certainty,"
                "observed_on,starts_on,ends_on,purposes,actor,created_at,version,withdrawn,reason,identity_key"
                ") VALUES(?,?,?,1,'transcript',9,1,'seg:0:c:0',0,5,?,'patient','','patient','','statement','direct',?,'','','[\"record\"]',?,?,1,0,'',?)",
                (patient, visit, DAY, "7" * 64, DAY, actor, time.time(), "8" * 64),
            ).lastrowid
            prov = ts.record_provenance_tx(
                upgraded, patient_id=patient, visit_id=visit, target_kind="hearing", target_id=t_fact,
                target_version=1, field="seg:0:c:0", origin_kind="transcript_hearing", actor=actor,
                excerpt="合成の引用", audio_id=9, transcript_version=1, segment_n=0, correction_version=0,
                hearing_fact_id=t_fact, span_start=0, span_end=5,
            )
        with pytest.raises(sqlite3.IntegrityError, match="append_only"):
            upgraded.execute("UPDATE pharmacy_hearing_facts SET reason='x' WHERE fact_id=?", (t_fact,))
        with pytest.raises(sqlite3.IntegrityError, match="append_only"):
            upgraded.execute("DELETE FROM pharmacy_hearing_facts WHERE fact_id=?", (t_fact,))
        with pytest.raises(sqlite3.IntegrityError, match="append_only"):
            upgraded.execute("UPDATE pharmacy_transcript_provenance SET field='x' WHERE provenance_id=?", (prov["provenance_id"],))
        with pytest.raises(sqlite3.IntegrityError, match="append_only"):
            upgraded.execute("DELETE FROM pharmacy_transcript_provenance WHERE provenance_id=?", (prov["provenance_id"],))

        # 親が pharmacy_tables.py へ追加した想定で lint_tables が完全通過することを確認する。
        extended_pharm = replace(
            pharm_mod,
            tables={**pharm_mod.tables, "pharmacy_transcript_provenance": schema_contract.Table(schema_contract.APPEND_ONLY)},
        )
        assert schema_contract.lint_tables(upgraded, (core_mod, extended_pharm)) == []
    finally:
        upgraded.close()
        fresh.close()


def test_only_the_latest_statement_is_offered_and_only_to_a_signed_in_reader(tmp_path):
    db = kit.connect(tmp_path / "homecare.db")
    try:
        actor, patient = kit.staff_and_patient(db)
        visit = homecare_visits.create(
            db, kit.REGISTRY,
            {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": DAY},
            actor=actor,
        )["visit_id"]
        aid = _seed_transcript(db, actor, patient, visit, BODY_V0)
        _insert_transcript_fact(db, actor, patient, visit, aid, 1, 0, 0, BODY_V0)
        signed_in = {"staff_id": actor, "auth_method": "session"}

        def read(context, **params):
            return homecare_api.read(db, "pharmacy/hearings", {"patient": str(patient), "visit": str(visit), **params},
                                     registry=kit.REGISTRY, allowed=None, actor_context=context)

        def offered(context):
            return [(row["field"], row["body"]) for row in read(context, sources="1")["sources"]
                    if row["source_kind"] == "transcript"]

        # サインインしていない読取りには、候補の一覧でも保存済みの聞き取りでも、会話の文を返さない。
        assert [row["quote"] for row in read(signed_in)["items"]] == [BODY_V0]
        for params in ({}, {"sources": "1"}):
            for shown in (read(None, actor=str(actor), **params), read({"staff_id": actor, "resident": True}, **params)):
                assert "合成薬" not in json.dumps(shown, ensure_ascii=False)

        assert offered(signed_in) == [("seg:0:c:0", BODY_V0)]
        for version, (start, end, corrected) in enumerate(((0, 1, "夕"), (5, 7, "BB"))):
            with homecare_store.transaction(db):
                curation.add_correction_tx(
                    db, patient_id=patient, visit_id=visit, audio_id=aid, transcript_version=1, segment_n=0,
                    char_start=start, char_end=end, action="correct", corrected_text=corrected, expected_version=version,
                    operation_id=f"op-latest-only-{version}", actor=actor, actor_context=signed_in)
        assert offered(signed_in) == [("seg:0:c:2", "夕に合成薬BBを飲み忘れることがあります。")]
        assert read(signed_in)["items"] == [], "訂正前の発言から作った聞き取りは、今の聞き取りとして出さない"
    finally:
        db.close()

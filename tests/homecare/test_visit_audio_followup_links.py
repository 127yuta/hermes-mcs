"""完全合成データで VA44〜VA47（約束用件化・宛先別再利用・変更時再確認・次回訪問質問戻し）を検証する（#1703〜#1706）。"""
from __future__ import annotations

from dataclasses import replace
import hashlib
import json
from pathlib import Path
import secrets
import shutil
import sqlite3
import time
from types import SimpleNamespace

import pytest

import homecare_api
import homecare_audio as audio
import homecare_audio_consent as consent
import homecare_carryovers as carryovers
import homecare_contacts as contacts
from homecare_document_context import ContextError
import homecare_documents as documents
import homecare_links as links
import homecare_records as records
import homecare_schema_contract as schema_contract
import homecare_store
import homecare_tasks as tasks
import homecare_testkit as kit
import homecare_transcript_curation as curation
import homecare_visits as visits
import pharmacy_hearings as hearings
import pharmacy_http
import pharmacy_inquiries as inquiries
import pharmacy_prescriptions as prescriptions
import pharmacy_records_reports as visit_records
import pharmacy_transcript_followup as followup
import pharmacy_transcript_sources as ts
from test_pharmacy_hearings import BODY as HEARING_BODY, post, select
from test_pharmacy_reuse import choice, reports as generated_reports, save
from test_pharmacy_visit_report import TODAY, world as world

DAY = "2026-12-10"
NEXT_DAY = "2026-12-24"
MIGRATION_0084 = Path(__file__).resolve().parents[2] / "mcs" / "homecare" / "pharmacy" / "migrations" / "0084_transcript_followup_links.sql"

NEW_TABLES = {
    "pharmacy_transcript_promise_links": schema_contract.Table(schema_contract.APPEND_ONLY),
    "pharmacy_transcript_reconfirmations": schema_contract.Table(schema_contract.APPEND_ONLY),
    "pharmacy_transcript_next_questions": schema_contract.Table(schema_contract.APPEND_ONLY),
}


def _modules_with_0084(tmp_path: Path):
    """0083 未統合の独立ブランチでも 0084 移行とスキーマ契約を実ファイル DB で検証できるようモジュールを組み立てる。"""
    core_mod, pharm_mod = kit.REGISTRY.modules
    mig_dir = Path(pharm_mod.migrations)
    has_0083 = any(p.name.startswith("0083_") for p in mig_dir.glob("*.sql"))
    if has_0083:
        extended_pharm = replace(pharm_mod, tables={**pharm_mod.tables, **NEW_TABLES})
        return (core_mod, extended_pharm), False

    staged = tmp_path / f"pharm_migs_{secrets.token_hex(4)}"
    staged.mkdir(parents=True, exist_ok=True)
    for sql_file in sorted(mig_dir.glob("*.sql")):
        if sql_file.name.startswith("0084_"):
            continue
        shutil.copy2(sql_file, staged / sql_file.name)
    # 0083 未統合時は欠番を詰めて 0084 の内容をそのまま適用・検証する。
    shutil.copy2(MIGRATION_0084, staged / "0083_transcript_followup_links.sql")
    extended_pharm = replace(
        pharm_mod,
        migrations=staged,
        tables={**pharm_mod.tables, **NEW_TABLES},
    )
    return (core_mod, extended_pharm), True


def _connect_db(tmp_path: Path, name: str = "homecare.db"):
    modules, _ = _modules_with_0084(tmp_path)
    db_path = tmp_path / name
    db = homecare_store.connect(db_path, modules)
    return db, modules


def _seed_transcript(
    db,
    actor: int,
    patient: int,
    visit_id: int,
    body: str,
    *,
    transcript_version: int = 1,
    segment_n: int = 0,
    delete_after_offset: float = 86400.0,
    deleted_at: float | None = None,
    state: str = "sealed",
    created_at: float | None = None,
):
    now = time.time() if created_at is None else created_at
    c_row = consent.recording_consent(db, patient)
    if c_row is None:
        with homecare_store.transaction(db):
            c_row, _ = consent.record_tx(
                db, patient, {"explained_on": DAY, "recipient": "self", "recording": "agreed"},
                expected_version=0, actor=actor,
            )
    visit_day = db.execute("SELECT visit_date FROM visits WHERE visit_id=?", (visit_id,)).fetchone()[0]
    with homecare_store.transaction(db):
        aid = db.execute(
            "INSERT INTO visit_audio(visit_id,patient_id,consent_id,actor,visit_date,session_tag,state,"
            "storage_key,samples,has_gap,created_at,updated_at,delete_after,deleted_at) "
            "VALUES(?,?,?,?,?,?,?,?,16000,0,?,?,?,?)",
            (visit_id, patient, c_row["consent_id"], actor, visit_day, "a" * 32, state, secrets.token_hex(16),
             now, now, now + delete_after_offset, deleted_at),
        ).lastrowid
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


def _insert_fact(
    db,
    actor: int,
    patient: int,
    visit_id: int,
    *,
    source_kind: str = "transcript",
    source_id: int,
    source_version: int = 1,
    field: str = "seg:0:c:0",
    body: str,
    start: int = 0,
    end: int | None = None,
    speaker: str = "patient",
    subject: str = "patient",
    kind: str = "statement",
    certainty: str = "direct",
    purposes: list[str] | None = None,
    supersedes: int | None = None,
    withdrawn: int = 0,
    version: int = 1,
    reason: str = "",
    starts_on: str = "",
    ends_on: str = "",
):
    import pharmacy_hearing_origins as origins

    end = len(body) if end is None else end
    purposes = purposes or ["record", "carryover"]
    digest = origins.digest([source_kind, source_id, source_version, field, body])
    ident_key = hashlib.sha256(
        json.dumps([
            patient, visit_id, source_kind, source_id, source_version, field,
            start, end, speaker, subject, kind, certainty, version, withdrawn, supersedes, secrets.token_hex(4),
        ]).encode("utf-8")
    ).hexdigest()
    visit_day = db.execute("SELECT visit_date FROM visits WHERE visit_id=?", (visit_id,)).fetchone()[0]
    with homecare_store.transaction(db):
        fact_id = db.execute(
            "INSERT INTO pharmacy_hearing_facts("
            "patient_id,visit_id,visit_date,visit_version,source_kind,source_id,source_version,field,"
            "start,end,source_digest,speaker,speaker_name,subject,subject_name,kind,certainty,"
            "observed_on,starts_on,ends_on,purposes,actor,created_at,supersedes,supplements,"
            "version,withdrawn,reason,identity_key"
            ") VALUES(?,?,?,1,?,?,?,?,?,?,?,?,'',?,'',?,?,?,?,?,?,?,?, ?,NULL,?,?,?,?)",
            (
                patient, visit_id, visit_day, source_kind, source_id, source_version, field,
                start, end, digest, speaker, subject, kind, certainty, visit_day,
                starts_on, ends_on,
                json.dumps(sorted(set(purposes))), actor, time.time(), supersedes, version, withdrawn, reason, ident_key,
            ),
        ).lastrowid
    return dict(db.execute("SELECT * FROM pharmacy_hearing_facts WHERE fact_id=?", (fact_id,)).fetchone())


def _enable_transcript_reuse(db, actor: int):
    now = time.time()
    with homecare_store.transaction(db):
        db.execute(
            "INSERT INTO homecare_settings(key,module,value_json,version,updated_by,created_at,updated_at) "
            "VALUES(?,'pharmacy',?,1,?,?,?)",
            (ts.TRANSCRIPT_REUSE_SETTING, "true", actor, now, now),
        )


# ---- 1. Migration 0084 & Schema Contract ----

def test_migration_0084_schema_contract_and_append_only(tmp_path):
    db, modules = _connect_db(tmp_path, "schema_test.db")
    try:
        assert schema_contract.lint_migration_files(modules) == []
        assert schema_contract.lint_tables(db, modules) == []
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []

        actor, patient = kit.staff_and_patient(db)
        _enable_transcript_reuse(db, actor)
        visit_id = visits.create(
            db, kit.REGISTRY,
            {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": DAY},
            actor=actor,
        )["visit_id"]
        aid = _seed_transcript(db, actor, patient, visit_id, "合成薬AAを来週確認する約束です。")
        fact = _insert_fact(db, actor, patient, visit_id, source_id=aid, body="合成薬AAを来週確認する約束です。")
        ctx = {"staff_id": actor, "auth_method": "session"}

        with homecare_store.transaction(db):
            pl = followup.find_or_create_promise_link_tx(
                db, patient_id=patient, visit_id=visit_id, fact_id=fact["fact_id"],
                target_kind="carryover", summary="合成薬AAを確認", operation_id="op-promise-0001",
                actor=actor, actor_context=ctx,
            )
            rc = followup.record_reconfirmation_tx(
                db, patient_id=patient, visit_id=visit_id, audio_id=aid, segment_n=0,
                target_kind="record", target_id=1, target_field="consultation",
                reasons=["transcript_corrected"], operation_id="op-reconf-0001",
                actor=actor, actor_context=ctx,
            )
            nq = followup.save_next_question_tx(
                db, patient_id=patient, source_visit_id=visit_id, fact_id=fact["fact_id"],
                method="physical", drug_name="合成薬AA", storage_location="居間棚",
                question_summary="残数を確認", operation_id="op-question-0001",
                actor=actor, actor_context=ctx,
            )

        # 全3テーブルの append_only (BEFORE UPDATE / BEFORE DELETE) トリガーを検証
        for sql, params in (
            ("UPDATE pharmacy_transcript_promise_links SET status='answered' WHERE promise_link_id=?", (pl["promise_link_id"],)),
            ("DELETE FROM pharmacy_transcript_promise_links WHERE promise_link_id=?", (pl["promise_link_id"],)),
            ("UPDATE pharmacy_transcript_reconfirmations SET status='resolved' WHERE reconfirm_id=?", (rc["reconfirm_id"],)),
            ("DELETE FROM pharmacy_transcript_reconfirmations WHERE reconfirm_id=?", (rc["reconfirm_id"],)),
            ("UPDATE pharmacy_transcript_next_questions SET state='answered' WHERE question_id=?", (nq["question_id"],)),
            ("DELETE FROM pharmacy_transcript_next_questions WHERE question_id=?", (nq["question_id"],)),
        ):
            with pytest.raises(sqlite3.IntegrityError, match="append_only"):
                db.execute(sql, params)

        # reasons_json が不正 JSON または配列でない場合は拒否
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                "INSERT INTO pharmacy_transcript_reconfirmations("
                "patient_id,visit_id,audio_id,segment_n,target_kind,target_id,target_field,target_version,"
                "reasons_json,status,operation_id,actor,created_at"
                ") VALUES(?,?,?,?, 'record', 1, 'points', 1, '{\"a\":1}', 'pending', 'op-badjson-01', ?, ?)",
                (patient, visit_id, aid, 0, actor, time.time()),
            )
    finally:
        db.close()


# ---- 2. VA44 (#1703): 相対期日解決・約束→既存用件化 ----

def test_va44_relative_due_date_resolution():
    # 2026-12-10 は木曜日
    assert followup.resolve_relative_due_date(DAY, "今日")["due_on"] == "2026-12-10"
    assert followup.resolve_relative_due_date(DAY, "明日")["due_on"] == "2026-12-11"
    assert followup.resolve_relative_due_date(DAY, "明後日")["due_on"] == "2026-12-12"
    assert followup.resolve_relative_due_date(DAY, "3日後")["due_on"] == "2026-12-13"
    assert followup.resolve_relative_due_date(DAY, "1週間後")["due_on"] == "2026-12-17"
    assert followup.resolve_relative_due_date(DAY, "来週火曜")["due_on"] == "2026-12-15"
    assert followup.resolve_relative_due_date(DAY, "次の月曜日")["due_on"] == "2026-12-14"
    assert followup.resolve_relative_due_date(DAY, "月末")["due_on"] == "2026-12-31"
    assert followup.resolve_relative_due_date(DAY, "1月5日")["due_on"] == "2027-01-05"
    assert followup.resolve_relative_due_date(DAY, "2026-12-20")["due_on"] == "2026-12-20"

    for vague in ("来週", "次回", "今度", "そのうち", "未定", ""):
        res = followup.resolve_relative_due_date(DAY, vague)
        assert res["due_on"] == "" and res["resolved"] is False

    with pytest.raises(records.InvalidFields):
        followup.resolve_relative_due_date("2026-99-99", "明日")


def test_va44_promise_link_dedupe_idempotency_and_safety(tmp_path):
    db, _ = _connect_db(tmp_path, "va44.db")
    try:
        actor, patient = kit.staff_and_patient(db)
        visit_id = visits.create(
            db, kit.REGISTRY,
            {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": DAY},
            actor=actor,
        )["visit_id"]
        verbatim = "先生が減量していいと言ったと本人が話していました。"
        aid = _seed_transcript(db, actor, patient, visit_id, verbatim)
        fact = _insert_fact(
            db, actor, patient, visit_id, source_id=aid, body=verbatim,
            speaker="patient", certainty="reported", kind="statement",
        )
        ctx = {"staff_id": actor, "auth_method": "session"}

        # 再利用設定が OFF のままでは会話由来から用件作成を拒否する（VA39 境界強制）
        with pytest.raises(ValueError, match="copy_not_allowed"):
            with homecare_store.transaction(db):
                followup.find_or_create_promise_link_tx(
                    db, patient_id=patient, visit_id=visit_id, fact_id=fact["fact_id"],
                    target_kind="inquiry", summary="設定OFF拒否確認", operation_id="op-va44-off-0001",
                    actor=actor, actor_context=ctx,
                )
        _enable_transcript_reuse(db, actor)

        # 伝聞を医師指示化・自動MCS投稿・自動通知するフラグはすべて拒否
        for flag in ("is_doctor_order", "auto_post_mcs", "auto_call", "auto_notify", "auto_reschedule"):
            with pytest.raises(records.InvalidFields):
                with homecare_store.transaction(db):
                    followup.find_or_create_promise_link_tx(
                        db, patient_id=patient, visit_id=visit_id, fact_id=fact["fact_id"],
                        target_kind="inquiry", summary="確認下書き", operation_id=f"op-bad-{flag}",
                        details={flag: True}, actor=actor, actor_context=ctx,
                    )

        # 初回作成（相手不明→空欄・未定、伝聞→doctor_order_prohibited=True、inquiryは下書きのみ）
        with homecare_store.transaction(db):
            first = followup.find_or_create_promise_link_tx(
                db, patient_id=patient, visit_id=visit_id, fact_id=fact["fact_id"],
                target_kind="inquiry", counterparty="不明", assignee_kind="undecided",
                relative_hint="来週火曜", summary="減量に関する確認事項",
                operation_id="op-va44-000001", actor=actor, actor_context=ctx,
            )
        assert first["created"] is True
        assert first["counterparty"] == ""
        assert first["assignee_kind"] == "undecided"
        assert first["due_on"] == "2026-12-15"
        assert first["reported_only"] is True and first["doctor_order_prohibited"] is True
        assert first["auto_actions_executed"] == 0
        # 作成された照会は必ず draft（未送信）
        inq = db.execute("SELECT status,sent_at FROM pharmacy_inquiries WHERE inquiry_id=?", (first["target_id"],)).fetchone()
        assert inq["status"] == "draft" and inq["sent_at"] is None

        # 同一 operation_id は冪等
        with homecare_store.transaction(db):
            replay = followup.find_or_create_promise_link_tx(
                db, patient_id=patient, visit_id=visit_id, fact_id=fact["fact_id"],
                target_kind="inquiry", counterparty="", assignee_kind="undecided",
                due_on="2026-12-15", summary="減量に関する確認事項",
                operation_id="op-va44-000001", actor=actor, actor_context=ctx,
            )
        assert replay["idempotent"] is True and replay["promise_link_id"] == first["promise_link_id"]

        # 別 operation_id でも同一患者・訪問・出典・目的は既存用件を返して二重登録0
        with homecare_store.transaction(db):
            dup = followup.find_or_create_promise_link_tx(
                db, patient_id=patient, visit_id=visit_id, fact_id=fact["fact_id"],
                target_kind="inquiry", summary="二重登録テスト",
                operation_id="op-va44-000002", actor=actor, actor_context=ctx,
            )
        assert dup["duplicate_prevented"] is True and dup["created"] is False
        assert dup["promise_link_id"] == first["promise_link_id"]
        assert db.execute("SELECT count(*) FROM pharmacy_transcript_promise_links").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM pharmacy_inquiries").fetchone()[0] == 1

        # タスク作成しても staff_notifications 自動発火 0 件
        with homecare_store.transaction(db):
            task_link = followup.find_or_create_promise_link_tx(
                db, patient_id=patient, visit_id=visit_id, fact_id=fact["fact_id"],
                target_kind="task", assignee_kind="pharmacy_staff", assignee_staff_id=actor,
                relative_hint="3日後", summary="処方元への確認準備",
                operation_id="op-va44-task-01", actor=actor, actor_context=ctx,
            )
        assert task_link["created"] is True and task_link["due_on"] == "2026-12-13"
        assert db.execute("SELECT count(*) FROM staff_notifications").fetchone()[0] == 0

        # 監査に会話原文・話者名が入らない
        audits = db.execute("SELECT after_json FROM audit_events WHERE kind='pharmacy.transcript.promise_link'").fetchall()
        assert len(audits) == 2
        for row in audits:
            assert verbatim not in (row["after_json"] or "")
    finally:
        db.close()


@pytest.mark.parametrize("target_kind", ["carryover", "inquiry", "task"])
@pytest.mark.parametrize("purposes", [["record"], ["record", "profile"]])
def test_a_promise_needs_permission_for_follow_up_use(tmp_path, target_kind, purposes):
    db, _ = _connect_db(tmp_path, "promise-purpose.db")
    try:
        actor, patient = kit.staff_and_patient(db)
        _enable_transcript_reuse(db, actor)
        visit_id = visits.create(
            db, kit.REGISTRY,
            {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": DAY},
            actor=actor,
        )["visit_id"]
        body = "合成薬LLの残りを次回見てもらう約束です。"
        aid = _seed_transcript(db, actor, patient, visit_id, body)
        fact = _insert_fact(db, actor, patient, visit_id, source_id=aid, body=body, purposes=purposes)
        with pytest.raises(ValueError, match="copy_not_allowed"):
            with homecare_store.transaction(db):
                followup.find_or_create_promise_link_tx(
                    db, patient_id=patient, visit_id=visit_id, fact_id=fact["fact_id"], target_kind=target_kind,
                    summary="残りを確認", operation_id="op-promise-purpose-1", actor=actor,
                    actor_context={"staff_id": actor, "auth_method": "session"},
                )
        for table in ("pharmacy_transcript_promise_links", "visit_carryovers", "pharmacy_inquiries", "tenant_tasks"):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
    finally:
        db.close()


# ---- 3. VA45 (#1704): 必要範囲の宛先別再利用 ----

def test_va45_selective_reuse_defaults_va39_and_individual_operations(tmp_path):
    db, _ = _connect_db(tmp_path, "va45.db")
    try:
        actor, patient = kit.staff_and_patient(db)
        _enable_transcript_reuse(db, actor)
        visit_id = visits.create(
            db, kit.REGISTRY,
            {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": DAY},
            actor=actor,
        )["visit_id"]
        body_wish = "夜間は眠気が強いので変更を希望しています。"
        body_family = "家族の仕事の都合で水曜の午後は留守になります。"
        body_confirmed = "朝の服用タイミングを食後に統一して継続します。"
        aid = _seed_transcript(db, actor, patient, visit_id, body_wish)

        # 1) 本人希望（未確認・transcript） 2) 家族私事（伝聞） 3) 重複発話
        f_wish = _insert_fact(
            db, actor, patient, visit_id, source_id=aid, body=body_wish,
            speaker="patient", certainty="direct", purposes=["record", "carryover", "doctor"],
        )
        f_dup = _insert_fact(
            db, actor, patient, visit_id, source_id=aid, body=body_wish,
            speaker="patient", certainty="reported", purposes=["record"],
        )
        # 確定済み業務記録（会話原文や話者ラベルを含まない清書テキスト）
        with homecare_store.transaction(db):
            rec = visit_records.create_tx(
                db,
                {
                    "patient_id": patient,
                    "visit_id": visit_id,
                    "patient_specific": "朝の服薬状態を確認済み。",
                    "consultation": body_confirmed,
                    "support": body_family,
                },
                actor=actor,
            )
            rec = visit_records.confirm_tx(
                db, kit.REGISTRY, rec["record_id"], expected_version=rec["version"], actor=actor,
            )
        f_family = _insert_fact(
            db, actor, patient, visit_id, source_kind="record", source_id=rec["record_id"],
            source_version=rec["version"], field="support", body=body_family,
            speaker="family", subject="family", certainty="reported", purposes=["carryover", "doctor"],
        )
        f_clean = _insert_fact(
            db, actor, patient, visit_id, source_kind="record", source_id=rec["record_id"],
            source_version=rec["version"], field="consultation", body=body_confirmed,
            speaker="patient", subject="patient", certainty="direct", purposes=["carryover", "doctor", "care_manager"],
        )
        ctx = {"staff_id": actor, "auth_method": "session"}

        plan = followup.build_selective_reuse_plan(
            db, patient_id=patient, visit_id=visit_id,
            fact_ids=[f_wish["fact_id"], f_dup["fact_id"], f_family["fact_id"], f_clean["fact_id"]],
            record_id=rec["record_id"], actor_context=ctx, allowed=None,
        )
        assert plan["all_default_selected"] is False
        assert plan["bulk_confirm_allowed"] is False
        assert plan["bulk_provide_allowed"] is False

        by_id = {item["fact_id"]: item for item in plan["items"]}
        for item in plan["items"]:
            assert item["default_selected"] is False
            for d in item["destinations"]:
                assert d["default_selected"] is False
                assert d["requires_individual_operation_id"] is True

        assert "personal_wish" in by_id[f_wish["fact_id"]]["risk_flags"]
        assert "duplicate_utterance" in by_id[f_dup["fact_id"]]["risk_flags"]
        assert "unconfirmed" in by_id[f_dup["fact_id"]]["risk_flags"]
        assert "family_private" in by_id[f_family["fact_id"]]["risk_flags"]

        # transcript 出典から doctor 宛ては確定記録範囲外のため不可
        wish_doctor = next(d for d in by_id[f_wish["fact_id"]]["destinations"] if d["purpose"] == "doctor")
        assert wish_doctor["allowed"] is False

        # 実在する医師向け下書き文書を作成し、未登録 target_id や reselect なしを拒否することを確認
        with homecare_store.transaction(db):
            now_doc = time.time()
            org_id = db.execute(
                "INSERT INTO organizations(name,kind,phone,active,version,created_at,updated_at) "
                "VALUES('合成診療所','medical','000',1,1,?,?)",
                (now_doc, now_doc),
            ).lastrowid
            doc_id = db.execute(
                "INSERT INTO documents(patient_id,visit_id,kind,schema_version,status,recipient_organization_id,"
                "recipient_relation,draft_json,version,created_by,created_at,updated_at) "
                "VALUES(?,?,'pharmacy.visit_report',1,'draft',?,'physician','{}',1,?,?,?)",
                (patient, visit_id, org_id, actor, now_doc, now_doc),
            ).lastrowid

        # 確定記録の清書範囲は doctor 宛て許可候補だが、reselect 検証なしでは書込み拒否（fail-closed）
        clean_doctor = next(d for d in by_id[f_clean["fact_id"]]["destinations"] if d["purpose"] == "doctor")
        assert clean_doctor["allowed"] is True
        with pytest.raises(ValueError, match="copy_not_allowed"):
            with homecare_store.transaction(db):
                followup.record_selective_reuse_tx(
                    db, kit.REGISTRY, patient_id=patient, visit_id=visit_id, fact_id=f_clean["fact_id"],
                    purpose="doctor", target_id=doc_id, field="key_message", start=0, end=len(body_confirmed),
                    operation_id="op-ext-noreselect-01", actor=actor, actor_context=ctx,
                    record_id=rec["record_id"], reselect=None,
                )

        # reselect 5ゲート全通過でも存在しない target_id は拒否
        reselect_ok = {
            "confirmed_record": True, "human_selected": True,
            "recipient_reverified": True, "purpose_reverified": True, "procedure_reverified": True,
        }
        with pytest.raises(ValueError, match="not_found"):
            with homecare_store.transaction(db):
                followup.record_selective_reuse_tx(
                    db, kit.REGISTRY, patient_id=patient, visit_id=visit_id, fact_id=f_clean["fact_id"],
                    purpose="doctor", target_id=999999, field="key_message", start=0, end=len(body_confirmed),
                    operation_id="op-ext-missing-0001", actor=actor, actor_context=ctx,
                    record_id=rec["record_id"], reselect=reselect_ok,
                )

        # 作り手の束縛が無い文書には、発言の受領記録を結び付けられないので保存しない（成功する経路は下の報告書の試験）。
        with pytest.raises(ContextError, match="invalid_binding"):
            with homecare_store.transaction(db):
                followup.record_selective_reuse_tx(
                    db, kit.REGISTRY, patient_id=patient, visit_id=visit_id, fact_id=f_clean["fact_id"],
                    purpose="doctor", target_id=doc_id, field="key_message", start=0, end=len(body_confirmed),
                    operation_id="op-ext-unbound-0001", actor=actor, actor_context=ctx,
                    record_id=rec["record_id"], reselect=reselect_ok,
                )
        doc_row = db.execute("SELECT version,draft_json FROM documents WHERE document_id=?", (doc_id,)).fetchone()
        assert (doc_row["version"], doc_row["draft_json"]) == (1, "{}")
        assert not db.execute("SELECT 1 FROM pharmacy_hearing_uses WHERE target_id=? AND purpose='doctor'", (doc_id,)).fetchone()

        # ローカル carryover 再利用は provenance 台帳にも追記される
        with homecare_store.transaction(db):
            local_saved = followup.record_selective_reuse_tx(
                db, kit.REGISTRY, patient_id=patient, visit_id=visit_id, fact_id=f_wish["fact_id"],
                purpose="carryover", target_id=1, field="body", start=0, end=10,
                operation_id="op-local-carry-001", actor=actor, actor_context=ctx,
            )
        assert local_saved["provenance_id"] is not None
        audits = db.execute("SELECT after_json FROM audit_events WHERE kind='pharmacy.transcript.selective_reuse'").fetchall()
        for row in audits:
            assert body_wish not in (row["after_json"] or "")
            assert body_confirmed not in (row["after_json"] or "")
    finally:
        db.close()


@pytest.mark.parametrize("kind", ["transcript", "record"])
def test_life_support_and_timeline_only_show_transcript_quotes_to_signed_in_staff(db, kind):
    actor, patient = kit.staff_and_patient(db)
    _enable_transcript_reuse(db, actor)
    visit = visits.create(db, kit.REGISTRY, {
        "patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": DAY,
    }, actor=actor)["visit_id"]
    text = "朝の用意は自分でできます。"
    aid = _seed_transcript(db, actor, patient, visit, text)
    signed_in = {"staff_id": actor, "resident": True, "auth_method": "session"}
    own = "服薬時刻を説明した。"
    if kind == "record":
        with homecare_store.transaction(db):
            visit_records.create_tx(db, {
                "patient_id": patient, "visit_id": visit, "consultation": text, "guidance": own,
            }, actor=actor, transcript_refs=[{
                "field": "consultation", "origin_kind": "transcript_direct", "audio_id": aid,
                "transcript_version": 1, "segment_n": 0, "span_start": 0, "span_end": len(text), "excerpt": text,
            }])

    def sources(context):
        return homecare_api.read(db, "pharmacy/hearings", {
            "patient": patient, "visit": visit, "actor": actor, "sources": "1",
        }, registry=kit.REGISTRY, allowed=None, actor_context=context)

    src = next(s for s in sources(signed_in)["sources"] if s["source_kind"] == kind and s["body"] == text)
    fact_id, = post(db, actor, patient, visit, facts=[select(src, 0, len(text), purposes=["profile"])])
    homecare_api.write(db, "pharmacy/life-rule.save", {
        "actor": actor, "expected_version": 0, "revision": 0, "request_key": f"{int(time.time() * 1000)}-{secrets.token_hex(16)}",
        "values": {"patient_id": patient, "starts_on": DAY, "ends_on": DAY, "weekdays": [],
                   "scene": "breakfast", "time_band": "morning", "role": "none", "place": "合成の食卓",
                   "supporter_kind": "none", "fact_id": fact_id, "fact_version": 1},
    }, registry=kit.REGISTRY, allowed=None, actor_context=signed_in)

    def read(route, context):
        return homecare_api.read(db, "pharmacy/" + route, {"patient": patient, "day": DAY},
                                 registry=kit.REGISTRY, allowed=None, actor_context=context)

    assert hearings.available(db, patient, "profile") == []
    assert hearings.adopted_facts(db, patient, [fact_id])[0]["quote"] == text
    assert read("life-support", signed_in)["facts"][0]["quote"] == text
    assert read("life-timeline", signed_in)["rules"][0]["fact"]["quote"] == text
    for context in (None, {"staff_id": actor, "resident": True}, dict(signed_in, session_id=999999)):
        offered = sources(context)
        assert text not in json.dumps(offered, ensure_ascii=False)
        if kind == "record":
            assert [s["body"] for s in offered["sources"]] == [own]
        for route in ("life-support", "life-timeline"):
            result = read(route, context)
            assert text not in json.dumps(result, ensure_ascii=False)
            assert result["rules"][0]["fact"] is None and result["rules"][0]["stale"]


@pytest.mark.parametrize("purpose,relation", [("doctor", "physician"), ("care_manager", "caremanager")])
def test_regular_report_reuse_checks_the_selected_excerpt_before_the_staff_addition(world, purpose, relation):
    db, actor, patient = world.db, world.pharmacist, world.pid
    world.setting("core.office.name", "合成 薬局")
    world.setting("pharmacy.report.document_form", True)
    visit = world.visit()
    vid = visit["visit_id"]
    world.coverage()
    _seed_transcript(db, actor, patient, vid, "今朝からめまいが続きました。")
    # 由来台帳のない確定記録から、同じ長さの会話の一部と職員の記載をそれぞれ選ぶ。
    quote, own = "めまい", "説明済"
    world.record(visit, consultation=f"{quote}。{own}。合成の相談。")
    context = {"staff_id": actor, "resident": True, "auth_method": "session"}
    offered = homecare_api.read(db, "pharmacy/hearings", {"patient": patient, "visit": vid, "sources": "1"},
                                registry=kit.REGISTRY, allowed=None, actor_context=context)
    src = next(s for s in offered["sources"] if s["field"] == "consultation")
    first, second = post(db, actor, patient, vid, facts=[
        select(src, 0, len(quote), purposes=[purpose]),
        select(src, len(quote) + 1, len(quote) + 1 + len(own), purposes=[purpose]),
    ])
    draft = world.generate(world.open(visit, relation))
    addition = "職員の加筆です。"
    blocked = choice(db, (actor, patient, vid, first), purpose, end=len(quote), addition=addition)
    with pytest.raises(ValueError, match="copy_not_allowed"):
        save(db, blocked)
    assert world.get(draft)["version"] == draft["version"]
    assert not db.execute("SELECT 1 FROM pharmacy_hearing_uses WHERE fact_id=?", (first,)).fetchone()
    save(db, choice(db, (actor, patient, vid, second), purpose, end=len(own), addition=addition))
    assert world.get(draft)["values"]["key_message"] == own + "\n" + addition


def test_short_transcript_and_edited_record_fields_cannot_be_copied_to_a_report(db):
    actor, patient = kit.staff_and_patient(db)
    _enable_transcript_reuse(db, actor)
    visit = visits.create(db, kit.REGISTRY, {
        "patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": DAY,
    }, actor=actor)["visit_id"]
    text = "昨夜は眠れず朝も眠いです。"
    aid = _seed_transcript(db, actor, patient, visit, text)
    ctx = {"staff_id": actor, "auth_method": "session"}
    direct = _insert_fact(db, actor, patient, visit, source_id=aid, body=text, purposes=["record", "doctor"])
    edited, own = "職員が言い換えた内容", "薬の保管方法を説明した。"
    with homecare_store.transaction(db):
        draft = visit_records.create_tx(db, {
            "patient_id": patient, "visit_id": visit, "patient_specific": "合成の確認",
            "adherence": edited, "guidance": own,
        }, actor=actor)
        rid = draft["record_id"]
        ts.record_provenance_tx(
            db, patient_id=patient, visit_id=visit, target_kind="record", target_id=rid,
            target_version=draft["version"], field="adherence", origin_kind="manual_edit_of_transcript",
            actor=actor, excerpt=edited, audio_id=aid, transcript_version=1, segment_n=0, correction_version=0,
        )
        receipt = followup.record_selective_reuse_tx(
            db, kit.REGISTRY, patient_id=patient, visit_id=visit, fact_id=direct["fact_id"], purpose="record",
            target_id=rid, target_version=draft["version"], field="consultation", start=3, end=6,
            operation_id="op-short-record-01", actor=actor, actor_context=ctx,
        )
        confirmed = visit_records.confirm_tx(db, kit.REGISTRY, rid, expected_version=receipt["target_version"], actor=actor)

    def from_record(field, body):
        return _insert_fact(db, actor, patient, visit, source_kind="record", source_id=rid, field=field,
                            source_version=confirmed["version"], body=body, purposes=["doctor"])["fact_id"]

    edited_id = from_record("adherence", edited)
    own_id = from_record("guidance", own)
    plan = followup.build_selective_reuse_plan(
        db, patient_id=patient, visit_id=visit, fact_ids=[direct["fact_id"], edited_id, own_id], actor_context=ctx,
    )
    assert [d["allowed"] for item in plan["items"] for d in item["destinations"] if d["purpose"] == "doctor"] == [
        False, False, True,
    ]
    for fid, start, end in ((direct["fact_id"], 3, 6), (edited_id, 0, len(edited))):
        with pytest.raises(ValueError, match="copy_not_allowed"), homecare_store.transaction(db):
            followup.record_selective_reuse_tx(
                db, kit.REGISTRY, patient_id=patient, visit_id=visit, fact_id=fid, purpose="doctor",
                target_id=999999, field="key_message", start=start, end=end, addition="職員の加筆です。",
                operation_id=f"op-short-report-{fid}", actor=actor, actor_context=ctx,
                reselect={"confirmed_record": True, "human_selected": True, "recipient_reverified": True,
                          "purpose_reverified": True, "procedure_reverified": True},
            )
    assert not db.execute("SELECT 1 FROM pharmacy_hearing_uses WHERE purpose='doctor'").fetchone()


def test_a_statement_reused_in_a_report_is_bound_to_its_receipt(db, monkeypatch):
    world, (actor, patient, visit_id, fact_id), docs = generated_reports(db, monkeypatch)
    doc = docs[0]
    start, end = HEARING_BODY.index("朝"), len(HEARING_BODY)
    ctx = {"staff_id": actor, "auth_method": "session"}

    def reuse(operation_id, version):
        with homecare_store.transaction(db):
            return followup.record_selective_reuse_tx(
                db, kit.REGISTRY, patient_id=patient, visit_id=visit_id, fact_id=fact_id, purpose="doctor",
                target_id=doc["document_id"], target_version=version, field="key_message", start=start, end=end,
                operation_id=operation_id, actor=actor, actor_context=ctx,
                reselect={
                    "confirmed_record": True, "human_selected": True,
                    "recipient_reverified": True, "purpose_reverified": True, "procedure_reverified": True,
                },
            )

    saved = reuse("op-ext-doctor-0001", doc["version"])
    assert (saved["status"], saved["confirmed"], saved["provided"]) == ("saved", False, False)
    fresh = world.get(doc)
    assert (fresh["status"], fresh["version"]) == ("draft", doc["version"] + 1)
    assert saved["target_version"] == fresh["version"]
    assert fresh["values"]["key_message"] == HEARING_BODY[start:end]
    assert followup.lookup_selective_reuse_receipt(
        db, patient_id=patient, visit_id=visit_id, fact_id=fact_id,
        operation_id="op-ext-doctor-0001", actor=actor, actor_context=ctx,
    )["status"] == "saved"
    replay = reuse("op-ext-doctor-0001", doc["version"])
    assert replay["idempotent"] is True and replay["use_id"] == saved["use_id"]
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        reuse("op-ext-doctor-0002", fresh["version"])

    # 元の発言を撤回したら、その報告書は確定できない。
    row = db.execute("SELECT * FROM documents WHERE document_id=?", (doc["document_id"],)).fetchone()
    assert documents.binding_problems(db, kit.REGISTRY, row, today=TODAY) == []
    post(db, actor, patient, visit_id, op="withdraw", id=fact_id, expected_version=1, reason="合成の撤回")
    assert "evidence_missing" in documents.binding_problems(db, kit.REGISTRY, row, today=TODAY)
    with pytest.raises(ValueError):
        world.confirm(world.get(doc))
    assert world.get(doc)["status"] == "draft"


def test_a_quote_removed_from_a_draft_report_can_be_used_again(db, monkeypatch):
    world, (actor, patient, visit_id, fact_id), docs = generated_reports(db, monkeypatch)
    doc = docs[0]
    start, end = HEARING_BODY.index("朝"), len(HEARING_BODY)

    def reuse(operation_id):
        with homecare_store.transaction(db):
            return followup.record_selective_reuse_tx(
                db, kit.REGISTRY, patient_id=patient, visit_id=visit_id, fact_id=fact_id, purpose="doctor",
                target_id=doc["document_id"], target_version=world.get(doc)["version"], field="key_message",
                start=start, end=end, operation_id=operation_id, actor=actor,
                actor_context={"staff_id": actor, "auth_method": "session"},
                reselect={
                    "confirmed_record": True, "human_selected": True,
                    "recipient_reverified": True, "purpose_reverified": True, "procedure_reverified": True,
                },
            )

    first = reuse("op-readopt-doctor-1")
    with homecare_store.transaction(db):
        documents.save_draft_tx(
            db, kit.REGISTRY, doc["document_id"], {"key_message": ""}, expected_version=first["target_version"],
            actor=actor, removed_hearing_uses=[first["use_id"]],
        )
    assert reuse("op-readopt-doctor-2")["status"] == "saved"
    assert world.get(doc)["values"]["key_message"] == HEARING_BODY[start:end]
    # 使用中の引用は、これまでどおり二重に保存しない。
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        reuse("op-readopt-doctor-3")


def test_a_quote_removed_from_a_draft_record_can_be_used_again(tmp_path):
    db, _ = _connect_db(tmp_path, "readopt.db")
    try:
        actor, patient = kit.staff_and_patient(db)
        _enable_transcript_reuse(db, actor)
        visit_id = visits.create(
            db, kit.REGISTRY,
            {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": DAY},
            actor=actor,
        )["visit_id"]
        body = "合成薬AAを毎朝1錠服用しています。"
        aid = _seed_transcript(db, actor, patient, visit_id, body)
        fact_id = _insert_fact(db, actor, patient, visit_id, source_id=aid, body=body)["fact_id"]
        with homecare_store.transaction(db):
            rec = visit_records.create_tx(
                db, {"patient_id": patient, "visit_id": visit_id, "adherence": "合成の既存記載"}, actor=actor,
            )

        def save(version, operation_id):
            with homecare_store.transaction(db):
                return followup.record_selective_reuse_tx(
                    db, kit.REGISTRY, patient_id=patient, visit_id=visit_id, fact_id=fact_id, purpose="record",
                    target_id=rec["record_id"], target_version=version, field="adherence", start=0, end=len(body),
                    operation_id=operation_id, actor=actor, actor_context={"staff_id": actor, "auth_method": "session"},
                )

        first = save(rec["version"], "op-readopt-record-1")
        with homecare_store.transaction(db):
            removed = visit_records.update_tx(
                db, rec["record_id"], {"adherence": "合成の既存記載"}, expected_version=first["target_version"],
                actor=actor, removed_hearing_uses=[first["use_id"]],
            )
        again = save(removed["version"], "op-readopt-record-2")
        assert again["status"] == "saved"
        with pytest.raises(homecare_store.Conflict, match="version_conflict"):
            save(again["target_version"], "op-readopt-record-3")
        text = db.execute("SELECT adherence FROM pharmacy_visit_records").fetchone()[0]
        assert text == f"合成の既存記載\n{body}"
    finally:
        db.close()


def test_declining_a_report_needs_no_copy_confirmation(db, monkeypatch):
    world, (actor, patient, visit_id, fact_id), docs = generated_reports(db, monkeypatch)
    ctx = {"staff_id": actor, "auth_method": "session"}

    def decide(doc, purpose, decision, operation_id):
        with homecare_store.transaction(db):
            return followup.record_selective_reuse_tx(
                db, kit.REGISTRY, patient_id=patient, visit_id=visit_id, fact_id=fact_id, purpose=purpose,
                target_id=doc["document_id"], target_version=doc["version"], field="key_message",
                start=HEARING_BODY.index("朝"), end=len(HEARING_BODY), decision=decision,
                operation_id=operation_id, actor=actor, actor_context=ctx,
            )

    for doc, purpose in zip(docs, ("doctor", "care_manager")):
        # 写すときの再確認は、保存にだけ求める。
        with pytest.raises(ValueError, match="copy_not_allowed"):
            decide(doc, purpose, "saved", f"op-ext-save-{purpose}")
        declined = decide(doc, purpose, "rejected", f"op-ext-decline-{purpose}")
        assert (declined["status"], declined["target_version"]) == ("rejected", doc["version"])
        kept = world.get(doc)
        assert (kept["version"], kept["values"]) == (doc["version"], doc["values"])
    # 宛先の取り違えと、撤回された発言は、見送りでも断る。
    with pytest.raises(ValueError, match="copy_not_allowed"):
        decide(docs[1], "doctor", "rejected", "op-ext-decline-wrong")
    post(db, actor, patient, visit_id, op="withdraw", id=fact_id, expected_version=1, reason="合成の撤回")
    with pytest.raises(ValueError):
        decide(docs[0], "doctor", "rejected", "op-ext-decline-gone")
    assert db.execute("SELECT count(*) FROM pharmacy_hearing_uses WHERE status='rejected'").fetchone()[0] == 2


def test_a_fact_outside_its_period_is_not_put_into_the_visit_record(tmp_path):
    db, _ = _connect_db(tmp_path, "period.db")
    try:
        actor, patient = kit.staff_and_patient(db)
        _enable_transcript_reuse(db, actor)
        visit_id = visits.create(
            db, kit.REGISTRY,
            {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": DAY},
            actor=actor,
        )["visit_id"]
        body = "来年から朝の準備を家族が手伝います。"
        aid = _seed_transcript(db, actor, patient, visit_id, body)
        ctx = {"staff_id": actor, "auth_method": "session"}
        later, ended, inside = (
            _insert_fact(db, actor, patient, visit_id, source_id=aid, body=body, starts_on=start, ends_on=end)["fact_id"]
            for start, end in (("2027-01-01", ""), ("2026-11-01", "2026-12-09"), (DAY, DAY))
        )
        with homecare_store.transaction(db):
            rec = visit_records.create_tx(
                db, {"patient_id": patient, "visit_id": visit_id, "patient_specific": "合成の記録"}, actor=actor,
            )

        plan = followup.build_selective_reuse_plan(
            db, patient_id=patient, visit_id=visit_id, fact_ids=[later, ended, inside], actor_context=ctx, allowed=None,
        )
        reasons = [{d["purpose"]: d["reason"] for d in item["destinations"]} for item in plan["items"]]
        # これから始まる内容は、申し送りとしては残せる。
        assert reasons == [
            {"record": "outside_period", "carryover": None},
            {"record": "outside_period", "carryover": "outside_period"},
            {"record": None, "carryover": None},
        ]

        def save(fact_id):
            with homecare_store.transaction(db):
                return followup.record_selective_reuse_tx(
                    db, kit.REGISTRY, patient_id=patient, visit_id=visit_id, fact_id=fact_id, purpose="record",
                    target_id=rec["record_id"], target_version=rec["version"], field="adherence", start=0, end=len(body),
                    operation_id=f"op-period-save-{fact_id:04d}", actor=actor, actor_context=ctx,
                )

        for fact_id in (later, ended):
            with pytest.raises(ValueError, match="copy_not_allowed"):
                save(fact_id)
        saved = save(inside)
        with homecare_store.transaction(db):
            confirmed = visit_records.confirm_tx(
                db, kit.REGISTRY, rec["record_id"], expected_version=saved["target_version"], actor=actor,
            )
        assert confirmed["status"] == "confirmed"
    finally:
        db.close()


def test_leftover_words_are_not_added_beside_the_no_leftover_mark(tmp_path):
    db, _ = _connect_db(tmp_path, "leftover.db")
    try:
        actor, patient = kit.staff_and_patient(db)
        _enable_transcript_reuse(db, actor)
        visit_id = visits.create(
            db, kit.REGISTRY,
            {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": DAY},
            actor=actor,
        )["visit_id"]
        body = "合成薬が5錠残っています。"
        aid = _seed_transcript(db, actor, patient, visit_id, body)
        fact_id = _insert_fact(db, actor, patient, visit_id, source_id=aid, body=body)["fact_id"]
        with homecare_store.transaction(db):
            rec = visit_records.create_tx(
                db, {"patient_id": patient, "visit_id": visit_id, "leftover_none": 1}, actor=actor,
            )

        def save(version, operation_id):
            with homecare_store.transaction(db):
                return followup.record_selective_reuse_tx(
                    db, kit.REGISTRY, patient_id=patient, visit_id=visit_id, fact_id=fact_id, purpose="record",
                    target_id=rec["record_id"], target_version=version, field="leftover", start=0, end=len(body),
                    operation_id=operation_id, actor=actor, actor_context={"staff_id": actor, "auth_method": "session"},
                )

        with pytest.raises(homecare_store.Conflict, match="residual_conflict"):
            save(rec["version"], "op-leftover-marked-1")
        assert not db.execute("SELECT 1 FROM pharmacy_hearing_uses").fetchone()
        # 印を人が外した後は保存できる。
        with homecare_store.transaction(db):
            revised = visit_records.update_tx(
                db, rec["record_id"], {"leftover_none": 0}, expected_version=rec["version"], actor=actor,
            )
        assert save(revised["version"], "op-leftover-revised")["status"] == "saved"
        row = db.execute("SELECT leftover,leftover_none FROM pharmacy_visit_records").fetchone()
        assert tuple(row) == (body, 0)
    finally:
        db.close()


# ---- 4. VA46 (#1705): 変更時の影響範囲再確認 ----

def test_prescription_change_reason_is_measured_from_the_recording(tmp_path):
    db, _ = _connect_db(tmp_path, "rx_since.db")
    try:
        actor, patient = kit.staff_and_patient(db)
        lines = [kit.rx_line("合成薬AA", days=14)]
        rx = prescriptions.create(
            db, {"patient_id": patient, "issued_on": DAY, "institution": "合成医院", "lines": lines}, actor=actor,
        )
        rx = prescriptions.update(
            db, rx["prescription_id"], {"institution": "合成内科"}, expected_version=rx["version"], actor=actor,
        )
        assert rx["version"] == 2
        # 録音の前に済んだ改訂は、録音後の変更として扱わない。
        assert followup._prescription_change_affected_targets(db, patient, rx["updated_at"] + 1, set()) == (None, set())
        recorded_at = time.time()
        rx = prescriptions.update(
            db, rx["prescription_id"], {"institution": "合成医院"}, expected_version=rx["version"], actor=actor,
        )
        assert followup._prescription_change_affected_targets(db, patient, recorded_at, set()) == (rx["updated_at"], set())
        # 録音後の取り消しも変更に数え、録音前に済んだ取り消しは数えない。
        recorded_at = time.time()
        voided = prescriptions.void(
            db, rx["prescription_id"], "entry_error", "", expected_version=rx["version"], actor=actor,
        )
        assert followup._prescription_change_affected_targets(db, patient, recorded_at, set()) == (voided["voided_at"], set())
        assert followup._prescription_change_affected_targets(db, patient, voided["voided_at"] + 1, set()) == (None, set())
    finally:
        db.close()


def test_va46_reconfirmations_exclude_view_only_and_preserve_rx_reasons(tmp_path):
    db, _ = _connect_db(tmp_path, "va46.db")
    try:
        actor, patient = kit.staff_and_patient(db)
        _enable_transcript_reuse(db, actor)
        visit_id = visits.create(
            db, kit.REGISTRY,
            {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": DAY},
            actor=actor,
        )["visit_id"]
        t0 = time.time() - 3600
        raw_seg0 = "合成薬AAを毎朝1錠服用しています。"
        raw_seg1 = "表示しただけで未採用の雑談内容です。"
        aid = _seed_transcript(db, actor, patient, visit_id, raw_seg0, created_at=t0)
        with homecare_store.transaction(db):
            db.execute(
                "INSERT INTO visit_transcript_segments(audio_id,n,start_sample,end_sample,text) VALUES(?,1,16000,32000,?)",
                (aid, raw_seg1),
            )
            db.execute("UPDATE visit_transcripts SET segment_count=2 WHERE audio_id=?", (aid,))

        # 記録（下書きへ採用後に確定）と採用済み事実（seg 0 のみ採用、seg 1 は未採用）
        with homecare_store.transaction(db):
            rec = visit_records.create_tx(
                db,
                {"patient_id": patient, "visit_id": visit_id, "patient_specific": "服薬状況を確認済み。", "adherence": "毎朝継続中"},
                actor=actor,
            )
        fact_adopted = _insert_fact(
            db, actor, patient, visit_id, source_id=aid, field="seg:0:c:0", body=raw_seg0, purposes=["record", "carryover"],
        )
        fact_unadopted = _insert_fact(
            db, actor, patient, visit_id, source_id=aid, field="seg:1:c:0", body=raw_seg1, purposes=["record"],
        )
        ctx = {"staff_id": actor, "auth_method": "session"}

        # seg 0 のみ record（下書き）と promise に採用し、その後で記録を確定する
        with homecare_store.transaction(db):
            adopted = followup.record_selective_reuse_tx(
                db, kit.REGISTRY, patient_id=patient, visit_id=visit_id, fact_id=fact_adopted["fact_id"],
                purpose="record", target_id=rec["record_id"], target_version=rec["version"],
                field="adherence", start=0, end=len(raw_seg0),
                operation_id="op-va46-adopt-0001", actor=actor, actor_context=ctx,
            )
            rec = visit_records.confirm_tx(db, kit.REGISTRY, rec["record_id"], expected_version=adopted["target_version"], actor=actor)
            followup.find_or_create_promise_link_tx(
                db, patient_id=patient, visit_id=visit_id, fact_id=fact_adopted["fact_id"],
                target_kind="carryover", summary="毎朝服用の確認",
                operation_id="op-va46-prom-0001", actor=actor, actor_context=ctx,
            )

        # 3C 訂正を seg 0（採用済み）と seg 1（表示のみ未採用）の両方に記録
        with homecare_store.transaction(db):
            curation.add_correction_tx(
                db, patient_id=patient, visit_id=visit_id, audio_id=aid, transcript_version=1,
                segment_n=0, char_start=5, char_end=10, action="correct", corrected_text="毎朝2錠",
                expected_version=0, operation_id="op-corr-seg0-001", actor=actor, actor_context=ctx,
            )
            curation.add_correction_tx(
                db, patient_id=patient, visit_id=visit_id, audio_id=aid, transcript_version=1,
                segment_n=1, char_start=0, char_end=5, action="correct", corrected_text="確認のみ",
                expected_version=0, operation_id="op-corr-seg1-001", actor=actor, actor_context=ctx,
            )

        # 処方変更も同時に存在させる
        rx = prescriptions.create(
            db,
            {"patient_id": patient, "issued_on": DAY, "institution": "合成医院",
             "lines": [kit.rx_line("合成薬AA", days=14)]},
            actor=actor,
        )

        # 通常音声期限切れを模擬（delete_after < now だが同意は有効）
        with homecare_store.transaction(db):
            db.execute("UPDATE visit_audio SET delete_after=? WHERE audio_id=?", (t0 + 60, aid))

        report = followup.compute_change_reconfirmations(
            db, patient_id=patient, visit_id=visit_id, audio_id=aid, actor_context=ctx, allowed=None,
        )
        # 通常期限切れは確定事実を否定しない
        assert report["audio_retention_expired"] is True
        assert report["invalidates_confirmed_facts"] is False
        # 表示のみ未採用（seg 1）は除外され、unadopted に分類される
        assert report["excluded_view_only_count"] >= 1
        assert fact_unadopted["fact_id"] in report["discard_unadopted_fact_ids"]
        assert all(item["segment_n"] == 0 for item in report["items"])

        # 確定記録は confirmed_correction 経路＆文字訂正＋処方変更の両理由併記
        rec_item = next(i for i in report["items"] if i["target_kind"] == "record")
        assert rec_item["handling_mode"] == "confirmed_correction"
        assert rec_item["auto_overwrite_allowed"] is False
        assert "transcript_corrected" in rec_item["reasons"]
        assert "prescription_changed" in rec_item["reasons"]

        # 確定原文・確定記録は不変
        assert db.execute("SELECT text FROM visit_transcript_segments WHERE audio_id=? AND n=0", (aid,)).fetchone()[0] == raw_seg0
        adherence_after = db.execute("SELECT adherence FROM pharmacy_visit_records WHERE record_id=?", (rec["record_id"],)).fetchone()[0]
        assert adherence_after == f"毎朝継続中\n{raw_seg0}" and "毎朝2錠" not in adherence_after

        # 再確認キューへの重複防止・理由マージ・resolved 追記
        with homecare_store.transaction(db):
            q1 = followup.record_reconfirmation_tx(
                db, patient_id=patient, visit_id=visit_id, audio_id=aid, segment_n=0,
                target_kind="record", target_id=rec["record_id"], target_field="adherence",
                reasons=["transcript_corrected"], status="pending",
                operation_id="op-rc-00001", actor=actor, actor_context=ctx,
            )
            q_dup = followup.record_reconfirmation_tx(
                db, patient_id=patient, visit_id=visit_id, audio_id=aid, segment_n=0,
                target_kind="record", target_id=rec["record_id"], target_field="adherence",
                reasons=["transcript_corrected"], status="pending",
                operation_id="op-rc-00002", actor=actor, actor_context=ctx,
            )
            q_merged = followup.record_reconfirmation_tx(
                db, patient_id=patient, visit_id=visit_id, audio_id=aid, segment_n=0,
                target_kind="record", target_id=rec["record_id"], target_field="adherence",
                reasons=["prescription_changed"], status="pending",
                operation_id="op-rc-00003", actor=actor, actor_context=ctx,
            )
            q_done = followup.record_reconfirmation_tx(
                db, patient_id=patient, visit_id=visit_id, audio_id=aid, segment_n=0,
                target_kind="record", target_id=rec["record_id"], target_field="adherence",
                target_version=rec_item["target_version"],
                reasons=["transcript_corrected", "prescription_changed"], status="resolved",
                operation_id="op-rc-00004", actor=actor, actor_context=ctx,
            )
        assert q1["created"] is True
        assert q_dup["duplicate_prevented"] is True and q_dup["reconfirm_id"] == q1["reconfirm_id"]
        assert q_merged["created"] is True and q_merged["reasons"] == ["prescription_changed", "transcript_corrected"]
        assert q_done["status"] == "resolved"

        def current():
            result = followup.compute_change_reconfirmations(
                db, patient_id=patient, visit_id=visit_id, audio_id=aid, actor_context=ctx,
            )
            return {i["target_kind"]: i for i in result["items"]}

        def dismiss(seen, op):
            with homecare_store.transaction(db):
                followup.record_reconfirmation_tx(
                    db, patient_id=patient, visit_id=visit_id, audio_id=aid, segment_n=0, target_kind="record",
                    target_id=rec["record_id"], target_field="adherence", target_version=seen["target_version"],
                    reasons=seen["reasons"], status="dismissed", expected_impact_digest=seen["impact_digest"],
                    operation_id=op, actor=actor, actor_context=ctx,
                )

        # 処方変更を一度確認した後の取消し。理由が同じでも以前の画面からは処理できない。
        before = current()
        assert before["record"]["queue_status"] == "resolved"
        voided = prescriptions.void(
            db, rx["prescription_id"], "entry_error", "", expected_version=rx["version"], actor=actor,
        )
        after = current()
        assert after["record"]["reasons"] == before["record"]["reasons"]
        assert after["record"]["queue_status"] == "pending"
        assert after["record"]["impact_digest"] != before["record"]["impact_digest"]
        assert after["promise"]["impact_digest"] == before["promise"]["impact_digest"]
        with pytest.raises(homecare_store.Conflict, match="version_conflict"):
            dismiss(before["record"], "op-rc-00005")
        dismiss(after["record"], "op-rc-00006")
        assert current()["record"]["queue_status"] == "dismissed"
        prescriptions.restore(
            db, rx["prescription_id"], "合成の取消訂正", expected_version=voided["version"], actor=actor,
        )
        restored = current()
        assert restored["record"]["queue_status"] == "pending"
        assert restored["record"]["impact_digest"] != after["record"]["impact_digest"]
        assert restored["promise"]["impact_digest"] == before["promise"]["impact_digest"]
    finally:
        db.close()


@pytest.fixture
def promise_visit(tmp_path):
    db, _ = _connect_db(tmp_path)
    try:
        actor, patient = kit.staff_and_patient(db)
        _enable_transcript_reuse(db, actor)
        visit = visits.create(
            db, kit.REGISTRY,
            {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": DAY},
            actor=actor,
        )["visit_id"]
        text = "明日電話します。"
        aid = _seed_transcript(db, actor, patient, visit, text)
        fact = _insert_fact(db, actor, patient, visit, source_id=aid, body=text)
        context = {"staff_id": actor, "auth_method": "session", "resident": True}
        scope = {"patient_id": patient, "visit_id": visit, "actor_context": context}
        api = {"registry": kit.REGISTRY, "actor_context": context}

        def link(kind, **kwargs):
            with homecare_store.transaction(db):
                return followup.find_or_create_promise_link_tx(
                    db, **scope, fact_id=fact["fact_id"], target_kind=kind, actor=actor, summary="電話の約束",
                    operation_id=f"op-promise-create-{kind}", **kwargs,
                )

        def correct():
            with homecare_store.transaction(db):
                curation.add_correction_tx(
                    db, **scope, audio_id=aid, transcript_version=1, segment_n=0, char_start=0, char_end=2,
                    action="correct", corrected_text="明後日", expected_version=0, operation_id="op-promise-edit", actor=actor,
                )

        def current(allowed=None):
            report = homecare_api.read(db, "pharmacy/transcript-followup", {
                "patient": patient, "visit": visit, "part": "reconfirmations", "audio": aid,
            }, allowed=allowed, **api)
            assert report["discard_unadopted_fact_ids"] == [] and report["excluded_view_only_count"] == 0
            return {item["target_field"]: item for item in report["items"]}

        def confirm(seen, op):
            return homecare_api.write(db, "pharmacy/transcript-followup.reconfirm", {
                "actor": actor, "patient": patient, "visit": visit, "audio_id": aid,
                "segment_n": seen["segment_n"], "target_kind": "promise", "target_field": seen["target_field"],
                "target_id": seen["target_id"], "target_version": seen["target_version"], "reasons": seen["reasons"],
                "status": "resolved", "expected_impact_digest": seen["impact_digest"], "operation_id": op,
            }, allowed=None, **api)

        yield db, actor, scope, link, correct, current, confirm
    finally:
        db.close()


@pytest.mark.parametrize("closed", ["done", "cancelled"])
def test_task_promise_checks_the_live_task_and_rejects_a_stale_review(promise_visit, closed):
    db, actor, scope, link, correct, current, confirm = promise_visit
    task = link("task")

    def update(version, status):
        with homecare_store.transaction(db):
            tasks.update_tx(db, task["target_id"], {"version": version, "status": status}, actor=actor)

    update(1, closed)
    correct()
    assert current() == {}
    update(2, "in_progress")
    seen = current()["task"]
    assert seen["target_id"] == task["promise_link_id"]
    assert (seen["target_status"], seen["target_version"], seen["queue_status"]) == ("in_progress", 3, "pending")
    update(3, closed)
    with pytest.raises(homecare_store.Conflict):
        confirm(seen, "op-closed-task")
    update(4, "open")
    with pytest.raises(homecare_store.Conflict):
        confirm(seen, "op-stale-task")
    fresh = current()["task"]
    assert fresh["target_version"] == 5 and fresh["impact_digest"] != seen["impact_digest"]
    confirm(fresh, "op-reopened-task")
    assert current()["task"]["queue_status"] == "resolved"
    assert followup.list_promise_links(db, **scope)["items"][0]["status"] == "open"


def test_linked_task_stays_in_its_own_room_when_the_patient_moves(promise_visit):
    db, actor, scope, link, correct, current, _confirm = promise_visit
    patient = scope["patient_id"]
    links.link(db, patient, 101, actor=actor)
    with homecare_store.transaction(db):
        task = tasks.create_tx(db, {"title": "合成の電話確認", "project_id": 101, "patient_id": patient}, actor=actor)
    link("task", target_id=task["task_id"])
    correct()
    assert set(current({101})) == {"task"}
    links.unlink(db, patient, 101, actor=actor, reason="部屋を変更")
    links.link(db, patient, 202, actor=actor, reason="部屋を変更")
    assert current({202}) == {}
    assert set(current({101, 202})) == {"task"}


def test_a_finished_promise_does_not_hide_other_open_matters_from_the_same_words(promise_visit):
    db, actor, scope, link, correct, current, confirm = promise_visit
    patient = scope["patient_id"]

    def call(result, after=None):
        values = {"recipient_kind": "patient", "recipient_id": patient, "channel": "phone", "direction": "out",
                  "result": result, "contacted_at": "2025-01-01T10:00"}
        if after is None:
            values["purpose"] = "core.other"
        with homecare_store.transaction(db):
            return contacts.record_tx(db, kit.REGISTRY, patient, values, actor=actor, after=after)["contact_id"]

    carry = link("carryover")
    inquiry = link("inquiry")
    first = call("absent")
    link("contact", target_id=first, status="deferred")
    correct()
    assert set(current()) == {"carryover", "inquiry", "contact"}
    carryovers.mark(db, carry["target_id"], None, {"action": "withdrawn"}, actor=actor)
    assert set(current()) == {"inquiry", "contact"}
    with homecare_store.transaction(db):
        inquiries.write_tx(db, "inquiry.withdraw", {
            "id": inquiry["target_id"], "expected_version": 1, "reason": "確認を終了",
        }, actor=actor, registry=kit.REGISTRY)
    second = call("waiting", first)
    remaining = current()
    assert set(remaining) == {"contact"}
    assert (remaining["contact"]["target_status"], remaining["contact"]["target_version"]) == ("waiting", 2)
    reply = call("replied", second)
    assert current() == {}
    with homecare_store.transaction(db):
        contacts.reverse_tx(db, kit.REGISTRY, reply, "返事の記録を訂正", actor=actor)
    reopened = current()["contact"]
    assert (reopened["target_status"], reopened["target_version"]) == ("waiting", 4)
    with pytest.raises(homecare_store.Conflict):
        confirm(remaining["contact"], "op-contact-before-reply")


def test_a_promise_from_a_corrected_statement_is_checked_again_when_its_words_change(tmp_path):
    db, _ = _connect_db(tmp_path, "corrected-promise.db")
    try:
        actor, patient = kit.staff_and_patient(db)
        _enable_transcript_reuse(db, actor)
        visit_id = visits.create(
            db, kit.REGISTRY,
            {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": DAY},
            actor=actor,
        )["visit_id"]
        prefix, promise, tail = "えっと" * 6 + "では", "明日電話します。", "以上です。"
        raw = prefix + promise + tail
        aid = _seed_transcript(db, actor, patient, visit_id, raw)
        ctx = {"staff_id": actor, "auth_method": "session"}

        def correct(version, start, end, text):
            with homecare_store.transaction(db):
                curation.add_correction_tx(
                    db, patient_id=patient, visit_id=visit_id, audio_id=aid, transcript_version=1, segment_n=0,
                    char_start=start, char_end=end, action="correct", corrected_text=text, expected_version=version,
                    operation_id=f"op-promise-corr-{version}", actor=actor, actor_context=ctx,
                )

        def to_check():
            return [item["target_kind"] for item in followup.compute_change_reconfirmations(
                db, patient_id=patient, visit_id=visit_id, audio_id=aid, actor_context=ctx, allowed=None,
            )["items"]]

        correct(0, 0, len(prefix), "では、")
        fact = _insert_fact(
            db, actor, patient, visit_id, source_id=aid, field="seg:0:c:1", body="では、" + promise + tail,
            start=3, end=3 + len(promise),
        )
        with homecare_store.transaction(db):
            followup.find_or_create_promise_link_tx(
                db, patient_id=patient, visit_id=visit_id, fact_id=fact["fact_id"], target_kind="carryover",
                summary="電話の約束", operation_id="op-promise-link-01", actor=actor, actor_context=ctx,
            )
        # 約束の外の訂正では、再確認を求めない。
        correct(1, len(prefix + promise), len(raw), "終わりです。")
        assert to_check() == []
        correct(2, len(prefix), len(prefix) + 2, "来週")
        assert to_check() == ["promise"]
    finally:
        db.close()


def test_speaker_changes_are_checked_again_only_when_made_after_the_statement_was_confirmed(tmp_path):
    db, _ = _connect_db(tmp_path, "speaker-before-fact.db")
    try:
        actor, patient = kit.staff_and_patient(db)
        _enable_transcript_reuse(db, actor)
        visit_id = visits.create(
            db, kit.REGISTRY,
            {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": DAY},
            actor=actor,
        )["visit_id"]
        raw = "合成薬GGを毎朝飲んでいます。"
        aid = _seed_transcript(db, actor, patient, visit_id, raw)
        ctx = {"staff_id": actor, "auth_method": "session"}

        def assign(version, role):
            with homecare_store.transaction(db):
                curation.set_segment_speaker_tx(
                    db, patient_id=patient, visit_id=visit_id, audio_id=aid, transcript_version=1, segment_n=0,
                    role=role, expected_version=version, operation_id=f"op-speaker-order-{version}",
                    actor=actor, actor_context=ctx,
                )

        def to_check():
            return {(item["target_kind"], item["target_field"]): item["reasons"]
                    for item in followup.compute_change_reconfirmations(
                        db, patient_id=patient, visit_id=visit_id, audio_id=aid, actor_context=ctx, allowed=None,
                    )["items"]}

        with homecare_store.transaction(db):
            rec = visit_records.create_tx(db, {"patient_id": patient, "visit_id": visit_id}, actor=actor)
        assign(0, "patient")
        time.sleep(0.01)
        fact = _insert_fact(db, actor, patient, visit_id, source_id=aid, body=raw)
        with homecare_store.transaction(db):
            followup.record_selective_reuse_tx(
                db, kit.REGISTRY, patient_id=patient, visit_id=visit_id, fact_id=fact["fact_id"],
                purpose="record", target_id=rec["record_id"], target_version=rec["version"],
                field="adherence", start=0, end=len(raw),
                operation_id="op-speaker-order-use", actor=actor, actor_context=ctx,
            )
            followup.find_or_create_promise_link_tx(
                db, patient_id=patient, visit_id=visit_id, fact_id=fact["fact_id"], target_kind="carryover",
                summary="毎朝服用の確認", operation_id="op-speaker-order-promise", actor=actor, actor_context=ctx,
            )
            # 聞き取りの事実を経ずに引用した箇所は、出典を保存した時刻と比べる。
            ts.record_provenance_tx(
                db, patient_id=patient, visit_id=visit_id, target_kind="record", target_id=rec["record_id"],
                target_version=1, field="patient_specific", origin_kind="transcript_direct", actor=actor, excerpt=raw,
                audio_id=aid, transcript_version=1, segment_n=0, correction_version=0,
            )
        # 事実を保存する前の割当ては確認済みなので、再確認を求めない。
        assert to_check() == {}

        time.sleep(0.01)
        assign(1, "family")
        changed = ["segment_speaker_changed"]
        assert to_check() == {
            ("record", "adherence"): changed, ("record", "patient_specific"): changed, ("promise", "carryover"): changed,
        }
    finally:
        db.close()


def test_a_speaker_change_between_confirming_and_adopting_a_statement_is_checked_again(tmp_path):
    db, _ = _connect_db(tmp_path, "speaker-before-use.db")
    try:
        actor, patient = kit.staff_and_patient(db)
        _enable_transcript_reuse(db, actor)
        visit_id = visits.create(
            db, kit.REGISTRY,
            {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": DAY},
            actor=actor,
        )["visit_id"]
        raw = "合成薬HHを毎朝飲んでいます。"
        aid = _seed_transcript(db, actor, patient, visit_id, raw)
        ctx = {"staff_id": actor, "auth_method": "session"}
        fact = _insert_fact(db, actor, patient, visit_id, source_id=aid, body=raw)
        with homecare_store.transaction(db):
            rec = visit_records.create_tx(db, {"patient_id": patient, "visit_id": visit_id}, actor=actor)
            curation.set_segment_speaker_tx(
                db, patient_id=patient, visit_id=visit_id, audio_id=aid, transcript_version=1, segment_n=0,
                role="family", expected_version=0, operation_id="op-speaker-between-0", actor=actor, actor_context=ctx,
            )
        time.sleep(0.01)
        with homecare_store.transaction(db):
            followup.record_selective_reuse_tx(
                db, kit.REGISTRY, patient_id=patient, visit_id=visit_id, fact_id=fact["fact_id"],
                purpose="record", target_id=rec["record_id"], target_version=rec["version"],
                field="adherence", start=0, end=len(raw),
                operation_id="op-speaker-between-use", actor=actor, actor_context=ctx,
            )
        items = followup.compute_change_reconfirmations(
            db, patient_id=patient, visit_id=visit_id, audio_id=aid, actor_context=ctx, allowed=None,
        )["items"]
        assert [(item["target_field"], item["reasons"]) for item in items] == [("adherence", ["segment_speaker_changed"])]
    finally:
        db.close()


def test_a_correction_outside_the_adopted_part_of_a_statement_is_not_checked_again(tmp_path):
    db, _ = _connect_db(tmp_path, "adopted-part.db")
    try:
        actor, patient = kit.staff_and_patient(db)
        _enable_transcript_reuse(db, actor)
        visit_id = visits.create(
            db, kit.REGISTRY,
            {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": DAY},
            actor=actor,
        )["visit_id"]
        prefix, used, tail = "こんにちは。", "合成薬JJを毎朝飲んでいます。", "今日はよい天気です。"
        raw = prefix + used + tail
        aid = _seed_transcript(db, actor, patient, visit_id, raw)
        ctx = {"staff_id": actor, "auth_method": "session"}

        def correct(version, start, end, text):
            with homecare_store.transaction(db):
                curation.add_correction_tx(
                    db, patient_id=patient, visit_id=visit_id, audio_id=aid, transcript_version=1, segment_n=0,
                    char_start=start, char_end=end, action="correct", corrected_text=text, expected_version=version,
                    operation_id=f"op-adopted-part-{version}", actor=actor, actor_context=ctx,
                )

        def to_check():
            return sorted(item["target_field"] for item in followup.compute_change_reconfirmations(
                db, patient_id=patient, visit_id=visit_id, audio_id=aid, actor_context=ctx, allowed=None,
            )["items"])

        fact = _insert_fact(db, actor, patient, visit_id, source_id=aid, body=raw)
        with homecare_store.transaction(db):
            rec = visit_records.create_tx(db, {"patient_id": patient, "visit_id": visit_id}, actor=actor)
            followup.record_selective_reuse_tx(
                db, kit.REGISTRY, patient_id=patient, visit_id=visit_id, fact_id=fact["fact_id"],
                purpose="record", target_id=rec["record_id"], target_version=rec["version"],
                field="adherence", start=len(prefix), end=len(prefix + used),
                operation_id="op-adopted-part-use", actor=actor, actor_context=ctx,
            )
        correct(0, len(prefix + used), len(raw), "今日は雨です。")
        assert to_check() == []

        # 元の範囲が分からない出典は、発言のどこが変わっても再確認に残す。
        with homecare_store.transaction(db):
            ts.record_provenance_tx(
                db, patient_id=patient, visit_id=visit_id, target_kind="record", target_id=rec["record_id"],
                target_version=1, field="patient_specific", origin_kind="transcript_direct", actor=actor, excerpt=used,
                audio_id=aid, transcript_version=1, segment_n=0, correction_version=0,
                span_start=0, span_end=len(used),
            )
        assert to_check() == ["patient_specific"]
        correct(1, len(prefix), len(prefix) + 5, "合成薬KK")
        assert to_check() == ["adherence", "patient_specific"]
    finally:
        db.close()


def test_a_quote_removed_from_a_draft_record_is_not_checked_again(tmp_path):
    db, _ = _connect_db(tmp_path, "removed-quote.db")
    try:
        actor, patient = kit.staff_and_patient(db)
        _enable_transcript_reuse(db, actor)
        visit_id = visits.create(
            db, kit.REGISTRY,
            {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": DAY},
            actor=actor,
        )["visit_id"]
        raw = "合成薬LLを毎朝飲んでいます。"
        aid = _seed_transcript(db, actor, patient, visit_id, raw)
        ctx = {"staff_id": actor, "auth_method": "session"}
        fact = _insert_fact(db, actor, patient, visit_id, source_id=aid, body=raw)

        def adopt(version, field, fact_id, text):
            with homecare_store.transaction(db):
                return followup.record_selective_reuse_tx(
                    db, kit.REGISTRY, patient_id=patient, visit_id=visit_id, fact_id=fact_id,
                    purpose="record", target_id=rec["record_id"], target_version=version, field=field,
                    start=0, end=len(text), operation_id=f"op-removed-quote-{version}-{fact_id}", actor=actor, actor_context=ctx,
                )

        def to_check():
            return sorted(item["target_field"] for item in followup.compute_change_reconfirmations(
                db, patient_id=patient, visit_id=visit_id, audio_id=aid, actor_context=ctx, allowed=None,
            )["items"])

        with homecare_store.transaction(db):
            rec = visit_records.create_tx(db, {"patient_id": patient, "visit_id": visit_id}, actor=actor)
        kept = adopt(rec["version"], "patient_specific", fact["fact_id"], raw)
        dropped = adopt(kept["target_version"], "adherence", fact["fact_id"], raw)
        with homecare_store.transaction(db):
            curation.add_correction_tx(
                db, patient_id=patient, visit_id=visit_id, audio_id=aid, transcript_version=1, segment_n=0,
                char_start=0, char_end=5, action="correct", corrected_text="合成薬MM", expected_version=0,
                operation_id="op-removed-quote-correct", actor=actor, actor_context=ctx,
            )
        assert to_check() == ["adherence", "patient_specific"]

        with homecare_store.transaction(db):
            # 記録は全欄をまとめて保存する。残す欄の文も送る。
            emptied = visit_records.update_tx(
                db, rec["record_id"], {"patient_specific": raw, "adherence": ""}, expected_version=dropped["target_version"],
                actor=actor, removed_hearing_uses=[dropped["use_id"]],
            )
        # 外した引用は、保存のたびに引き継がれる出典を含めて対象から外れる。残した引用は対象のまま。
        assert db.execute(
            "SELECT count(*) FROM pharmacy_transcript_provenance WHERE target_kind='record' AND field='adherence'",
        ).fetchone()[0] == 2
        assert to_check() == ["patient_specific"]

        # 訂正前の聞き取りは再採用できない。画面で選べる現在の確認文から新しく聞き取りを保存する。
        with pytest.raises(homecare_store.Conflict, match="version_conflict"):
            adopt(emptied["version"], "adherence", fact["fact_id"], raw)
        page = homecare_api.read(db, "pharmacy/hearings", {"patient": patient, "visit": visit_id, "sources": "1"},
                                 registry=kit.REGISTRY, allowed=None, actor_context=ctx)
        assert [(item["fact_id"], item["stale"]) for item in page["items"]] == [(fact["fact_id"], True)]
        source, = [src for src in page["sources"] if src["source_kind"] == "transcript"]
        assert source["field"] == "seg:0:c:1" and source["body"] == "合成薬MMを毎朝飲んでいます。"
        updated_id, = post(db, actor, patient, visit_id, version=page["visit"]["version"],
                           facts=[select(source, 0, len(source["body"]), purposes=["record"])])
        adopt(emptied["version"], "adherence", updated_id, source["body"])
        assert db.execute("SELECT adherence FROM pharmacy_visit_records WHERE record_id=?",
                          (rec["record_id"],)).fetchone()[0] == source["body"]
        assert to_check() == ["patient_specific"]

        # 新しい確認文に含まれる部分をさらに訂正すると、残した欄も引用し直した欄も再確認が必要になる。
        start = raw.index("毎朝")
        with homecare_store.transaction(db):
            curation.add_correction_tx(
                db, patient_id=patient, visit_id=visit_id, audio_id=aid, transcript_version=1, segment_n=0,
                char_start=start, char_end=start + 2, action="correct", corrected_text="毎晩", expected_version=1,
                operation_id="op-removed-quote-correct-again", actor=actor, actor_context=ctx,
            )
        assert to_check() == ["adherence", "patient_specific"]
    finally:
        db.close()


def test_a_finished_check_returns_only_when_the_adopted_words_change_again(tmp_path):
    db, _ = _connect_db(tmp_path, "finished-check.db")
    try:
        actor, patient = kit.staff_and_patient(db)
        _enable_transcript_reuse(db, actor)
        visit_id = visits.create(
            db, kit.REGISTRY,
            {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": DAY},
            actor=actor,
        )["visit_id"]
        used, tail = "合成薬NNを毎朝飲んでいます。", "今日はよい天気です。"
        raw = used + tail
        aid = _seed_transcript(db, actor, patient, visit_id, raw)
        ctx = {"staff_id": actor, "auth_method": "session"}

        def correct(version, start, end, text):
            time.sleep(0.01)
            with homecare_store.transaction(db):
                curation.add_correction_tx(
                    db, patient_id=patient, visit_id=visit_id, audio_id=aid, transcript_version=1, segment_n=0,
                    char_start=start, char_end=end, action="correct", corrected_text=text, expected_version=version,
                    operation_id=f"op-finished-check-{version}", actor=actor, actor_context=ctx,
                )
            time.sleep(0.01)

        def item():
            [found] = followup.compute_change_reconfirmations(
                db, patient_id=patient, visit_id=visit_id, audio_id=aid, actor_context=ctx, allowed=None,
            )["items"]
            return found

        def resolve(seen, operation_id):
            with homecare_store.transaction(db):
                return followup.record_reconfirmation_tx(
                    db, patient_id=patient, visit_id=visit_id, audio_id=aid, segment_n=0, target_kind="record",
                    target_id=seen["target_id"], target_field=seen["target_field"], target_version=seen["target_version"],
                    reasons=seen["reasons"], status="resolved", expected_impact_digest=seen["impact_digest"],
                    operation_id=operation_id, actor=actor, actor_context=ctx,
                )

        fact = _insert_fact(db, actor, patient, visit_id, source_id=aid, body=raw)
        with homecare_store.transaction(db):
            rec = visit_records.create_tx(db, {"patient_id": patient, "visit_id": visit_id}, actor=actor)
            followup.record_selective_reuse_tx(
                db, kit.REGISTRY, patient_id=patient, visit_id=visit_id, fact_id=fact["fact_id"],
                purpose="record", target_id=rec["record_id"], target_version=rec["version"],
                field="adherence", start=0, end=len(used),
                operation_id="op-finished-check-use", actor=actor, actor_context=ctx,
            )
        correct(0, 0, 5, "合成薬PP")
        first = item()
        assert first["queue_status"] == "pending"
        resolve(first, "op-finished-check-done")

        # 引用していない部分の訂正では、済んだ再確認も、画面で見ていた内容の照合値も変わらない。
        correct(1, len(used), len(raw), "今日は雨です。")
        after = item()
        assert (after["queue_status"], after["impact_digest"]) == ("resolved", first["impact_digest"])

        # 引用した部分が再び変われば待ちに戻り、前の画面からは済みにできない。
        correct(2, 6, 8, "毎晩")
        again = item()
        assert again["queue_status"] == "pending" and again["impact_digest"] != first["impact_digest"]
        with pytest.raises(homecare_store.Conflict, match="version_conflict"):
            resolve(first, "op-finished-check-stale")
        resolve(again, "op-finished-check-again")
        assert item()["queue_status"] == "resolved"
    finally:
        db.close()


# ---- 5. VA47 (#1706): 聞き残しの次回訪問質問戻し ----

def test_the_same_question_for_two_storage_places_stays_two_questions(tmp_path):
    db, _ = _connect_db(tmp_path, "question-storage.db")
    try:
        actor, patient = kit.staff_and_patient(db)
        ctx = {"staff_id": actor, "auth_method": "session"}
        first, second = (visits.create(
            db, kit.REGISTRY,
            {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": day},
            actor=actor,
        )["visit_id"] for day in (DAY, NEXT_DAY))

        def ask(visit_id, storage, number):
            with homecare_store.transaction(db):
                return followup.save_next_question_tx(
                    db, patient_id=patient, source_visit_id=visit_id, method="physical", drug_name="合成薬MM",
                    storage_location=storage, question_summary="残数を確認", operation_id=f"op-question-storage-{number}",
                    actor=actor, actor_context=ctx,
                )

        kitchen, bedroom = ask(first, "台所", 1), ask(first, "寝室", 2)
        assert (kitchen["created"], bedroom["created"]) == (True, True)
        assert ask(first, "台所", 3)["duplicate_prevented"] is True
        kitchen_again = ask(second, "台所", 4)
        items = followup.list_previsit_questions(db, patient_id=patient, actor_context=ctx)["items"]
        assert {item["storage_location"]: sorted(item["merged_question_ids"]) for item in items} == {
            "台所": [kitchen["question_id"], kitchen_again["question_id"]], "寝室": [bedroom["question_id"]],
        }
    finally:
        db.close()


_QUESTION = {"drug_name": "合成薬MM", "storage_location": "台所", "question_summary": "残数を確認"}


def _grouped_questions(db, *, dates=(DAY, NEXT_DAY, "2026-12-28")):
    """2回の訪問から登録した同じ質問。確認方法と理由は訪問ごとに違う。"""
    actor, patient = kit.staff_and_patient(db)
    ctx = SimpleNamespace(actor_context={"staff_id": actor, "auth_method": "session"}, allowed=None,
                          registry=kit.REGISTRY, actor=actor, staff_id=actor)
    days = [visits.create(
        db, kit.REGISTRY,
        {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": day}, actor=actor,
    )["visit_id"] for day in dates]
    sources = (
        {"source_visit_id": days[0], "method": "phone_ok", "reason": "家族が不在"},
        {"source_visit_id": days[1], "method": "physical", "reason": "薬箱が見つからない"},
    )

    def save(operation, **values):
        with homecare_store.transaction(db):
            return followup.save_next_question_tx(
                db, **{**_QUESTION, "patient_id": patient, "actor": actor, "actor_context": ctx.actor_context,
                       "operation_id": f"op-grouped-{operation}", **values})

    asked = [save(f"ask-{n}", **source)["question_id"] for n, source in enumerate(sources)]
    return SimpleNamespace(actor=actor, patient=patient, ctx=ctx, days=days, sources=sources, asked=asked, save=save)


def _question_rows(db):
    return [dict(row) for row in db.execute("SELECT * FROM pharmacy_transcript_next_questions ORDER BY question_id")]


def test_only_the_chosen_questions_of_a_group_are_answered_and_each_keeps_its_own_details(tmp_path):
    db, _ = _connect_db(tmp_path, "question-choice.db")
    try:
        group = _grouped_questions(db)
        first, second = group.asked
        one = group.save("one", **group.sources[1], state="partial", resolution_note="寝室側だけ確認", supersedes=second)
        assert one["superseded_ids"] == [second]
        listed = followup.list_previsit_questions(db, patient_id=group.patient, actor_context=group.ctx.actor_context)
        assert [sorted(item["merged_question_ids"]) for item in listed["items"]] == [[first, one["question_id"]]]

        before = len(_question_rows(db))
        both = group.save("both", **group.sources[1], state="answered", resolution_note="確認済み",
                          supersedes=one["question_id"], supersedes_ids=[one["question_id"], first])
        added = _question_rows(db)[before:]
        assert both["superseded_ids"] == [one["question_id"], first] and len(added) == 2
        # 代表の確認方法・理由・元訪問を、ほかの質問の後継行へ写さない。
        assert {row["supersedes"]: (row["source_visit_id"], row["method"], row["reason"]) for row in added} == {
            one["question_id"]: (group.days[1], "physical", "薬箱が見つからない"),
            first: (group.days[0], "phone_ok", "家族が不在"),
        }
    finally:
        db.close()


def test_a_grouped_answer_keeps_each_target_visit_but_carrying_over_clears_them(tmp_path):
    db, _ = _connect_db(tmp_path, "question-target.db")
    try:
        group = _grouped_questions(db)
        first, second = group.asked
        later = group.save("later", source_visit_id=group.days[2], target_visit_id=group.days[2])["question_id"]
        group.save("partial", **group.sources[1], state="partial", supersedes=second, supersedes_ids=[second, later])
        targets = {row["supersedes"]: row["target_visit_id"] for row in _question_rows(db)}
        assert (targets[second], targets[later]) == (None, group.days[2])
        latest = {row["supersedes"]: row["question_id"] for row in _question_rows(db)}
        group.save("carry", source_visit_id=group.days[2], state="carried_over", supersedes=latest[later],
                   supersedes_ids=[latest[later], first])
        assert {row["target_visit_id"] for row in _question_rows(db) if row["state"] == "carried_over"} == {None}
    finally:
        db.close()


def test_a_changed_or_unrelated_question_refuses_the_whole_answer(tmp_path):
    db, _ = _connect_db(tmp_path, "question-stale.db")
    try:
        group = _grouped_questions(db)
        first, second = group.asked
        bedroom = group.save("bedroom", **group.sources[0], storage_location="寝室")["question_id"]

        def refused(error, match, **values):
            before = _question_rows(db), db.execute("SELECT count(*) FROM audit_events").fetchone()[0]
            with pytest.raises(error, match=match):
                group.save("refused", **{**group.sources[1], "state": "answered", "supersedes": second, **values})
            assert (_question_rows(db), db.execute("SELECT count(*) FROM audit_events").fetchone()[0]) == before

        # 保管場所が違う質問は別の用件なので、まとめて回答済みにしない。
        refused(records.InvalidFields, "", supersedes_ids=[second, bedroom])
        # 元の質問と違う内容・訪問では引き継がない。
        refused(records.InvalidFields, "", storage_location="寝室")
        refused(records.InvalidFields, "", source_visit_id=group.days[0])
        refused(records.InvalidFields, "", supersedes=None, supersedes_ids=[second, first])
        # 別の担当が先に回答した質問が混ざると、選んだ全件を保存しない。
        done = group.save("other", **group.sources[0], state="answered", supersedes=first)["question_id"]
        refused(homecare_store.Conflict, "version_conflict", supersedes_ids=[second, first])
        refused(homecare_store.Conflict, "version_conflict", supersedes_ids=[second, done])
        # 代表が回答済みのときも同じ。単独でもまとめても、回答済みの質問を未確認の一覧へ戻さない。
        for state in ("partial", "carried_over", "answered"):
            for chosen in (None, [done, second]):
                refused(homecare_store.Conflict, "version_conflict", **group.sources[0], state=state, supersedes=done,
                        supersedes_ids=chosen)
        # 回答済みの記録を同じ操作で再送したときは、保存済みの結果を返す。
        again = group.save("other", **group.sources[0], state="answered", supersedes=first)
        assert (again["question_id"], again["idempotent"]) == (done, True)
        # もう一度確かめる用件は、新しい質問として登録できる。
        assert group.save("ask-again", **group.sources[0])["created"] is True
    finally:
        db.close()


def test_a_cancelled_source_visit_refuses_single_and_grouped_answers(tmp_path):
    db, _ = _connect_db(tmp_path, "question-cancelled.db")
    try:
        group = _grouped_questions(db)
        first, second = group.asked
        visits.update(db, kit.REGISTRY, group.days[0], {"status": "cancelled"}, expected_version=1, actor=group.actor)
        before = _question_rows(db), db.execute("SELECT count(*) FROM audit_events").fetchone()[0]
        for source, lead, others in ((0, first, None), (1, second, [second, first])):
            with pytest.raises(ValueError, match="visit_cancelled"):
                group.save("refused", **group.sources[source], state="answered", supersedes=lead, supersedes_ids=others)
            assert (_question_rows(db), db.execute("SELECT count(*) FROM audit_events").fetchone()[0]) == before
    finally:
        db.close()


def test_questions_with_different_summaries_are_never_answered_together(tmp_path):
    db, _ = _connect_db(tmp_path, "question-summaries.db")
    try:
        group = _grouped_questions(db)
        values = {**group.sources[0], "method": "phone_ok"}
        members = [group.save(f"member-{n}", **values, question_summary=f"合成の質問{n}")["question_id"] for n in range(3)]
        before = _question_rows(db), db.execute("SELECT count(*) FROM audit_events").fetchone()[0]
        with pytest.raises(records.InvalidFields):
            group.save("different", **values, question_summary="合成の質問0", state="answered", resolution_note="確認済み",
                       supersedes=members[0], supersedes_ids=members)
        assert (_question_rows(db), db.execute("SELECT count(*) FROM audit_events").fetchone()[0]) == before
    finally:
        db.close()


def test_retrying_a_grouped_answer_returns_the_same_result_only_for_the_same_choice(tmp_path):
    db, _ = _connect_db(tmp_path, "question-retry.db")
    try:
        group = _grouped_questions(db)
        first, second = group.asked
        values = {**group.sources[1], "state": "answered", "resolution_note": "確認済み", "supersedes": second,
                  "supersedes_ids": [second, first]}
        receipt = {"part": "question-receipt", "patient": str(group.patient), "operation_id": "op-grouped-both"}
        assert followup.read(db, receipt, group.ctx) == {"operation_id": "op-grouped-both", "record": None}
        saved = group.save("both", **values)
        rows = _question_rows(db)
        again = group.save("both", **values)
        assert again["idempotent"] is True and again["superseded_ids"] == saved["superseded_ids"] == [second, first]
        found = followup.read(db, receipt, group.ctx)["record"]
        assert (found["question_id"], found["superseded_ids"]) == (saved["question_id"], [second, first])
        for change in ({"supersedes_ids": None}, {"supersedes_ids": [second]}, {"resolution_note": "別の内容"},
                       {"target_visit_id": group.days[1]}):
            with pytest.raises(homecare_store.Conflict, match="version_conflict"):
                group.save("both", **{**values, **change})
        assert _question_rows(db) == rows
    finally:
        db.close()


def test_question_details_are_read_from_the_ledger_only_when_opened(tmp_path):
    db, _ = _connect_db(tmp_path, "question-details.db")
    try:
        # 連絡の日時は今より後にできないので、過去の訪問日を使う
        first_day, next_day, _ = dates = ("2025-01-10", "2025-01-24", "2025-01-28")
        group = _grouped_questions(db, dates=dates)
        first, second = group.asked
        group.save("bedroom", **group.sources[0], storage_location="寝室")
        params = {"patient": str(group.patient), "target_visit": str(group.days[1]), "record_id": str(second)}
        before = db.total_changes
        listed = followup.read(db, {"part": "questions", "patient": params["patient"],
                                    "target_visit": params["target_visit"]}, group.ctx)
        assert all("candidates" not in item for item in listed["items"])

        members = followup.read(db, {"part": "question-members", **params}, group.ctx)["items"]
        assert [(row["question_id"], row["source_visit_date"], row["method"], row["reason"]) for row in members] == [
            (second, next_day, "physical", "薬箱が見つからない"), (first, first_day, "phone_ok", "家族が不在")]

        evidence = {"part": "question-evidence", **params}
        nothing = followup.read(db, evidence, group.ctx)
        assert (nothing["checked"], nothing["candidates"]) == (
            {"source_kind": "contact_log", "since": first_day, "count": 0, "omitted": False}, [])
        assert nothing["unchecked"] == ["mcs_reply", "rx_change"]
        assert db.total_changes == before

        def call(memo, contacted_at):
            who = next(row for row in contacts.recipients(db, group.patient) if row["kind"] == "patient")
            with homecare_store.transaction(db):
                return contacts.record_tx(db, kit.REGISTRY, group.patient, {
                    "purpose": "core.other", "recipient_kind": who["kind"], "recipient_id": who["id"],
                    "channel": "phone", "direction": "in", "result": "replied", "contacted_at": contacted_at, "memo": memo,
                }, actor=group.actor)["contact_id"]

        call("合成薬MMは台所に2錠", "2025-01-09T10:00")  # 聞き残した訪問より前
        call("合成薬ZZは寝室に3錠", f"{first_day}T11:00")
        wrong = call("合成薬MMは台所に9錠", f"{first_day}T12:00")
        with homecare_store.transaction(db):
            contacts.reverse_tx(db, kit.REGISTRY, wrong, "書き間違い", actor=group.actor)
        match = call("合成薬MMは台所に4錠残っています", f"{first_day}T13:00")
        rows = _question_rows(db)
        found = followup.read(db, evidence, group.ctx)
        assert [(row["source_id"], row["record"]["memo"], row["record"]["contacted_at"]) for row in found["candidates"]] == [
            (match, "合成薬MMは台所に4錠残っています", f"{first_day}T13:00")]
        assert found["checked"]["count"] == 2 and found["auto_closed"] is False
        assert _question_rows(db) == rows  # 候補を表示しても質問は未確認のまま

        # 画面が送る項目は、登録済みの問い合わせ項目だけにする。
        assert set(evidence) | {"operation_id"} <= pharmacy_http.ROUTES.read_fields["transcript-followup"]
        # 照合は指定した質問に限る。内訳は選び直すために最新の行を返す。
        assert followup.read(db, {**evidence, "record_id": str(first)}, group.ctx)["question_id"] == first
        group.save("done", **group.sources[1], state="answered", supersedes=second)
        with pytest.raises(homecare_store.Conflict, match="version_conflict"):
            followup.read(db, evidence, group.ctx)
        assert [row["question_id"] for row in
                followup.read(db, {"part": "question-members", **params}, group.ctx)["items"]] == [first]
        # 質問の番号は、同じ患者・対象の訪問の範囲で開く読取りだけが受け付ける。
        elsewhere = group.save("elsewhere", source_visit_id=group.days[2], target_visit_id=group.days[2],
                               question_summary="別の訪問で確認")["question_id"]
        for wrong in ({"record_id": "9999"}, {"record_id": str(elsewhere)}):
            with pytest.raises(ValueError, match="not_found"):
                followup.read(db, {"part": "question-members", **params, **wrong}, group.ctx)
        with pytest.raises(ValueError, match="bad_request"):
            followup.read(db, {"part": "questions", **params}, group.ctx)
        group.ctx.allowed = set()
        for part in ("question-members", "question-evidence", "question-receipt"):
            with pytest.raises(ValueError):
                followup.read(db, {"part": part, **params, "operation_id": "op-grouped-done"}, group.ctx)
    finally:
        db.close()


def test_question_details_go_through_the_registered_route_within_the_launch_scope(tmp_path):
    db, _ = _connect_db(tmp_path, "question-route.db")
    try:
        group = _grouped_questions(db, dates=("2025-01-10", "2025-01-24", "2025-01-28"))
        first, second = group.asked
        links.link(db, group.patient, 101, actor=group.actor)
        # 録音の保存期限が過ぎた訪問の質問も、内訳で読んで一緒に記録できる
        _seed_transcript(db, group.actor, group.patient, group.days[0], "合成薬MMの残数は次回確認します。",
                         delete_after_offset=-3600.0)

        def read(part, allowed, **more):
            return homecare_api.read(db, "pharmacy/transcript-followup", {"patient": group.patient, "part": part, **more},
                                     registry=kit.REGISTRY, allowed=allowed, actor_context=group.ctx.actor_context)

        for allowed in (None, {101}):
            shown, = read("questions", allowed)["items"]
            assert shown["merged_question_ids"] == [second, first]
            opened = {"record_id": shown["question_id"]}
            assert [row["question_id"] for row in read("question-members", allowed, **opened)["items"]] == [second, first]
            assert read("question-evidence", allowed, **opened)["candidates"] == []
        for part in ("question-members", "question-evidence"):
            with pytest.raises(ValueError):
                read(part, {202}, record_id=second)
        saved = group.save("both", **group.sources[1], state="answered", resolution_note="手入力で確認", supersedes=second,
                           supersedes_ids=[second, first])
        assert saved["superseded_ids"] == [second, first] and read("questions", {101})["items"] == []
    finally:
        db.close()


def test_evidence_says_when_older_contacts_were_not_checked(tmp_path):
    db, _ = _connect_db(tmp_path, "question-omitted.db")
    shown = contacts.THREADS_SHOWN
    try:
        group = _grouped_questions(db, dates=("2025-01-10", "2025-01-24", "2025-01-28"))
        for minute in ("10", "11"):
            with homecare_store.transaction(db):
                contacts.record_tx(db, kit.REGISTRY, group.patient, {
                    "purpose": "core.other", "recipient_kind": "patient", "recipient_id": group.patient, "channel": "phone",
                    "direction": "in", "result": "replied", "contacted_at": f"2025-01-11T10:{minute}", "memo": "別の用件",
                }, actor=group.actor)
        contacts.THREADS_SHOWN = 1
        checked = followup.read(db, {"part": "question-evidence", "patient": str(group.patient),
                                     "record_id": str(group.asked[1])}, group.ctx)["checked"]
        assert (checked["count"], checked["omitted"]) == (1, True)
    finally:
        contacts.THREADS_SHOWN = shown
        db.close()


def test_va47_next_questions_aggregation_manual_completion_and_no_auto_close(tmp_path):
    db, _ = _connect_db(tmp_path, "va47.db")
    try:
        actor, patient = kit.staff_and_patient(db)
        v1 = visits.create(
            db, kit.REGISTRY,
            {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": DAY},
            actor=actor,
        )["visit_id"]
        v2 = visits.create(
            db, kit.REGISTRY,
            {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": NEXT_DAY},
            actor=actor,
        )["visit_id"]

        # 過去録音は期限切れ、今回訪問 v2 は録音拒否
        _seed_transcript(db, actor, patient, v1, "合成薬BBの保管場所を確認し忘れました。", delete_after_offset=-3600.0)
        with homecare_store.transaction(db):
            audio.refuse_tx(db, v2, actor=actor)
        ctx = {"staff_id": actor, "auth_method": "session"}

        # 5つの確認方法を区別しつつ、同一用件の重複登録を1行に集約
        with homecare_store.transaction(db):
            q_phys = followup.save_next_question_tx(
                db, patient_id=patient, source_visit_id=v1, target_visit_id=v2,
                method="physical", drug_name="合成薬BB", storage_location="冷蔵庫",
                question_summary="合成薬BBの残数と保管温度を確認", reason="前回不在の家族が管理",
                operation_id="op-q-00001", actor=actor, actor_context=ctx,
            )
            q_same = followup.save_next_question_tx(
                db, patient_id=patient, source_visit_id=v1, target_visit_id=v2,
                method="physical", drug_name="合成薬BB", storage_location="冷蔵庫",
                question_summary="合成薬BBの残数と保管温度を確認",
                operation_id="op-q-00002", actor=actor, actor_context=ctx,
            )
            q_phone = followup.save_next_question_tx(
                db, patient_id=patient, source_visit_id=v1, target_visit_id=v2,
                method="phone_ok", drug_name="合成薬CC",
                question_summary="朝の飲み忘れ回数を確認",
                operation_id="op-q-00003", actor=actor, actor_context=ctx,
            )
        assert q_same["duplicate_prevented"] is True and q_same["question_id"] == q_phys["question_id"]

        listed = followup.list_previsit_questions(db, patient_id=patient, target_visit_id=v2, actor_context=ctx, allowed=None)
        assert listed["recording_refused"] is True
        assert listed["manual_entry_available"] is True
        assert len(listed["items"]) == 2
        phys_row = next(i for i in listed["items"] if i["question_id"] == q_phys["question_id"])
        assert phys_row["audio_expired"] is True and phys_row["can_manual_complete"] is True
        assert phys_row["method_label"] == "現物を確認"

        # 内容不一致のMCS返信では候補にもならず自動消込されない
        no_match = followup.reconcile_question_candidates(
            db, patient_id=patient, question_id=q_phys["question_id"],
            mcs_replies=[{"id": 1, "body": "承知しました。ありがとうございます。"}, {"id": 2, "body": "合成薬ZZは問題ありません。"}],
        )
        assert no_match["auto_closed"] is False
        assert no_match["candidates"] == [] and no_match["ignored_count"] == 2
        assert db.execute("SELECT state FROM pharmacy_transcript_next_questions WHERE question_id=?", (q_phys["question_id"],)).fetchone()[0] == "open"

        # 一致する返信・連絡は候補提示のみで自動消込しない
        matched = followup.reconcile_question_candidates(
            db, patient_id=patient, question_id=q_phys["question_id"],
            mcs_replies=[{"id": 3, "body": "合成薬BBは冷蔵庫に3本残っています。"}],
            contact_logs=[{"contact_id": 9, "memo": "家族から合成薬BBの保管状況を確認"}],
        )
        assert matched["auto_closed"] is False
        assert matched["requires_human_confirmation"] is True
        assert len(matched["candidates"]) == 2
        assert db.execute("SELECT state FROM pharmacy_transcript_next_questions WHERE question_id=?", (q_phys["question_id"],)).fetchone()[0] == "open"

        # 過去録音期限切れ＆今回録音拒否でも手入力で partial -> answered を追記保存できる
        with homecare_store.transaction(db):
            q_partial = followup.save_next_question_tx(
                db, patient_id=patient, source_visit_id=v1, target_visit_id=v2,
                method="physical", drug_name="合成薬BB", storage_location="冷蔵庫",
                question_summary="合成薬BBの残数と保管温度を確認",
                state="partial", resolution_note="本数は確認、温度は次回再確認",
                supersedes=q_phys["question_id"], operation_id="op-q-00004",
                actor=actor, actor_context=ctx,
            )
            q_answered = followup.save_next_question_tx(
                db, patient_id=patient, source_visit_id=v1, target_visit_id=v2,
                method="physical", drug_name="合成薬BB", storage_location="冷蔵庫",
                question_summary="合成薬BBの残数と保管温度を確認",
                state="answered", resolution_note="冷蔵庫で適切保管を確認完了",
                supersedes=q_partial["question_id"], operation_id="op-q-00005",
                actor=actor, actor_context=ctx,
            )
        assert q_partial["state"] == "partial" and q_answered["state"] == "answered"

        # 回答済みは既定の未確認一覧から外れ、phone_ok の質問だけ残る
        after = followup.list_previsit_questions(db, patient_id=patient, target_visit_id=v2, actor_context=ctx, allowed=None)
        assert [i["question_id"] for i in after["items"]] == [q_phone["question_id"]]

        # 最長の操作IDでも、まとめて答えた質問は1件ずつ回答済みになる
        # （同じ用件だけをまとめられるので、同じ質問を3回の訪問から登録する）
        later = [visits.create(
            db, kit.REGISTRY,
            {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": day},
            actor=actor,
        )["visit_id"] for day in ("2026-12-11", "2026-12-12")]
        with homecare_store.transaction(db):
            members = [followup.save_next_question_tx(
                db, patient_id=patient, source_visit_id=source, target_visit_id=v2, method="phone_ok",
                question_summary="合成の質問", operation_id=f"op-q-member-{source}", actor=actor, actor_context=ctx,
            )["question_id"] for source in (v1, *later)]
            merged = followup.save_next_question_tx(
                db, patient_id=patient, source_visit_id=v1, target_visit_id=v2, method="phone_ok",
                question_summary="合成の質問", state="answered", resolution_note="確認済み", supersedes=members[0],
                supersedes_ids=members, operation_id="q" * 80, actor=actor, actor_context=ctx)
        assert merged["superseded_ids"] == members
        assert [row[0] for row in db.execute(
            "SELECT supersedes FROM pharmacy_transcript_next_questions WHERE state='answered' AND supersedes>=? "
            "ORDER BY supersedes", (members[0],))] == members

        # 二重 supersedes は競合エラー
        with pytest.raises(homecare_store.Conflict, match="version_conflict"):
            with homecare_store.transaction(db):
                followup.save_next_question_tx(
                    db, patient_id=patient, source_visit_id=v1, target_visit_id=v2,
                    method="physical", question_summary="競合テスト",
                    state="carried_over", supersedes=q_phys["question_id"],
                    operation_id="op-q-00006", actor=actor, actor_context=ctx,
                )
    finally:
        db.close()


def test_va46_lifecycle_modes_va39_block_and_scope_guards(tmp_path):
    db, _ = _connect_db(tmp_path, "va46_modes.db")
    try:
        actor, patient = kit.staff_and_patient(db)
        _enable_transcript_reuse(db, actor)
        visit_id = visits.create(
            db, kit.REGISTRY,
            {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": DAY},
            actor=actor,
        )["visit_id"]
        raw_seg = "合成薬DDはS1が朝に飲んだと述べました。"
        _seed_transcript(db, actor, patient, visit_id, raw_seg)
        ctx = {"staff_id": actor, "auth_method": "session"}

        # 1) VA45: 確定記録に会話原文・話者ラベル（S1）が混入していると VA39 検査で外部宛先を拒否
        with homecare_store.transaction(db):
            tainted_rec = visit_records.create_tx(
                db,
                {
                    "patient_id": patient,
                    "visit_id": visit_id,
                    "patient_specific": "確認済み。",
                    "consultation": raw_seg,
                },
                actor=actor,
            )
            tainted_rec = visit_records.confirm_tx(
                db, kit.REGISTRY, tainted_rec["record_id"], expected_version=tainted_rec["version"], actor=actor,
            )
        f_tainted = _insert_fact(
            db, actor, patient, visit_id, source_kind="record", source_id=tainted_rec["record_id"],
            source_version=tainted_rec["version"], field="consultation", body=raw_seg,
            purposes=["doctor"],
        )
        plan = followup.build_selective_reuse_plan(
            db, patient_id=patient, visit_id=visit_id, fact_ids=[f_tainted["fact_id"]],
            record_id=tainted_rec["record_id"], actor_context=ctx, allowed=None,
        )
        doc_dest = next(d for d in plan["items"][0]["destinations"] if d["purpose"] == "doctor")
        assert doc_dest["allowed"] is False

        # 2) VA46: 下書き記録→editing_diff、提供済み報告書→provided_historical_ref
        v2 = visits.create(
            db, kit.REGISTRY,
            {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": NEXT_DAY},
            actor=actor,
        )["visit_id"]
        aid2 = _seed_transcript(db, actor, patient, v2, "合成薬EEの用量を次回確認します。")
        with homecare_store.transaction(db):
            draft_rec = visit_records.create_tx(
                db, {"patient_id": patient, "visit_id": v2, "consultation": "下書き入力中"}, actor=actor,
            )
        f_draft = _insert_fact(
            db, actor, patient, v2, source_id=aid2, field="seg:0:c:0",
            body="合成薬EEの用量を次回確認します。", purposes=["record"],
        )
        now = time.time()
        with homecare_store.transaction(db):
            followup.record_selective_reuse_tx(
                db, kit.REGISTRY, patient_id=patient, visit_id=v2, fact_id=f_draft["fact_id"],
                purpose="record", target_id=draft_rec["record_id"], target_version=draft_rec["version"],
                field="consultation", start=0, end=10,
                operation_id="op-draft-adopt-01", actor=actor, actor_context=ctx,
            )
            org_id = db.execute(
                "INSERT INTO organizations(name,kind,phone,active,version,created_at,updated_at) "
                "VALUES('合成医院','medical','000',1,1,?,?)",
                (now, now),
            ).lastrowid
            doc_id = db.execute(
                "INSERT INTO documents(patient_id,kind,schema_version,visit_id,recipient_organization_id,"
                "recipient_relation,status,draft_json,confirmed_version,created_by,version,created_at,updated_at) "
                "VALUES(?,'pharmacy.visit_report',1,?,?,'physician','confirmed',NULL,1,?,1,?,?)",
                (patient, v2, org_id, actor, now, now),
            ).lastrowid
            db.execute(
                "INSERT INTO document_versions(document_id,confirmed_version,schema_version,values_json,header_json,"
                "digest,draft_version,reason,confirmed_by,confirmed_at) "
                "VALUES(?,1,1,'{}','{}',?,1,'',?,?)",
                (doc_id, "e" * 64, actor, now),
            )
            db.execute(
                "INSERT INTO document_provisions(document_id,confirmed_version,method,provided_on,note,actor,created_at) "
                "VALUES(?,1,'fax',?,'',?,?)",
                (doc_id, NEXT_DAY, actor, now),
            )
            ts.record_provenance_tx(
                db, patient_id=patient, visit_id=v2, target_kind="report", target_id=doc_id,
                target_version=1, field="key_message", origin_kind="reused_transcript", actor=actor,
                excerpt="合成薬EEの用量を次回確認", audio_id=aid2, transcript_version=1,
                segment_n=0, correction_version=0, hearing_fact_id=f_draft["fact_id"],
            )
            curation.add_correction_tx(
                db, patient_id=patient, visit_id=v2, audio_id=aid2, transcript_version=1,
                segment_n=0, char_start=0, char_end=5, action="correct", corrected_text="合成薬FF",
                expected_version=0, operation_id="op-corr-v2-0001", actor=actor, actor_context=ctx,
            )

        reconf = followup.compute_change_reconfirmations(
            db, patient_id=patient, visit_id=v2, audio_id=aid2, actor_context=ctx, allowed=None,
        )
        modes = {item["target_kind"]: item["handling_mode"] for item in reconf["items"]}
        assert modes["record"] == "editing_diff"
        assert modes["report"] == "provided_historical_ref"
        report = next(item for item in reconf["items"] if item["target_kind"] == "report")
        assert report["provided_date_state"] == "unknown"
        assert "日付の確認が必要" in report["handling_label"]

        # 3) 権限外スコープ・未サインインの fail-closed 確認
        with pytest.raises(ValueError, match="project_not_allowed"):
            followup.list_previsit_questions(db, patient_id=patient, actor_context=ctx, allowed={999999})
        with pytest.raises(ValueError, match="auth_required"):
            followup.list_previsit_questions(db, patient_id=patient, actor_context=None, allowed=None)
    finally:
        db.close()


def test_selective_profile_save_preserves_existing_text_and_pins_the_appended_range(db):
    actor, patient = kit.staff_and_patient(db)
    _enable_transcript_reuse(db, actor)
    visit = visits.create(db, kit.REGISTRY, {
        "patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": DAY,
    }, actor=actor)["visit_id"]
    text = "次回は手袋をお願いします。"
    aid = _seed_transcript(db, actor, patient, visit, text)
    fact = _insert_fact(db, actor, patient, visit, source_id=aid, body=text, purposes=["profile"])
    before = {"supplies": "合成の既存メモ", "pending": "別の確認事項"}
    current = records.update(db, "patient", patient, {"profile": before},
                             expected_version=records.get(db, "patient", patient)["version"], actor=actor, registry=kit.REGISTRY)
    context = {"staff_id": actor, "resident": True, "auth_method": "session"}
    api = {"registry": kit.REGISTRY, "allowed": None, "actor_context": context}

    def plan():
        data = homecare_api.read(db, "pharmacy/transcript-followup", {
            "part": "selective-plan", "patient": patient, "visit": visit, "fact_ids": str(fact["fact_id"]),
        }, **api)
        return data["items"][0]

    destination, = plan()["destinations"]
    target, = destination["targets"]
    assert destination["purpose"] == "profile" and destination["allowed"]
    assert (target["target_id"], target["target_version"]) == (patient, current["version"])
    assert "supplies" in {f["field"] for f in target["fields"]}
    start = text.index("手袋")
    payload = {
        "actor": actor, "patient": patient, "visit": visit, "fact_id": fact["fact_id"], "purpose": "profile",
        "target_id": target["target_id"], "target_version": target["target_version"], "field": "supplies",
        "start": start, "end": len(text), "addition": "次回持参", "decision": "saved", "operation_id": "op-profile-save-001",
    }

    def save_profile(body):
        return homecare_api.write(db, "pharmacy/transcript-followup.reuse", body, **api)["record"]

    saved = save_profile(payload)
    assert saved["status"] == "saved" and saved["target_version"] == current["version"] + 1
    assert save_profile(payload)["use_id"] == saved["use_id"]
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        save_profile(dict(payload, field="pending", operation_id="op-profile-save-002"))

    fresh = homecare_api.read(db, "patient", {"patient": patient, "profile": "1"}, **api)["patient"]
    inserted = text[start:] + "\n" + payload["addition"]
    prefix = before["supplies"] + "\n"
    assert fresh["profile"] == before | {"supplies": prefix + inserted}
    assert fresh["version"] == saved["target_version"]
    reread = plan()
    assert reread["destinations"][0]["targets"][0]["target_version"] == fresh["version"]
    use, = reread["history"]
    assert (use["use_id"], use["field"], use["target_version"]) == (saved["use_id"], "supplies", fresh["version"])
    row, = db.execute(
        "SELECT u.offset,u.length,p.span_start,p.span_end,p.excerpt_digest FROM pharmacy_hearing_uses u "
        "JOIN pharmacy_transcript_provenance p ON p.hearing_fact_id=u.fact_id AND p.target_kind=u.purpose "
        "AND p.target_id=u.target_id AND p.target_version=u.target_version AND p.field=u.field WHERE u.use_id=?",
        (saved["use_id"],),
    )
    assert row["span_start"] == row["offset"] == len(prefix)
    assert row["span_end"] == row["offset"] + row["length"] == len(prefix + inserted)
    assert row["excerpt_digest"] == hashlib.sha256(inserted.encode()).hexdigest()


@pytest.mark.parametrize("selective", [True, False], ids=["transcript-followup", "hearing-reuse"])
@pytest.mark.parametrize("purpose,field,previous,expected", [
    ("profile", "supplies", "持参する物品", "　手袋を希望。"),
    ("profile", "supplies", "", "手袋を希望。"),
    ("carryover", "body", "", "手袋を希望。"),
])
def test_reuse_tracks_the_saved_text_without_moving_the_source_selection(db, selective, purpose, field, previous, expected):
    actor, patient = kit.staff_and_patient(db)
    _enable_transcript_reuse(db, actor)
    visit = visits.create(db, kit.REGISTRY, {
        "patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": DAY,
    }, actor=actor)["visit_id"]
    raw = "次回は　手袋を希望。 　以上です。"
    start, end = raw.index("　"), raw.index("以上")
    _seed_transcript(db, actor, patient, visit, raw)
    api = {"registry": kit.REGISTRY, "allowed": None,
           "actor_context": {"staff_id": actor, "resident": True, "auth_method": "session"}}
    page = homecare_api.read(db, "pharmacy/hearings", {"patient": patient, "visit": visit, "sources": "1"}, **api)
    source, = [s for s in page["sources"] if s["source_kind"] == "transcript"]
    fact, = post(db, actor, patient, visit, facts=[select(source, 0, len(raw), purposes=[purpose])])
    if previous:
        records.update(db, "patient", patient, {"profile": {field: previous}},
                       expected_version=records.get(db, "patient", patient)["version"], actor=actor, registry=kit.REGISTRY)
    if selective:
        plan = homecare_api.read(db, "pharmacy/transcript-followup", {
            "part": "selective-plan", "patient": patient, "visit": visit, "fact_ids": str(fact),
        }, **api)
        target, = plan["items"][0]["destinations"][0]["targets"]
        saved = homecare_api.write(db, "pharmacy/transcript-followup.reuse", {
            "actor": actor, "patient": patient, "visit": visit, "fact_id": fact, "purpose": purpose, "field": field,
            "target_id": target["target_id"], "target_version": target["target_version"],
            "start": start, "end": end, "decision": "saved", "operation_id": "op-reuse-trimmed-001",
        }, **api)["record"]
    else:
        saved = save(db, choice(db, (actor, patient, visit, fact), purpose, field, start=start, end=end))

    if purpose == "profile":
        value = homecare_api.read(db, "patient", {"patient": patient, "profile": "1"}, **api)["patient"]["profile"][field]
    else:
        value = db.execute("SELECT body FROM visit_carryovers WHERE carryover_id=?", (saved["target_id"],)).fetchone()[0]
    prefix = previous + "\n" if previous else ""
    assert value == prefix + expected
    use = db.execute("SELECT * FROM pharmacy_hearing_uses WHERE use_id=?", (saved["use_id"],)).fetchone()
    assert (use["start"], use["end"]) == (start, end)
    assert (use["offset"], use["length"]) == (len(prefix), len(expected))
    assert use["field_digest"] == hashlib.sha256(value.encode()).hexdigest()
    assert use["inserted_digest"] == hashlib.sha256(expected.encode()).hexdigest()
    if selective:
        prov = db.execute("SELECT * FROM pharmacy_transcript_provenance WHERE provenance_id=?",
                          (saved["provenance_id"],)).fetchone()
        assert (prov["span_start"], prov["span_end"]) == (len(prefix), len(value))
        assert prov["excerpt_digest"] == use["inserted_digest"]


def test_a_reuse_plan_names_the_drafts_it_can_be_saved_to(tmp_path):
    db, _ = _connect_db(tmp_path, "va45-targets.db")
    try:
        actor, patient = kit.staff_and_patient(db)
        _enable_transcript_reuse(db, actor)
        visit_id = visits.create(
            db, kit.REGISTRY,
            {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": DAY},
            actor=actor,
        )["visit_id"]
        body = "合成薬AAを朝食後に続けています。"
        aid = _seed_transcript(db, actor, patient, visit_id, body)
        fact = _insert_fact(db, actor, patient, visit_id, source_id=aid, body=body, speaker="patient", certainty="direct",
                            purposes=["record", "carryover"])
        ctx = {"staff_id": actor, "auth_method": "session"}

        def targets():
            plan = followup.build_selective_reuse_plan(
                db, patient_id=patient, visit_id=visit_id, fact_ids=[fact["fact_id"]], actor_context=ctx, allowed=None)
            return {row["purpose"]: row["targets"] for row in plan["items"][0]["destinations"]}

        assert targets()["record"] == [], "下書きが無いときは、番号を推測させない"
        with homecare_store.transaction(db):
            draft = visit_records.create_tx(db, {"patient_id": patient, "visit_id": visit_id, "guidance": "合成の説明"}, actor=actor)
        with homecare_store.transaction(db):
            visit_records.update_tx(db, draft["record_id"], {"guidance": "合成の説明2"}, expected_version=1, actor=actor)
        [record] = targets()["record"]
        assert (record["target_id"], record["target_version"]) == (draft["record_id"], 2)
        assert {"field": "adherence", "label": visit_records.LABELS["adherence"]} in record["fields"]

        with homecare_store.transaction(db):
            saved = followup.record_selective_reuse_tx(
                db, kit.REGISTRY, patient_id=patient, visit_id=visit_id, fact_id=fact["fact_id"], purpose="record",
                target_id=record["target_id"], target_version=record["target_version"], field="adherence",
                start=0, end=len(body), operation_id="op-named-target-001", actor=actor, actor_context=ctx)
        assert targets()["record"][0]["target_version"] == saved["target_version"] == 3
    finally:
        db.close()

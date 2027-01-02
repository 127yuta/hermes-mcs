"""VA51 (#1710): 訪問録音 1日通し業務結合試験・4モード比較・段階的切戻し・境界異常継続性。

完全合成データと一時ファイル SQLite DB のみを使用し、以下を通しで検証する:
1. 同一合成患者の1日通し業務（午前準備→録音と印 VA32→一時中断→次患者切替→帰局確認再開 VA33→
   話者役割/数値訂正 VA34/VA36→複数申告差異照合 VA41→11欄/用件選択/個別再利用 VA40/VA44/VA45→
   報告・外部共有/クラウド除外 VA39→担当交代→翌日の次回確認質問 VA47）。
2. VA30（homecare_audio_workflow_metrics）による manual / asr_only / with_diarization / with_candidates の
   4モード比較、端末別（pc/tablet/phone）の母数・中央値・最大・未完了理由、受入表（合成試験・実機・未検証）。
3. 利用中止条件と段階的切戻し（候補だけ停止→分離だけ停止→認識停止→手入力切戻し）および、
   患者混入・確定記録の無断変更・外部推論流出・無断用件登録・重要発言誤帰属が作業時間短縮で相殺されないこと。
4. 同日2訪問・未確定離脱・期限削除・次回訂正・他端末追記・他職員への私的内容非露出、および
   低メモリ/モデル未導入/音声欠け/返答消失/役割撤回時の旧業務継続。
"""
from __future__ import annotations

import base64
from datetime import date, timedelta
import statistics
import time

import pytest

import homecare_api
import homecare_audio as audio
import homecare_audio_diarization_store as diarization
import homecare_audio_retention as retention
import homecare_audio_workflow_metrics as wf
import homecare_catalog
import homecare_links as links
import homecare_memos
import homecare_records as records
from homecare_store import Conflict, transaction
import homecare_testkit as kit
import homecare_transcript_curation as curation
import homecare_transcript_projections as projections
import homecare_transcription
import homecare_visits as visits
import pharmacy_prescriptions as prescriptions
import pharmacy_records_reports as visit_records
import pharmacy_transcript_candidates as candidates
import pharmacy_transcript_clinical as tc
import pharmacy_transcript_followup as followup
import pharmacy_transcript_sources as ts

REGISTRY = homecare_catalog.registry(["pharmacy"])
TAG_A = "a" * 32
TAG_B = "b" * 32


def _session(actor: int, tag: str = TAG_A) -> dict:
    return {"staff_id": actor, "resident": True, "auth_method": "session", "session_tag": tag}


def _set_flag(db, key: str, value: bool, actor: int, *, module: str = "core") -> None:
    raw = "true" if value else "false"
    if db.execute("SELECT 1 FROM homecare_settings WHERE key=?", (key,)).fetchone():
        db.execute(
            "UPDATE homecare_settings SET value_json=?,version=version+1,updated_by=?,updated_at=? WHERE key=?",
            (raw, actor, time.time(), key),
        )
    else:
        db.execute(
            "INSERT INTO homecare_settings(key,module,value_json,updated_by,updated_at,created_at) "
            "VALUES(?,?,?,?,1,1)",
            (key, module, raw, actor),
        )


def _setup_staff_and_patients(db):
    staff_a = records.create(
        db, "staff", {"name": "合成 薬剤師A", "qualifications": ["pharmacy.pharmacist"]},
        actor=None, registry=REGISTRY,
    )["staff_id"]
    staff_b = records.create(
        db, "staff", {"name": "合成 薬剤師B", "qualifications": ["pharmacy.pharmacist"]},
        actor=staff_a, registry=REGISTRY,
    )["staff_id"]
    patient_a = records.create(
        db, "patient", {"name": "合成 花子", "phone": "0"}, actor=staff_a, registry=REGISTRY,
    )["patient_id"]
    patient_b = records.create(
        db, "patient", {"name": "合成 太郎", "phone": "0"}, actor=staff_a, registry=REGISTRY,
    )["patient_id"]
    links.link(db, patient_a, 101, actor=staff_a)
    links.link(db, patient_b, 102, actor=staff_a)
    _set_flag(db, audio.ENABLED_KEY, True, staff_a)
    _set_flag(db, diarization.DIARIZATION_ENABLED_KEY, True, staff_a)
    _set_flag(db, ts.TRANSCRIPT_REUSE_SETTING, True, staff_a, module="pharmacy")
    today = visits.site_today()
    for pid in (patient_a, patient_b):
        homecare_api.write(
            db,
            "audio-consent.record",
            {
                "actor": staff_a,
                "patient": pid,
                "expected_version": 0,
                "values": {"explained_on": today, "recipient": "self", "recording": "agreed"},
            },
            registry=REGISTRY,
            allowed=None,
        )
        with transaction(db):
            diarization.record_tx(
                db,
                pid,
                {
                    "explained_on": today,
                    "explanation_version": "v1",
                    "recipient": "self",
                    "decision": "agreed",
                },
                expected_version=0,
                actor=staff_a,
            )
    return staff_a, staff_b, patient_a, patient_b


def _create_visit(db, *, actor: int, patient_id: int, staff_id: int, visit_date: str, start_time: str = "09:30") -> dict:
    return visits.create(
        db,
        REGISTRY,
        {
            "patient_id": patient_id,
            "staff_id": staff_id,
            "kind": "pharmacy.home_visit",
            "visit_date": visit_date,
            "start_time": start_time,
            "status": "planned",
        },
        actor=actor,
    )


def _record_and_seed_transcript(
    db,
    *,
    actor: int,
    visit_id: int,
    statements: list[tuple[int, int, str]],
    stop_reason: str = "stopped",
    now: float,
    session_tag: str = TAG_A,
    marks: list[tuple[int, str, str]] = (),
    patient_id: int | None = None,
    allowed: set[int] | None = None,
) -> tuple[int, list[dict]]:
    ctx = _session(actor, session_tag)
    shown = audio.status(db, visit_id, actor_context=ctx, now=now)
    created_marks: list[dict] = []
    with transaction(db):
        seg = audio.start_tx(
            db, visit_id, actor=actor, actor_context=ctx,
            expected_version=shown["visit_version"], consent_id=shown["consent_id"], now=now,
        )
        for sec in range(max(2, len(statements))):
            audio.piece_tx(
                db, visit_id, seg["audio_id"], sec, base64.b64encode(b"\x05" * 32000).decode(),
                actor=actor, actor_context=ctx, now=now + sec + 1,
            )
        for idx, (offset, op_id, label) in enumerate(marks, 1):
            created_marks.append(
                projections.add_mark_tx(
                    db,
                    visit_id=visit_id,
                    patient_id=patient_id,
                    audio_id=seg["audio_id"],
                    sample_offset=offset,
                    client_seq=idx,
                    operation_id=op_id,
                    label=label,
                    actor=actor,
                    actor_context=ctx,
                    allowed=allowed,
                    now=now + len(statements) + idx,
                )
            )
        audio.stop_tx(
            db, visit_id, seg["audio_id"], max(2, len(statements)) - 1,
            actor=actor, actor_context=ctx, reason=stop_reason, now=now + len(statements) + len(marks) + 2,
        )
    audio_id = seg["audio_id"]
    with transaction(db):
        db.execute(
            "INSERT INTO visit_transcripts(audio_id,audio_version,model_digest,state,segment_count,created_at,updated_at) "
            "VALUES(?,1,?,?,?,?,?)",
            (audio_id, "0" * 64, "ready" if statements else "queued", len(statements), now + 20, now + 20),
        )
        db.executemany(
            "INSERT INTO visit_transcript_segments(audio_id,n,start_sample,end_sample,text) VALUES(?,?,?,?,?)",
            [(audio_id, n, s, e, t) for n, (s, e, t) in enumerate(statements)],
        )
    return audio_id, created_marks


# ---- 1. 同一合成患者での1日通し業務結合試験 ----

def test_va51_full_day_visit_workflow_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setattr(homecare_transcription, "ready", lambda db, **kw: True)
    db = kit.connect(tmp_path / "day_e2e.db")
    try:
        staff_a, staff_b, patient_a, patient_b = _setup_staff_and_patients(db)
        today = visits.site_today()
        tomorrow = (date.fromisoformat(today) + timedelta(days=1)).isoformat()
        now = time.time() - 600.0
        ctx_a = _session(staff_a, TAG_A)
        ctx_b = _session(staff_b, TAG_B)

        # (1) 午前の訪問準備（処方・予定作成）
        prescriptions.create(
            db,
            {
                "patient_id": patient_a,
                "issued_on": today,
                "institution": "合成医院",
                "lines": [kit.rx_line("合成薬AA", days=14)],
            },
            actor=staff_a,
        )
        visit_a_am = _create_visit(db, actor=staff_a, patient_id=patient_a, staff_id=staff_a, visit_date=today, start_time="09:30")
        visit_b = _create_visit(db, actor=staff_a, patient_id=patient_b, staff_id=staff_a, visit_date=today, start_time="11:00")

        # (2) 録音と印（VA32）＋一時中断（interrupted）
        raw_seg0 = "合成薬AAは毎朝5錠を飲んだと本人が話しました。"
        raw_seg1 = "いえ、棚にはそのまま残っていて昨夜は飲んでいません。先生が減量していいと言ったと聞きました。"
        raw_seg2 = "次回までに合成薬AAの保管場所と残数を現物確認します。"
        audio_a, marks_a = _record_and_seed_transcript(
            db,
            actor=staff_a,
            visit_id=visit_a_am["visit_id"],
            statements=[
                (0, 16000, raw_seg0),
                (16000, 32000, raw_seg1),
                (32000, 48000, raw_seg2),
            ],
            stop_reason="interrupted",
            now=now,
            marks=[(12000, "op-e2e-mark-001", "用量と申告差異")],
            patient_id=patient_a,
            allowed={101},
        )
        assert len(marks_a) == 1
        stop_summary = projections.recording_stop_summary(
            db, visit_id=visit_a_am["visit_id"], patient_id=patient_a,
            audio_id=audio_a, actor_context=ctx_a, allowed={101},
        )
        assert stop_summary["has_gap"] is True
        assert stop_summary["mark_count"] == 1

        # (3) 次の患者へ切替（patient_b の録音・隔離確認）
        audio_b, _ = _record_and_seed_transcript(
            db,
            actor=staff_a,
            visit_id=visit_b["visit_id"],
            statements=[(0, 16000, "合成患者Bの別薬剤合成薬ZZは問題ありません。")],
            stop_reason="stopped",
            now=now + 120.0,
            patient_id=patient_b,
            allowed={102},
        )
        assert audio_b != audio_a

        # (4) 帰局確認再開（VA33）: 印の解決・確認状態保存・他患者非混入
        review_sum = projections.review_summary_for_visits(
            db, [visit_a_am["visit_id"]], staff_id=staff_a, allowed={101},
        )
        assert len(review_sum["items"]) == 1
        assert review_sum["items"][0]["patient_id"] == patient_a
        resolved_marks = projections.resolve_marks_for_transcript(
            db, visit_a_am["visit_id"], patient_a, audio_a, 1,
            actor_context=ctx_a, allowed={101},
        )
        assert resolved_marks["marks"][0]["status"] == "matched"
        assert resolved_marks["marks"][0]["segment_n"] == 0
        with transaction(db):
            rev = projections.set_review_state_tx(
                db, staff_id=staff_a, patient_id=patient_a, visit_id=visit_a_am["visit_id"],
                audio_id=audio_a, transcript_version=1, state="deferred",
                last_segment_n=0, last_mark_id=marks_a[0]["mark_id"], expected_version=0,
                actor_context=ctx_a, allowed={101}, now=now + 300.0,
            )
            rev = projections.set_review_state_tx(
                db, staff_id=staff_a, patient_id=patient_a, visit_id=visit_a_am["visit_id"],
                audio_id=audio_a, transcript_version=1, state="reviewed",
                last_segment_n=2, last_mark_id=marks_a[0]["mark_id"], expected_version=rev["version"],
                actor_context=ctx_a, allowed={101}, now=now + 305.0,
            )
        assert rev["state"] == "reviewed"

        # (5) 話者役割訂正（VA34）・数値訂正（VA36: 5錠 -> 0.5錠、原文不変）
        with transaction(db):
            curation.set_speaker_role_tx(
                db, patient_id=patient_a, visit_id=visit_a_am["visit_id"],
                audio_id=audio_a, transcript_version=1, speaker_label="S1",
                role="patient", expected_version=0, operation_id="op-e2e-role-s1",
                actor=staff_a, actor_context=ctx_a, allowed={101}, now=now + 310.0,
            )
            curation.set_segment_speaker_tx(
                db, patient_id=patient_a, visit_id=visit_a_am["visit_id"],
                audio_id=audio_a, transcript_version=1, segment_n=1,
                speaker_label="S2", role="family", display_name="長女",
                subject_role="patient", certainty="reported", expected_version=0,
                operation_id="op-e2e-seg-spk1", actor=staff_a, actor_context=ctx_a,
                allowed={101}, now=now + 315.0,
            )
            pos_5 = raw_seg0.index("5錠")
            corr = curation.add_correction_tx(
                db, patient_id=patient_a, visit_id=visit_a_am["visit_id"],
                audio_id=audio_a, transcript_version=1, segment_n=0,
                char_start=pos_5, char_end=pos_5 + 2, action="correct", corrected_text="0.5錠",
                heard_audio=True, expected_version=0, operation_id="op-e2e-corr-001",
                actor=staff_a, actor_context=ctx_a, allowed={101}, now=now + 320.0,
            )
        assert corr["version"] == 1
        assert db.execute(
            "SELECT text FROM visit_transcript_segments WHERE audio_id=? AND n=0", (audio_a,)
        ).fetchone()[0] == raw_seg0

        # (6) 複数の申告差異照合（VA41）＋ 11欄用件選択（VA40）
        corrected_seg0_len = len(raw_seg0.replace("5錠", "0.5錠"))
        ctx_seg0 = tc.prepare_transcript_usage_context(
            db, patient_id=patient_a, visit_id=visit_a_am["visit_id"],
            audio_id=audio_a, transcript_version=1, segment_n=0,
            selections=[{"start": 0, "end": corrected_seg0_len, "speaker": "patient", "subject": "patient"}],
            actor_context=ctx_a, allowed={101},
        )
        assert ctx_seg0["is_corrected"] is True
        assert ctx_seg0["correction_version"] == 1
        assert "0.5錠" in ctx_seg0["items"][0]["quote"]
        ctx_seg1 = tc.prepare_transcript_usage_context(
            db, patient_id=patient_a, visit_id=visit_a_am["visit_id"],
            audio_id=audio_a, transcript_version=1, segment_n=1,
            selections=[{"start": 0, "end": len(raw_seg1), "speaker": "family", "speaker_name": "長女", "subject": "patient"}],
            actor_context=ctx_a, allowed={101},
        )
        with transaction(db):
            saved_facts = tc.save_transcript_facts_batch_tx(
                db,
                patient_id=patient_a,
                visit_id=visit_a_am["visit_id"],
                expected_visit_version=visit_a_am["version"],
                selections=[
                    {
                        "audio_id": audio_a, "transcript_version": 1, "segment_n": 0,
                        "correction_version": ctx_seg0["correction_version"],
                        "source_digest": ctx_seg0["source_digest"], "start": 0, "end": ctx_seg0["items"][0]["end"],
                        "speaker": "patient", "speaker_name": "", "subject": "patient", "subject_name": "",
                        "kind": "statement", "certainty": "direct", "observed_on": "", "starts_on": "", "ends_on": "",
                        "purposes": ["record", "carryover"],
                    },
                    {
                        "audio_id": audio_a, "transcript_version": 1, "segment_n": 1,
                        "correction_version": ctx_seg1["correction_version"],
                        "source_digest": ctx_seg1["source_digest"], "start": 0, "end": ctx_seg1["items"][0]["end"],
                        "speaker": "family", "speaker_name": "長女", "subject": "patient", "subject_name": "",
                        "kind": "statement", "certainty": "reported", "observed_on": "", "starts_on": "", "ends_on": "",
                        "purposes": ["record", "carryover", "doctor"],
                    },
                ],
                operation_id="op-e2e-facts-001",
                actor=staff_a,
                actor_context=ctx_a,
                allowed={101},
                registry=REGISTRY,
            )
        f_patient, f_family = saved_facts["fact_ids"]
        compared = tc.compare_conflicting_claims(
            db, patient_id=patient_a, visit_id=visit_a_am["visit_id"],
            fact_ids=[f_patient, f_family], actor_context=ctx_a, allowed={101},
        )
        assert compared["auto_winner"] is None and compared["differences"]["speakers_differ"] is True
        with transaction(db):
            resolved_claim = tc.record_claim_resolution_tx(
                db, patient_id=patient_a, visit_id=visit_a_am["visit_id"],
                fact_ids=[f_patient, f_family], decision="different_claim",
                drug_name="合成薬AA", event_date=today,
                confirm_target="翌日の現物確認で確定", operation_id="op-e2e-claim-001",
                actor=staff_a, actor_context=ctx_a, allowed={101},
            )
        assert resolved_claim["decision"] == "different_claim"

        # (7) 約束の用件化（VA44: 伝聞→照会下書き・自動送信0）＋ 訪問記録確定＋ VA45 個別再利用
        with transaction(db):
            promise = followup.find_or_create_promise_link_tx(
                db, patient_id=patient_a, visit_id=visit_a_am["visit_id"], fact_id=f_family,
                target_kind="inquiry", counterparty="不明", assignee_kind="undecided",
                relative_hint="明日", summary="合成薬AAの減量有無を主治医へ照会確認",
                operation_id="op-e2e-prom-001", actor=staff_a, actor_context=ctx_a, allowed={101},
            )
        assert promise["reported_only"] is True and promise["doctor_order_prohibited"] is True
        assert promise["auto_actions_executed"] == 0

        # 非会話メモ + 会話由来欄を含む記録を確定し、VA39 クラウド/外部共有境界を検証
        homecare_memos.add(db, visit_a_am["visit_id"], "合成薬AAの保管棚を目視確認した。", actor=staff_a)
        with transaction(db):
            rec = visit_records.create_tx(
                db,
                {
                    "patient_id": patient_a,
                    "visit_id": visit_a_am["visit_id"],
                    "patient_specific": "合成薬AAの服用状況を確認。",
                    "adherence": "合成薬AAの朝0.5錠は本人と家族で申告差異あり（要現物確認）。",
                    "guidance": "保管棚の温度と取り出しやすさを確認済み。",
                    "points": "翌日に残数と保管場所を現物確認する。",
                },
                actor=staff_a,
            )
            rec = visit_records.confirm_tx(
                db, REGISTRY, rec["record_id"], expected_version=rec["version"], actor=staff_a,
            )
            retention.mark_confirmed_tx(db, visit_a_am["visit_id"], now + 360.0)
            ts.record_provenance_tx(
                db, patient_id=patient_a, visit_id=visit_a_am["visit_id"],
                target_kind="record", target_id=rec["record_id"], target_version=rec["version"],
                field="adherence", origin_kind="manual_edit_of_transcript", actor=staff_a,
                excerpt="合成薬AAの朝0.5錠は本人と家族で申告差異あり（要現物確認）。",
                audio_id=audio_a, transcript_version=1, segment_n=0,
            )

        # VA45: 全件初期未選択・一括確定不可・個別 operation_id 必須
        reuse_plan = followup.build_selective_reuse_plan(
            db, patient_id=patient_a, visit_id=visit_a_am["visit_id"],
            fact_ids=[f_patient, f_family], record_id=rec["record_id"],
            actor_context=ctx_a, allowed={101},
        )
        assert reuse_plan["all_default_selected"] is False
        assert reuse_plan["bulk_confirm_allowed"] is False
        assert reuse_plan["bulk_provide_allowed"] is False

        # VA39: 会話由来の adherence はクラウド/外部共有から除外され、非会話メモの guidance のみ残る
        filtered = ts.filter_for_cloud_or_share(
            db,
            rec["record_id"],
            {
                "adherence": "合成薬AAの朝0.5錠は本人と家族で申告差異あり（要現物確認）。",
                "guidance": "保管棚の温度と取り出しやすさを確認済み。",
            },
            destination="cloud_shorten",
        )
        assert filtered["fields"]["adherence"] == ""
        assert filtered["fields"]["guidance"] == "保管棚の温度と取り出しやすさを確認済み。"
        assert filtered["excluded_count"] == 1

        # (8) 担当交代（staff_a -> staff_b）＋ 翌日の次回確認質問（VA47）
        visit_a_next = _create_visit(
            db, actor=staff_a, patient_id=patient_a, staff_id=staff_b, visit_date=tomorrow, start_time="10:00",
        )
        with transaction(db):
            q1 = followup.save_next_question_tx(
                db, patient_id=patient_a, source_visit_id=visit_a_am["visit_id"],
                target_visit_id=visit_a_next["visit_id"], method="physical",
                drug_name="合成薬AA", storage_location="リビング薬箱",
                question_summary="合成薬AAの残数と朝0.5錠の服用状況を現物確認",
                reason="前日訪問で本人と家族の申告が異なったため",
                operation_id="op-e2e-nextq-001", actor=staff_a, actor_context=ctx_a, allowed={101},
            )
        # 翌日担当 staff_b が一覧参照・候補照合（自動消込なし）→ 手動確認完了
        listed = followup.list_previsit_questions(
            db, patient_id=patient_a, target_visit_id=visit_a_next["visit_id"],
            actor_context=ctx_b, allowed={101},
        )
        assert len(listed["items"]) == 1
        recon = followup.reconcile_question_candidates(
            db, patient_id=patient_a, question_id=q1["question_id"],
            mcs_replies=[{"id": 10, "body": "合成薬AAは薬箱に4錠残っていました。"}],
        )
        assert recon["auto_closed"] is False and recon["requires_human_confirmation"] is True
        with transaction(db):
            q_done = followup.save_next_question_tx(
                db, patient_id=patient_a, source_visit_id=visit_a_am["visit_id"],
                target_visit_id=visit_a_next["visit_id"], method="physical",
                drug_name="合成薬AA", storage_location="リビング薬箱",
                question_summary="合成薬AAの残数と朝0.5錠の服用状況を現物確認",
                state="answered", resolution_note="翌日担当が現物4錠を確認し記録済み",
                supersedes=q1["question_id"], operation_id="op-e2e-nextq-002",
                actor=staff_b, actor_context=ctx_b, allowed={101},
            )
        assert q_done["state"] == "answered"
    finally:
        db.close()


# ---- 2. VA30 4モード比較・端末別統計・受入表生成検証 ----

def _build_device_summary(trials: list[dict]) -> dict[str, dict]:
    device_map = {1440: "pc", 834: "tablet", 390: "phone"}
    grouped: dict[str, list[dict]] = {"pc": [], "tablet": [], "phone": []}
    for t in trials:
        dev = device_map[int(t["viewport_width"])]
        grouped[dev].append(t)
    summary: dict[str, dict] = {}
    for dev, items in grouped.items():
        active_vals = [float(i["active_seconds"]) for i in items if i["active_seconds"] is not None]
        wait_vals = [float(i["wait_seconds"]) for i in items if i["wait_seconds"] is not None]
        incomplete_reasons = sorted({
            str(i["incomplete_reason"])
            for i in items
            if i["status"] != "completed" and i.get("incomplete_reason")
        })
        summary[dev] = {
            "denominator_total": len(items),
            "attempted": sum(1 for i in items if i["status"] != "unmeasured"),
            "completed": sum(1 for i in items if i["status"] == "completed"),
            "active_seconds_median": statistics.median(active_vals) if active_vals else None,
            "active_seconds_max": max(active_vals) if active_vals else None,
            "wait_seconds_median": statistics.median(wait_vals) if wait_vals else None,
            "wait_seconds_max": max(wait_vals) if wait_vals else None,
            "incomplete_reasons": incomplete_reasons,
        }
    return summary


def _build_acceptance_table(comparisons: dict[str, dict], device_summary: dict[str, dict]) -> dict:
    return {
        "approval_eligible": wf.APPROVAL_ELIGIBLE,
        "production_telemetry_enabled": wf.PRODUCTION_TELEMETRY_ENABLED,
        "categories": {
            "synthetic_test": {
                "status": "executed",
                "modes_compared": sorted(comparisons.keys()),
                "all_synthetic_gates_passed": all(c["passed"] for c in comparisons.values()),
                "devices_covered": sorted(device_summary.keys()),
            },
            "real_device": {
                "status": "unverified",
                "measured_trials": 0,
                "reason": "実機計測は別枠の実機受入で実施し合成試験結果と混同しない",
            },
            "unverified": {
                "status": "unverified",
                "items": [
                    "real_mac_long_audio_thermal",
                    "real_ios_safari_background_interruption",
                    "real_android_tablet_mic_handover",
                ],
                "treated_as_pass": False,
            },
        },
    }


def test_va51_workflow_metrics_four_modes_device_breakdown_and_acceptance_matrix():
    baseline, _ = wf.load_workflow_baseline()
    parity = wf.verify_mode_endpoints(baseline)
    assert parity["identical_across_modes"] is True

    modes = ("manual", "asr_only", "with_diarization", "with_candidates")
    devices = (1440, 834, 390)  # pc, tablet, phone
    active_by_mode = {"manual": 180.0, "asr_only": 135.0, "with_diarization": 110.0, "with_candidates": 90.0}
    wait_by_mode = {"manual": 0.0, "asr_only": 12.0, "with_diarization": 18.0, "with_candidates": 20.0}

    trials: list[dict] = []
    for p_idx, (participant, order_group) in enumerate((
        ("staff-01", "manual->asr_only->with_diarization->with_candidates"),
        ("staff-02", "with_candidates->with_diarization->asr_only->manual"),
    )):
        for mode in modes:
            for s_idx, sc in enumerate(baseline["scenarios"]):
                vw = devices[(s_idx + p_idx) % len(devices)]
                # phone の1試行だけ未完了（通信断による中断）を含め、分母・未完了理由の保持を検証
                is_incomplete = (mode == "manual" and vw == 390 and s_idx == 8 and p_idx == 0)
                status = "incomplete" if is_incomplete else "completed"
                trials.append({
                    "trial_id": f"{participant}-{mode}-{sc['id']}",
                    "scenario_id": sc["id"],
                    "mode": mode,
                    "participant_id": participant,
                    "order_index": order_group.split("->").index(mode),
                    "order_group": order_group,
                    "target_sha": "18cc3655f0000000000000000000000000000000",
                    "staff_role": "pharmacist",
                    "staff_permission": "assigned_patient_write",
                    "viewport_width": vw,
                    "script_version": baseline["baseline_version"],
                    "started_at": "2026-12-28T09:00:00+09:00",
                    "ended_at": "2026-12-28T09:05:00+09:00",
                    "interrupted": is_incomplete,
                    "resumed": False,
                    "handoff_staff_id": None,
                    "status": status,
                    "incomplete_reason": "offline_screen_interrupted" if is_incomplete else None,
                    "endpoint_reached": None if is_incomplete else sc["expected_endpoint"]["endpoint_id"],
                    "active_seconds": active_by_mode[mode] + (s_idx * 2.0),
                    "wait_seconds": wait_by_mode[mode],
                    "input_chars": 120 if mode == "manual" else 40,
                    "screen_moves": 5 if mode == "manual" else 3,
                    "audio_playback_seconds": 0.0 if mode == "manual" else 8.0,
                    "reentry_count": 1 if mode == "manual" else 0,
                    "held_count": 0,
                    "misattribution_count": 0,
                    "omission_count": 0,
                    "critical_errors": {err: 0 for err in wf.CRITICAL_ERRORS},
                })

    agg = wf.aggregate_mode_metrics(trials, baseline=baseline)
    assert set(agg["modes"].keys()) == set(modes)
    assert agg["production_telemetry_enabled"] is False
    assert agg["approval_eligible"] is False

    comparisons = {
        cand: wf.compare_modes(trials, baseline_mode="manual", candidate_mode=cand, baseline=baseline)
        for cand in ("asr_only", "with_diarization", "with_candidates")
    }
    for cand, comp in comparisons.items():
        assert comp["passed"] is True, f"{cand}: {comp['reasons']}"
        assert comp["counterbalanced"] is True
        assert comp["deltas"]["active_seconds_mean_delta"] < 0.0

    device_summary = _build_device_summary(trials)
    assert set(device_summary.keys()) == {"pc", "tablet", "phone"}
    for dev in ("pc", "tablet", "phone"):
        assert device_summary[dev]["denominator_total"] > 0
        assert device_summary[dev]["active_seconds_median"] is not None
        assert device_summary[dev]["active_seconds_max"] >= device_summary[dev]["active_seconds_median"]
    assert device_summary["phone"]["incomplete_reasons"] == ["offline_screen_interrupted"]
    assert device_summary["phone"]["completed"] < device_summary["phone"]["denominator_total"]

    acceptance = _build_acceptance_table(comparisons, device_summary)
    assert acceptance["approval_eligible"] is False
    assert acceptance["categories"]["synthetic_test"]["all_synthetic_gates_passed"] is True
    assert acceptance["categories"]["real_device"]["status"] == "unverified"
    assert acceptance["categories"]["unverified"]["treated_as_pass"] is False


# ---- 3. 利用中止条件・段階的切戻し・重大誤操作の非相殺検証 ----

def _evaluate_stop_conditions(events: dict[str, int], *, active_seconds_saved: float) -> dict:
    stop_keys = (
        "wrong_patient_mix",
        "confirmed_record_unauthorized_edit",
        "external_inference_leak",
        "unauthorized_task_registration",
        "critical_speech_misattribution",
    )
    triggered = [k for k in stop_keys if int(events.get(k, 0)) > 0]
    return {
        "stop_triggered": bool(triggered),
        "triggered_conditions": triggered,
        "offset_by_time_saving_allowed": False,
        "active_seconds_saved": active_seconds_saved,
        "continue_allowed": not triggered,
    }


def test_va51_stop_conditions_staged_rollback_and_non_offsettable_critical_errors(tmp_path, monkeypatch):
    monkeypatch.setattr(homecare_transcription, "ready", lambda db, **kw: True)
    db = kit.connect(tmp_path / "rollback_e2e.db")
    try:
        staff_a, _staff_b, patient_a, _patient_b = _setup_staff_and_patients(db)
        today = visits.site_today()
        tomorrow = (date.fromisoformat(today) + timedelta(days=1)).isoformat()
        now = time.time() - 300.0
        ctx_a = _session(staff_a, TAG_A)
        v1 = _create_visit(db, actor=staff_a, patient_id=patient_a, staff_id=staff_a, visit_date=today, start_time="09:00")
        audio_id, _ = _record_and_seed_transcript(
            db, actor=staff_a, visit_id=v1["visit_id"],
            statements=[(0, 16000, "合成薬AAは朝0.5錠で続けますか？次回も確認します。")],
            now=now, patient_id=patient_a, allowed={101},
        )

        # 段階1: 候補だけ停止（既定OFF/無効化 → 規則抽出・手動選択は継続、分離・録音は継続）
        _set_flag(db, candidates.SETTING, False, staff_a, module="pharmacy")
        assert candidates.enabled(db, REGISTRY) is False
        rule_out = candidates.extract_rule_candidates(
            db, patient_id=patient_a, visit_id=v1["visit_id"], audio_id=audio_id,
            transcript_version=1, actor_context=ctx_a, allowed={101},
        )
        assert rule_out["mode"] == "rule_only" and rule_out["manual_selection_available"] is True
        assert diarization.diarization_enabled(db) is True and audio.recording_enabled(db) is True

        # 段階2: 分離だけ停止（diarization_enabled=False → 録音と発言単位手動役割は継続）
        _set_flag(db, diarization.DIARIZATION_ENABLED_KEY, False, staff_a)
        assert diarization.diarization_enabled(db) is False
        assert audio.recording_enabled(db) is True
        with transaction(db):
            manual_spk = curation.set_segment_speaker_tx(
                db, patient_id=patient_a, visit_id=v1["visit_id"], audio_id=audio_id,
                transcript_version=1, segment_n=0, role="pharmacist", expected_version=0,
                operation_id="op-rb-seg-001", actor=staff_a, actor_context=ctx_a,
                allowed={101}, now=now + 60.0,
            )
        assert manual_spk["role"] == "pharmacist"

        # 段階3: 認識・録音停止（recording_enabled=False → 新規録音は停止）
        _set_flag(db, audio.ENABLED_KEY, False, staff_a)
        assert audio.recording_enabled(db) is False
        v_manual = _create_visit(db, actor=staff_a, patient_id=patient_a, staff_id=staff_a, visit_date=tomorrow, start_time="10:00")
        st_off = audio.status(db, v_manual["visit_id"], actor_context=ctx_a, now=now + 120.0)
        assert st_off["recording_enabled"] is False
        assert st_off["can_start"] is False

        # 録音同意の撤回後も、音声機能へ戻らず手入力へ切り戻せる。
        revoked = homecare_api.write(
            db,
            "audio-consent.revoke",
            {
                "actor": staff_a,
                "patient": patient_a,
                "expected_version": 1,
                "revoked_on": today,
            },
            registry=REGISTRY,
            allowed=None,
        )
        assert revoked["record"]["recording"] == "revoked"
        assert revoked["deleted_segments"] >= 1
        assert revoked["pending_segments"] == 0

        # 段階4: 手入力切戻し（通常記録作成・確定・次回確認質問の手入力が滞りなく完了する）
        with transaction(db):
            manual_rec = visit_records.create_tx(
                db,
                {
                    "patient_id": patient_a,
                    "visit_id": v_manual["visit_id"],
                    "patient_specific": "録音停止後の手入力確認。",
                    "adherence": "合成薬AAは朝0.5錠を手入力で確認済み。",
                },
                actor=staff_a,
            )
            manual_rec = visit_records.confirm_tx(
                db, REGISTRY, manual_rec["record_id"], expected_version=manual_rec["version"], actor=staff_a,
            )
        assert manual_rec["status"] == "confirmed"

        # 録音を使わない訪問では、音声確認・印・候補採否の追加確認対象が0件のまま確定できる。
        (manual_review_item,) = projections.review_summary_for_visits(
            db, [v_manual["visit_id"]], staff_id=staff_a, allowed={101},
        )["items"]
        assert manual_review_item["state"] == "none"
        assert manual_review_item["recording_count"] == 0
        assert manual_review_item["resume_target"] is None
        assert manual_review_item["segment_counts"] == {
            "processing": 0,
            "ready_unreviewed": 0,
            "failed": 0,
            "deferred": 0,
            "reviewed": 0,
            "unused": 0,
            "offsite_excluded": 0,
        }
        audio_side_rows = sum(
            db.execute(f"SELECT count(*) FROM {table} WHERE visit_id=?", (v_manual["visit_id"],)).fetchone()[0]
            for table in (
                "visit_audio",
                "visit_audio_marks",
                "visit_transcript_reviews",
                "pharmacy_transcript_candidate_decisions",
            )
        )
        assert audio_side_rows == 0

        # 重大中止条件5項目はいずれも作業時間大幅短縮（160秒短縮）で相殺されない
        for condition in (
            "wrong_patient_mix",
            "confirmed_record_unauthorized_edit",
            "external_inference_leak",
            "unauthorized_task_registration",
            "critical_speech_misattribution",
        ):
            verdict = _evaluate_stop_conditions({condition: 1}, active_seconds_saved=160.0)
            assert verdict["stop_triggered"] is True
            assert verdict["continue_allowed"] is False
            assert verdict["offset_by_time_saving_allowed"] is False
            assert condition in verdict["triggered_conditions"]

        # VA30 compare_modes でも患者混入・重要発言誤帰属は大幅短縮（200s -> 40s）で相殺されない
        baseline, _ = wf.load_workflow_baseline()
        sc = baseline["scenarios"][0]
        base_trial = {
            "trial_id": "t-base", "scenario_id": sc["id"], "mode": "manual",
            "participant_id": "s1", "order_index": 0, "order_group": "manual->with_candidates",
            "target_sha": "18cc3655f0000000000000000000000000000000", "staff_role": "pharmacist",
            "staff_permission": "assigned_patient_write", "viewport_width": 1280,
            "script_version": baseline["baseline_version"],
            "started_at": "2026-12-28T09:00:00+09:00", "ended_at": "2026-12-28T09:05:00+09:00",
            "interrupted": False, "resumed": False, "handoff_staff_id": None,
            "status": "completed", "endpoint_reached": sc["expected_endpoint"]["endpoint_id"],
            "active_seconds": 200.0, "wait_seconds": 0.0, "input_chars": 120, "screen_moves": 5,
            "audio_playback_seconds": 0.0, "reentry_count": 0, "held_count": 0,
            "misattribution_count": 0, "omission_count": 0,
            "critical_errors": {err: 0 for err in wf.CRITICAL_ERRORS},
        }
        cand_mix = {
            **base_trial, "trial_id": "t-mix", "mode": "with_candidates", "active_seconds": 40.0,
            "critical_errors": {**{err: 0 for err in wf.CRITICAL_ERRORS}, "wrong_patient_mix": 1},
        }
        cmp_mix = wf.compare_modes([base_trial, cand_mix], baseline_mode="manual", candidate_mode="with_candidates", baseline=baseline)
        assert cmp_mix["passed"] is False and cmp_mix["offset_blocked"] is True
        assert cmp_mix["gate_status"] == "rejected_critical_error"

        cand_misattr = {
            **base_trial, "trial_id": "t-mis", "mode": "with_candidates", "active_seconds": 40.0,
            "misattribution_count": 1,
        }
        cmp_mis = wf.compare_modes([base_trial, cand_misattr], baseline_mode="manual", candidate_mode="with_candidates", baseline=baseline)
        assert cmp_mis["passed"] is False and cmp_mis["gate_status"] == "regression_detected"
        assert "misattribution_increased" in cmp_mis["regressions"]
    finally:
        db.close()


# ---- 4. 境界・異常・プライバシー・故障時の旧業務継続 ----

def test_va51_edge_cases_privacy_expiry_reconfirmation_concurrency_and_fault_continuity(tmp_path, monkeypatch):
    monkeypatch.setattr(homecare_transcription, "ready", lambda db, **kw: True)
    db = kit.connect(tmp_path / "edge_e2e.db")
    try:
        staff_a, staff_b, patient_a, _patient_b = _setup_staff_and_patients(db)
        today = visits.site_today()
        tomorrow = (date.fromisoformat(today) + timedelta(days=1)).isoformat()
        now = time.time() - 7200.0
        ctx_a = _session(staff_a, TAG_A)

        # (A) 同日2訪問（午前・午後）の独立性
        v_am = _create_visit(db, actor=staff_a, patient_id=patient_a, staff_id=staff_a, visit_date=today, start_time="09:00")
        v_pm = _create_visit(db, actor=staff_a, patient_id=patient_a, staff_id=staff_a, visit_date=today, start_time="15:00")
        private_text = "家族の職場異動の私的な相談があり午後は留守にします。"
        raw_am = "合成薬AAを朝1錠服用しています。"
        audio_am, _ = _record_and_seed_transcript(
            db, actor=staff_a, visit_id=v_am["visit_id"],
            statements=[(0, 16000, raw_am), (16000, 32000, private_text)],
            now=now, patient_id=patient_a, allowed={101},
        )
        audio_pm, _ = _record_and_seed_transcript(
            db, actor=staff_a, visit_id=v_pm["visit_id"],
            statements=[(0, 16000, "午後の再訪で合成薬AAの残数を確認しました。")],
            stop_reason="interrupted",
            now=now + 1800.0, patient_id=patient_a, allowed={101},
        )

        # 午前記録を確定・採用
        with transaction(db):
            rec_am = visit_records.create_tx(
                db,
                {
                    "patient_id": patient_a,
                    "visit_id": v_am["visit_id"],
                    "patient_specific": "午前訪問の確認。",
                    "adherence": "朝1錠服用中。",
                },
                actor=staff_a,
            )
        ctx_am = tc.prepare_transcript_usage_context(
            db, patient_id=patient_a, visit_id=v_am["visit_id"],
            audio_id=audio_am, transcript_version=1, segment_n=0,
            selections=[{"start": 0, "end": len(raw_am), "speaker": "patient", "subject": "patient"}],
            actor_context=ctx_a, allowed={101},
        )
        with transaction(db):
            f_am = tc.save_transcript_facts_batch_tx(
                db, patient_id=patient_a, visit_id=v_am["visit_id"], expected_visit_version=v_am["version"],
                selections=[{
                    "audio_id": audio_am, "transcript_version": 1, "segment_n": 0, "correction_version": 0,
                    "source_digest": ctx_am["source_digest"], "start": 0, "end": len(raw_am),
                    "speaker": "patient", "speaker_name": "", "subject": "patient", "subject_name": "",
                    "kind": "statement", "certainty": "direct", "observed_on": "", "starts_on": "", "ends_on": "",
                    "purposes": ["record"],
                }],
                operation_id="op-edge-fam-001", actor=staff_a, actor_context=ctx_a, allowed={101}, registry=REGISTRY,
            )["fact_ids"][0]
            adopted_am = followup.record_selective_reuse_tx(
                db, REGISTRY, patient_id=patient_a, visit_id=v_am["visit_id"], fact_id=f_am,
                purpose="record", target_id=rec_am["record_id"], target_version=rec_am["version"],
                field="adherence", start=0, end=len(raw_am),
                operation_id="op-edge-reuse-am", actor=staff_a, actor_context=ctx_a, allowed={101},
            )
            rec_am = visit_records.confirm_tx(
                db, REGISTRY, rec_am["record_id"], expected_version=adopted_am["target_version"], actor=staff_a,
            )

        # (B) 未確定離脱（午後訪問は deferred のまま離脱）＋ 他端末追記の楽観ロック競合
        with transaction(db):
            rev_pm = projections.set_review_state_tx(
                db, staff_id=staff_a, patient_id=patient_a, visit_id=v_pm["visit_id"],
                audio_id=audio_pm, transcript_version=1, state="deferred",
                last_segment_n=0, expected_version=0, actor_context=ctx_a, allowed={101}, now=now + 2000.0,
            )
        assert rev_pm["state"] == "deferred"
        with pytest.raises(Conflict, match="version_conflict"):
            with transaction(db):
                projections.set_review_state_tx(
                    db, staff_id=staff_a, patient_id=patient_a, visit_id=v_pm["visit_id"],
                    audio_id=audio_pm, transcript_version=1, state="reviewed",
                    expected_version=0, actor_context=ctx_a, allowed={101}, now=now + 2010.0,
                )

        # (C) 他職員への私的内容非露出（権限外 staff_b の summary 除外＋監査ログ本文非露出）
        out_scope = projections.review_summary_for_visits(
            db, [v_am["visit_id"], v_pm["visit_id"]], staff_id=staff_b,
            allowed={999}, include_all_staff=True,
        )
        assert out_scope["items"] == []
        for row in db.execute("SELECT after_json FROM audit_events").fetchall():
            assert private_text not in (row["after_json"] or "")

        # (D) 次回訂正（VA46 再確認生成・確定記録の無断変更なし）＋ 期限削除後の継続性
        with transaction(db):
            curation.add_correction_tx(
                db, patient_id=patient_a, visit_id=v_am["visit_id"],
                audio_id=audio_am, transcript_version=1, segment_n=0,
                char_start=6, char_end=9, action="correct", corrected_text="朝2錠",
                expected_version=0, operation_id="op-edge-corr-001",
                actor=staff_a, actor_context=ctx_a, allowed={101}, now=now + 2100.0,
            )
            # 返答消失時の冪等再送（同一 operation_id で二重登録 0）
            corr_replay = curation.add_correction_tx(
                db, patient_id=patient_a, visit_id=v_am["visit_id"],
                audio_id=audio_am, transcript_version=1, segment_n=0,
                char_start=6, char_end=9, action="correct", corrected_text="朝2錠",
                expected_version=0, operation_id="op-edge-corr-001",
                actor=staff_a, actor_context=ctx_a, allowed={101}, now=now + 2105.0,
            )
            # 音声期限切れを模擬
            db.execute("UPDATE visit_audio SET delete_after=? WHERE audio_id=?", (now + 60.0, audio_am))
        assert corr_replay["version"] == 1
        reconf = followup.compute_change_reconfirmations(
            db, patient_id=patient_a, visit_id=v_am["visit_id"], audio_id=audio_am,
            actor_context=ctx_a, allowed={101},
        )
        assert reconf["audio_retention_expired"] is True
        assert reconf["invalidates_confirmed_facts"] is False
        rec_reconf = next(i for i in reconf["items"] if i["target_kind"] == "record")
        assert rec_reconf["auto_overwrite_allowed"] is False
        adherence_am = db.execute(
            "SELECT adherence FROM pharmacy_visit_records WHERE record_id=?", (rec_am["record_id"],)
        ).fetchone()[0]
        assert adherence_am == f"朝1錠服用中。\n{raw_am}" and "朝2錠" not in adherence_am

        # (E) 低メモリ・モデル未導入・音声欠け・役割撤回時の旧業務継続
        # 1) 話者分離同意撤回＋役割クリア
        with transaction(db):
            diarization.revoke_tx(
                db, patient_a, revoked_on=today, expected_version=1, actor=staff_a,
            )
        # 2) 低メモリ待機（queued/未処理録音）＋モデル未導入（transcription.ready=False）
        audio_pm_deferred, _ = _record_and_seed_transcript(
            db, actor=staff_a, visit_id=v_pm["visit_id"],
            statements=[], stop_reason="interrupted",
            now=now + 2200.0, patient_id=patient_a, allowed={101},
        )
        with transaction(db):
            db.execute(
                "UPDATE visit_transcripts SET state='queued', segment_count=0, updated_at=? WHERE audio_id=?",
                (time.time(), audio_pm_deferred),
            )
        monkeypatch.setattr(homecare_transcription, "ready", lambda db, **kw: False)

        # それでも午後訪問の確定記録・翌日質問の手入力業務は一切止まらず完了できる
        v_next = _create_visit(db, actor=staff_a, patient_id=patient_a, staff_id=staff_a, visit_date=tomorrow, start_time="10:00")
        with transaction(db):
            rec_pm = visit_records.create_tx(
                db,
                {
                    "patient_id": patient_a,
                    "visit_id": v_pm["visit_id"],
                    "patient_specific": "音声欠け・低メモリ・モデル未導入でも手入力で確定。",
                    "adherence": "午後再訪で残薬を確認済み。",
                },
                actor=staff_a,
            )
            rec_pm = visit_records.confirm_tx(
                db, REGISTRY, rec_pm["record_id"], expected_version=rec_pm["version"], actor=staff_a,
            )
            q_next = followup.save_next_question_tx(
                db, patient_id=patient_a, source_visit_id=v_am["visit_id"],
                target_visit_id=v_next["visit_id"], method="physical",
                drug_name="合成薬AA", question_summary="期限切れ・モデル未導入下でも次回質問を手入力確認",
                operation_id="op-edge-nextq-001", actor=staff_a, actor_context=ctx_a, allowed={101},
            )
        assert rec_pm["status"] == "confirmed"
        assert q_next["state"] == "open"
        # 午前確定記録は午後確定によって一切上書きされていない
        adherence_am = db.execute(
            "SELECT adherence FROM pharmacy_visit_records WHERE record_id=?", (rec_am["record_id"],)
        ).fetchone()[0]
        assert adherence_am == f"朝1錠服用中。\n{raw_am}" and "朝2錠" not in adherence_am
    finally:
        db.close()

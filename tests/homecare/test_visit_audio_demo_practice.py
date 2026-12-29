"""VA50 (#1709): 体験版デモの匿名会話練習（話者訂正・否定/数値確認・1箇所採用・用件保留）の検証。

初回・オフライン・再読込・やり直し・別患者・音声未導入の表示と練習結果を検証し、
本物の API 書込 0 件・マイク権限要求 0 件・ダウンロード 0 件・外部 AI/管理設定 0 件・
承認報告非混入・本番環境隔離・既存 Review 後方互換を検証する。
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

import homecare_audio_approval as audio_approval
import homecare_testkit as kit

_SCRIPT_PATH = (
    Path(__file__).resolve().parents[2]
    / "scripts/development/careboard_demo/conversation_practice.py"
)


def _load_module():
    spec = importlib.util.spec_from_file_location("careboard_demo_conversation_practice", _SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _call(practice, action: str, *, db=None, overrides: dict | None = None, **extra):
    payload = {
        **practice.key,
        "action": action,
        **extra,
    }
    if overrides:
        payload.update(overrides)
    return practice.respond(json.dumps(payload), db=db)


def test_va50_first_launch_offline_audio_uninstalled_and_full_four_step_flow(tmp_path):
    cp = _load_module()
    db = kit.connect(tmp_path / "homecare.db")
    try:
        db.execute("PRAGMA query_only=ON")
        practice, reason = cp.prepare_guided_practice(
            actor=1, patient=1, visit=1, runtime_mode="demo", offline=True, audio_installed=False,
        )
        assert reason is None
        assert practice is not None

        # 初回オープン（オフラインかつ音声未導入でも事前生成結果で練習開始できる）
        status, view = _call(practice, "open", db=db)
        assert status == 200
        assert view["offline"] is True
        assert view["audio_installed"] is False
        assert view["recording"]["playable"] is False
        assert view["recording"]["audio_stored"] is False
        assert view["steps"] == [
            "speaker_role_correction",
            "negation_number_check",
            "single_field_adoption",
            "task_hold",
        ]
        assert view["current_step"] == "speaker_role_correction"
        assert view["completed"] is False
        req = view["request"]
        raw_turn1_text = view["turns"][1]["text"]

        # 順序飛ばし（step 1 未完了で step 2 実行）は 409 stale
        st_skip, err_skip = _call(
            practice, "complete_step", db=db, request=req,
            step="negation_number_check",
            payload={"turn": 1, "polarity": "negated", "confirmed_number": "0.5錠"},
        )
        assert st_skip == 409 and err_skip == {"error": "stale"}

        # ① 話者役割訂正: 誤った役割は拒否され、正しい「family」で次ステップへ進む（原文は不変）
        with pytest.raises(ValueError, match="bad_request"):
            _call(
                practice, "complete_step", db=db, request=req,
                step="speaker_role_correction", payload={"turn": 1, "role": "patient"},
            )
        st1, v1 = _call(
            practice, "complete_step", db=db, request=req,
            step="speaker_role_correction", payload={"turn": 1, "role": "family"},
        )
        assert st1 == 200
        assert v1["speaker_roles"][1] == "family"
        assert v1["turns"][1]["text"] == raw_turn1_text
        assert v1["current_step"] == "negation_number_check"
        req = v1["request"]

        # ② 否定と数値確認: 誤読数値（5錠）や肯定反転は拒否し、0.5錠＋negated で通過
        for bad_payload in (
            {"turn": 1, "polarity": "affirmed", "confirmed_number": "0.5錠"},
            {"turn": 1, "polarity": "negated", "confirmed_number": "5錠"},
        ):
            with pytest.raises(ValueError, match="bad_request"):
                _call(
                    practice, "complete_step", db=db, request=req,
                    step="negation_number_check", payload=bad_payload,
                )
        st2, v2 = _call(
            practice, "complete_step", db=db, request=req,
            step="negation_number_check",
            payload={"turn": 1, "polarity": "negated", "confirmed_number": "0.5錠"},
        )
        assert st2 == 200
        assert v2["negation_number_verified"]["confirmed_number"] == "0.5錠"
        assert v2["negation_number_verified"]["raw_text_unchanged"] is True
        assert v2["current_step"] == "single_field_adoption"
        req = v2["request"]

        # ③ 1箇所だけの採用: 複数一括採用は拒否し、1欄採用＋他見送りのみ通す
        with pytest.raises(ValueError, match="bad_request"):
            _call(
                practice, "complete_step", db=db, request=req,
                step="single_field_adoption",
                payload={
                    "fields": {"adherence": "accepted", "leftover": "accepted"},
                    "values": {
                        "adherence": v2["candidates"]["adherence"],
                        "leftover": v2["candidates"]["leftover"],
                    },
                },
            )
        st3, v3 = _call(
            practice, "complete_step", db=db, request=req,
            step="single_field_adoption",
            payload={
                "fields": {
                    "adherence": "accepted",
                    "leftover": "rejected",
                    "condition_change": "rejected",
                    "points": "rejected",
                },
                "values": {"adherence": v2["candidates"]["adherence"]},
            },
        )
        assert st3 == 200
        assert v3["adopted_field"]["field"] == "adherence"
        assert v3["adopted_field"]["real_write_performed"] is False
        assert v3["current_step"] == "task_hold"
        req = v3["request"]

        # ④ 用件保留: 実タスク作成や文書提供フラグは拒否し、保留理由付きで完了
        for bad_hold in (
            {"candidate_id": "demo-hold-01", "decision": "hold", "reason": "確認待ち", "create_real_task": True},
            {"candidate_id": "demo-hold-01", "decision": "hold", "reason": "確認待ち", "deliver_document": True},
            {"candidate_id": "demo-hold-01", "decision": "create", "reason": "確認待ち"},
        ):
            with pytest.raises(ValueError, match="bad_request"):
                _call(
                    practice, "complete_step", db=db, request=req,
                    step="task_hold", payload=bad_hold,
                )
        st4, v4 = _call(
            practice, "complete_step", db=db, request=req,
            step="task_hold",
            payload={
                "candidate_id": "demo-hold-01",
                "decision": "hold",
                "reason": "担当と期限が未確認のため保留",
            },
        )
        assert st4 == 200
        assert v4["completed"] is True
        assert v4["current_step"] is None
        assert v4["completed_steps"] == list(cp.VA50_STEPS)
        assert v4["held_followup"]["real_task_created"] is False
        assert v4["held_followup"]["document_delivered"] is False

        # 本物の DB 書込・マイク・ダウンロード・外部AI・承認報告混入はすべて 0 / False
        guards = v4["guards"]
        assert guards["writes"] == 0
        assert guards["mic_requests"] == 0
        assert guards["audio_fetches"] == 0
        assert guards["downloads"] == 0
        assert guards["external_ai_calls"] == 0
        assert guards["admin_setting_changes"] == 0
        assert guards["real_task_or_document_deliveries"] == 0
        assert guards["approval_report_contaminated"] is False
        assert guards["anonymous_fixture_only"] is True
        assert db.total_changes == 0
        for table in (
            "visit_audio",
            "visit_transcripts",
            "visit_transcript_segments",
            "audio_consents",
            "pharmacy_visit_records",
            "pharmacy_inquiries",
        ):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
    finally:
        db.close()


def test_va50_reload_reset_and_other_patient_isolation(tmp_path):
    cp = _load_module()
    practice, _ = cp.prepare_guided_practice(
        actor=1, patient=1, visit=1, runtime_mode="demo", offline=True, audio_installed=False,
    )
    _, opened = _call(practice, "open")
    st1, v1 = _call(
        practice, "complete_step", request=opened["request"],
        step="speaker_role_correction", payload={"turn": 1, "role": "family"},
    )
    assert st1 == 200 and v1["current_step"] == "negation_number_check"

    # 別患者・別訪問へのリクエストは 409 stale を返し、旧トークンを無効化する
    st_other, err_other = _call(practice, "open", overrides={"patient": 2})
    assert st_other == 409 and err_other == {"error": "stale"}
    st_stale, err_stale = _call(
        practice, "complete_step", request=v1["request"],
        step="negation_number_check",
        payload={"turn": 1, "polarity": "negated", "confirmed_number": "0.5錠"},
    )
    assert st_stale == 409 and err_stale == {"error": "stale"}

    # 別職員は 403 demo_unavailable
    st_actor, err_actor = _call(practice, "open", overrides={"actor": 99})
    assert st_actor == 403 and err_actor == {"error": "demo_unavailable"}

    # 同一タブ内の再オープン（ステップ進捗保持）→ やり直し（reset）で初期ステップへ戻る
    st_reopen, reopened = _call(practice, "open")
    assert st_reopen == 200 and reopened["completed_steps"] == ["speaker_role_correction"]
    old_req = reopened["request"]
    st_reset, reset_view = _call(practice, "reset", request=old_req)
    assert st_reset == 200
    assert reset_view["current_step"] == "speaker_role_correction"
    assert reset_view["completed_steps"] == []
    assert reset_view["speaker_roles"][1] == "patient"
    assert reset_view["request"] != old_req
    assert reset_view["guards"]["writes"] == 0

    # ページ再読込相当（新規インスタンス生成）では初期状態から安全に開始し、承認報告領域を汚さない
    reloaded, err = cp.prepare_guided_practice(
        actor=1, patient=1, visit=1, runtime_mode="demo", offline=True, audio_installed=False,
    )
    assert err is None
    st_new, new_view = _call(reloaded, "open")
    assert st_new == 200
    assert new_view["current_step"] == "speaker_role_correction"
    assert new_view["completed_steps"] == []
    assert not (tmp_path / audio_approval.REPORTS_DIR_REL).exists()


def test_va50_capability_guards_production_isolation_and_legacy_review_compat():
    cp = _load_module()

    # 本番モードではデモ練習セッションと権限参照を一切許可しない
    prod_session, reason = cp.prepare_guided_practice(runtime_mode="production")
    assert prod_session is None
    assert reason == "production_isolated"
    with pytest.raises(PermissionError, match="demo_forbidden_in_production"):
        cp.assert_demo_isolation(runtime_mode="production")
    cp.assert_demo_isolation(runtime_mode="demo")

    # 禁止機能はすべて 403 で遮断され、実副作用カウンタは 0 のまま
    practice, _ = cp.prepare_guided_practice(runtime_mode="demo")
    _, opened = _call(practice, "open")
    req = opened["request"]
    for forbidden in sorted(cp.FORBIDDEN_CAPABILITIES):
        st, body = _call(practice, "check_capability", request=req, capability=forbidden)
        assert st == 403
        assert body["error"] == "demo_capability_forbidden"
        assert body["capability"] == forbidden
        assert body["guards"]["writes"] == 0
        assert body["guards"]["mic_requests"] == 0
        assert body["guards"]["downloads"] == 0
        assert body["guards"]["approval_report_contaminated"] is False

    for allowed in sorted(cp.ALLOWED_CAPABILITIES):
        st, body = _call(practice, "check_capability", request=req, capability=allowed)
        assert st == 200
        assert body["allowed"] is True

    # 既存の SAMPLE / Review 後方互換シンボルが維持されていること
    assert cp.SAMPLE == {"sample": "visit-conversation", "version": 1}
    assert callable(cp.prepare)
    review = cp.Review(
        dict(cp.SAMPLE, actor=1, patient=1, visit=1),
        scope=(),
        source={"transcript": {}, "segments": {"items": []}, "marks": {}},
        value={"fields": []},
        limits={},
    )
    assert review.guard_snapshot()["writes"] == 0
    assert review.guard_snapshot()["approval_report_contaminated"] is False

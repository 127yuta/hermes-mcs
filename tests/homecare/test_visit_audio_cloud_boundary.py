"""完全合成データで会話由来の外部推論・共有・診断除外境界と条件付き再選択を検証する（#1698）。"""
from __future__ import annotations

import secrets
import time

import pytest

import homecare_audio as audio
import homecare_audio_consent as consent
import homecare_links as links
import homecare_memos
import homecare_store
import homecare_testkit as kit
import homecare_visits
import pharmacy_hearing_spans as spans
import pharmacy_memo_draft as memo_draft
import pharmacy_records_reports as records
import pharmacy_transcript_sources as ts

DAY = "2026-12-10"
DENY_DESTINATIONS = (
    "cloud_shorten",
    "cloud_organize",
    "external_ai",
    "auto_notify",
    "share_raw",
    "demo",
    "offsite_backup",
    "diagnostic_log",
)


def _setup_visit(db):
    actor, patient = kit.staff_and_patient(db)
    with homecare_store.transaction(db):
        c_row, _ = consent.record_tx(
            db, patient, {"explained_on": DAY, "recipient": "self", "recording": "agreed"},
            expected_version=0, actor=actor,
        )
    visit = homecare_visits.create(
        db, kit.REGISTRY,
        {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": DAY, "status": "done"},
        actor=actor,
    )["visit_id"]
    audio.open_root(db, create=True)
    audio._write_mark(audio.open_root(db), str(audio.ledger_mark(db)))
    return actor, patient, visit, c_row["consent_id"]


def _seed_audio_segment(db, actor, patient, visit, consent_id, body):
    now = time.time()
    with homecare_store.transaction(db):
        aid = db.execute(
            "INSERT INTO visit_audio(visit_id,patient_id,consent_id,actor,visit_date,session_tag,state,"
            "storage_key,samples,has_gap,created_at,updated_at,delete_after) "
            "VALUES(?,?,?,?,?,?,'sealed',?,16000,0,?,?,?)",
            (visit, patient, consent_id, actor, DAY, "a" * 32, secrets.token_hex(16), now, now, now + 86400),
        ).lastrowid
        db.execute(
            "INSERT INTO visit_transcripts(audio_id,audio_version,model_digest,state,version,segment_count,created_at,updated_at) "
            "VALUES(?,1,?,'ready',1,1,?,?)",
            (aid, "c" * 64, now, now),
        )
        db.execute(
            "INSERT INTO visit_transcript_segments(audio_id,n,start_sample,end_sample,text) VALUES(?,0,0,16000,?)",
            (aid, body),
        )
    return aid


def _confirm_record(db, actor, patient, visit, values, *, inference_request=None):
    with homecare_store.transaction(db):
        rec = records.create_tx(
            db, {**values, "visit_id": visit, "patient_id": patient, "patient_specific": "合成の個別確認"},
            actor=actor, inference_request=inference_request,
        )["record_id"]
        records.confirm_tx(db, kit.REGISTRY, rec, expected_version=1, actor=actor)
    return rec


def test_a_record_names_only_recordings_of_its_own_visit(tmp_path):
    db = kit.connect(tmp_path / "homecare.db")
    try:
        actor, patient, visit, consent_id = _setup_visit(db)
        own = _seed_audio_segment(db, actor, patient, visit, consent_id, "合成の発言です。")

        def recorded_elsewhere(owner):
            place = homecare_visits.create(
                db, kit.REGISTRY,
                {"patient_id": owner, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": DAY, "status": "done"},
                actor=actor,
            )["visit_id"]
            return _seed_audio_segment(db, actor, owner, place, consent_id, "別の訪問の発言です。")

        other_visit = recorded_elsewhere(patient)
        other_patient = recorded_elsewhere(kit.patient(db, actor)["patient_id"])

        def refs(audio_id):
            return [{"field": "guidance", "origin_kind": "transcript_direct", "audio_id": audio_id,
                     "transcript_version": 1, "segment_n": 0, "span_start": 0, "span_end": 4, "excerpt": "合成の発"}]

        def create(audio_id):
            with homecare_store.transaction(db):
                return records.create_tx(
                    db, {"visit_id": visit, "patient_id": patient, "guidance": "合成の発"},
                    actor=actor, transcript_refs=refs(audio_id))

        for audio_id in (other_visit, other_patient, 9999):
            with pytest.raises(ValueError, match="not_found"):
                create(audio_id)
        assert db.execute("SELECT count(*) FROM pharmacy_visit_records").fetchone()[0] == 0
        saved = create(own)
        with pytest.raises(ValueError, match="not_found"):
            with homecare_store.transaction(db):
                records.update_tx(db, saved["record_id"], {"guidance": "別の内容"}, expected_version=1,
                                  actor=actor, transcript_refs=refs(other_patient))
        assert [row[0] for row in db.execute("SELECT audio_id FROM pharmacy_transcript_provenance")] == [own]
        assert db.execute("SELECT version FROM pharmacy_visit_records").fetchone()[0] == 1
    finally:
        db.close()


def test_a_quote_added_to_a_field_is_removed_without_the_staff_words_around_it(tmp_path):
    db = kit.connect(tmp_path / "homecare.db")
    try:
        actor, patient, visit, consent_id = _setup_visit(db)
        quote = "合成の約束です。"
        audio_id = _seed_audio_segment(db, actor, patient, visit, consent_id, "前置き。" + quote)
        before = "𠮷の職員メモ\n"  # 基本面の外の文字も1文字と数える。
        text = before + quote
        # 範囲は、発言の中の位置（4から）ではなく、貼り付け先の欄の中の位置。
        ref = {"field": "points", "origin_kind": "transcript_direct", "audio_id": audio_id, "transcript_version": 1,
               "segment_n": 0, "span_start": len(before), "span_end": len(text), "excerpt": quote}
        with homecare_store.transaction(db):
            record = records.create_tx(db, {"visit_id": visit, "patient_id": patient, "points": text},
                                       actor=actor, transcript_refs=[ref])["record_id"]
        result = ts.filter_for_cloud_or_share(db, record, {"points": text}, destination="cloud_shorten")
        assert result["fields"] == {"points": before.rstrip("\n")}  # 引用を外した後の末尾の改行は残さない。
        assert [item["scope"] for item in result["excluded"]] == ["span"]
    finally:
        db.close()


def test_unmarked_copies_are_filtered_for_every_deny_destination(tmp_path):
    db = kit.connect(tmp_path / "homecare.db")
    try:
        actor, patient, visit, cid = _setup_visit(db)
        quote = "合成の日程が変わり朝は不在です。"
        _seed_audio_segment(db, actor, patient, visit, cid, "別の発言です。" + quote + "はい。")
        clean = "薬の説明書を確認しました。"
        fields = {"guidance": clean, "points": clean + quote, "consultation": "はい。",
                  "support": "話者1：合成の連絡", "storage": "seg:0:c:0 参照"}
        record = _confirm_record(db, actor, patient, visit, fields)
        before = db.total_changes
        for destination in DENY_DESTINATIONS:
            result = ts.filter_for_cloud_or_share(db, record, fields, destination=destination)
            assert result["fields"] == {"guidance": clean, "points": "", "consultation": "", "support": "", "storage": ""}
            assert result["excluded_count"] == 4
            assert result["has_transcript_provenance"]
            assert not ts.filter_for_cloud_or_share(db, record, {"points": quote}, destination=destination)["allowed"]
            for quoted in ("「はい。」", "｢はい｡｣", "【はい】", "“はい”", f"「{quote}はい。」", f"｢{quote}\nはい｡｣"):
                assert not ts.filter_for_cloud_or_share(
                    db, record, {"guidance": f"返答は{quoted}でした。"}, destination=destination,
                )["allowed"]
        assert db.total_changes == before
    finally:
        db.close()


def test_destination_policy_table_and_unknown_destination_fail_closed(tmp_path):
    for dest in DENY_DESTINATIONS:
        assert ts.DESTINATION_POLICY[dest]["allowed"] is False
        assert ts.DESTINATION_POLICY[dest]["mode"] == "deny"
    assert ts.DESTINATION_POLICY["manual_confirmed_record_reselect"]["mode"] == "conditional"

    db = kit.connect(tmp_path / "homecare.db")
    try:
        with pytest.raises(ValueError, match="invalid_fields"):
            ts.filter_for_cloud_or_share(db, 1, {"guidance": "合成"}, destination="unknown_sink")
    finally:
        db.close()


def test_non_conversation_memo_record_preserved_for_cloud(tmp_path):
    db = kit.connect(tmp_path / "homecare.db")
    try:
        actor, patient, visit, _ = _setup_visit(db)
        memo_id = homecare_memos.add(db, visit, "通常の訪問メモです。", actor=actor)["memo_id"]
        with homecare_store.transaction(db):
            homecare_store.audit(db, actor, "inference.request", memo_id, None, {"purpose": memo_draft.CODE})
            req = db.execute("SELECT last_insert_rowid()").fetchone()[0]
            homecare_store.audit(db, actor, "inference.result", memo_id, None, {"request": req, "state": "done"})
        rec = _confirm_record(
            db, actor, patient, visit, {"guidance": "通常の指導内容です。"},
            inference_request=[{"request": req, "fields": {"guidance": "accepted"}}],
        )
        assert ts.record_has_transcript_provenance(db, rec) is False
        source = {"guidance": "通常の指導内容です。", "consultation": "", "points": ""}
        res = ts.filter_for_cloud_or_share(db, rec, source, destination="cloud_shorten")
        assert res["allowed"] is True
        assert res["excluded_count"] == 0
        assert res["fields"] == source
    finally:
        db.close()


@pytest.mark.parametrize("destination", DENY_DESTINATIONS)
def test_direct_conversation_draft_and_unknown_origin_blocked_for_all_deny_destinations(tmp_path, destination):
    db = kit.connect(tmp_path / "homecare.db")
    try:
        actor, patient, visit, _ = _setup_visit(db)
        rec = _confirm_record(db, actor, patient, visit, {"guidance": "会話下書き由来の指導。"})
        with homecare_store.transaction(db):
            ts.record_provenance_tx(
                db, patient_id=patient, visit_id=visit, target_kind="record", target_id=rec,
                target_version=2, field="guidance", origin_kind="conversation_draft", actor=actor,
                excerpt="会話下書き由来の指導。",
            )
        assert ts.record_has_transcript_provenance(db, rec) is True
        res = ts.filter_for_cloud_or_share(db, rec, {"guidance": "会話下書き由来の指導。"}, destination=destination)
        assert res["allowed"] is False
        assert res["fields"]["guidance"] == ""
        assert res["excluded_count"] == 1

        # 記録不明（存在しない record_id）も由来不明として fail-closed 拒否する。
        assert ts.record_has_transcript_provenance(db, 999999) is True
        unknown_res = ts.filter_for_cloud_or_share(db, 999999, {"guidance": "不明"}, destination=destination)
        assert unknown_res["allowed"] is False and "unknown_origin" in unknown_res["reasons"]
    finally:
        db.close()


def test_hearing_via_transcript_manual_quote_edit_and_reuse_excluded_while_clean_memo_kept(tmp_path):
    db = kit.connect(tmp_path / "homecare.db")
    try:
        actor, patient, visit, cid = _setup_visit(db)
        quote = "朝は少しふらつきがあります。"
        aid = _seed_audio_segment(db, actor, patient, visit, cid, quote)
        digest = ts.transcript_source_digest(aid, 1, 0, 0, quote)
        with homecare_store.transaction(db):
            fact_id = db.execute(
                "INSERT INTO pharmacy_hearing_facts("
                "patient_id,visit_id,visit_date,visit_version,source_kind,source_id,source_version,field,"
                "start,end,source_digest,speaker,speaker_name,subject,subject_name,kind,certainty,"
                "observed_on,starts_on,ends_on,purposes,actor,created_at,version,withdrawn,reason,identity_key"
                ") VALUES(?,?,?,1,'transcript',?,1,'seg:0:c:0',0,?,?,'patient','','patient','','statement','direct',?,'','','[\"record\"]',?,?,1,0,'',?)",
                (patient, visit, DAY, aid, len(quote), digest, DAY, actor, time.time(), "9" * 64),
            ).lastrowid

        # 1) 聞き取り経由（consultation）と非会話メモ（guidance）が同居する記録。
        rec = _confirm_record(
            db, actor, patient, visit,
            {"guidance": "通常の服薬指導。", "consultation": "非会話メモ。\n" + quote, "points": "手動引用の編集後文。"},
        )
        with homecare_store.transaction(db):
            # consultation へ transcript 聞き取りを採用
            db.execute(
                "INSERT INTO pharmacy_hearing_uses("
                "operation_id,request_digest,patient_id,visit_id,visit_version,fact_id,fact_version,wish_id,"
                "start,end,purpose,target_id,target_version,field,status,offset,length,inserted_digest,field_digest,actor,created_at"
                ") VALUES(?,?,?,?,1,?,1,1,0,?,'record',?,1,'consultation','saved',7,?,?,?,?,?)",
                (
                    "op-" + "b" * 20, "d" * 64, patient, visit, fact_id, len(quote), rec, len(quote),
                    spans.digest(quote), spans.digest("非会話メモ。\n" + quote), actor, time.time(),
                ),
            )
            # points は会話由来の編集後（manual_edit_of_transcript）
            ts.record_provenance_tx(
                db, patient_id=patient, visit_id=visit, target_kind="record", target_id=rec,
                target_version=2, field="points", origin_kind="manual_edit_of_transcript", actor=actor,
                excerpt="手動引用の編集後文。", audio_id=aid, transcript_version=1, segment_n=0,
            )

        assert ts.record_has_transcript_provenance(db, rec, field="consultation") is True
        assert ts.record_has_transcript_provenance(db, rec, field="points") is True
        assert ts.record_has_transcript_provenance(db, rec, field="guidance") is False

        filtered = ts.filter_for_cloud_or_share(
            db, rec,
            {"guidance": "通常の服薬指導。", "consultation": "非会話メモ。\n" + quote, "points": "手動引用の編集後文。"},
            destination="cloud_shorten",
        )
        assert filtered["fields"]["guidance"] == "通常の服薬指導。"
        assert quote not in filtered["fields"]["consultation"]
        assert filtered["fields"]["consultation"] == "非会話メモ。"
        assert filtered["fields"]["points"] == ""
        assert filtered["excluded_count"] == 2

        # 2) 再利用後（reused_transcript）や編集による digest 不一致は欄全体が fail-closed 除外される。
        edited = ts.filter_for_cloud_or_share(
            db, rec,
            {"guidance": "通常の服薬指導。", "consultation": "非会話メモ。\n朝にふらつきあり。"},
            destination="cloud_shorten",
        )
        assert edited["fields"]["consultation"] == ""
        assert edited["fields"]["guidance"] == "通常の服薬指導。"
    finally:
        db.close()


def test_revocation_restore_hold_and_permission_change_prevent_reexposure(tmp_path):
    db = kit.connect(tmp_path / "homecare.db")
    try:
        actor, patient, visit, cid = _setup_visit(db)
        aid = _seed_audio_segment(db, actor, patient, visit, cid, "合成の発言です。")
        rec = _confirm_record(db, actor, patient, visit, {"guidance": "確認済みの業務要約。"})
        with homecare_store.transaction(db):
            ts.record_provenance_tx(
                db, patient_id=patient, visit_id=visit, target_kind="record", target_id=rec,
                target_version=2, field="guidance", origin_kind="transcript_direct", actor=actor,
                excerpt="合成の発言です。", audio_id=aid, transcript_version=1, segment_n=0,
            )
        links.link(db, patient, 11, actor=actor)
        actor_ctx = {"staff_id": actor, "auth_method": "session"}
        reselect_ok = {
            "confirmed_record": True, "human_selected": True, "recipient_reverified": True,
            "purpose_reverified": True, "procedure_reverified": True,
        }

        # 権限変更（患者スコープ外）で再露出しない。
        out_scope = ts.filter_for_cloud_or_share(
            db, rec, {"guidance": "確認済みの業務要約。"},
            destination="manual_confirmed_record_reselect", actor_context=actor_ctx, allowed={99}, reselect=reselect_ok,
        )
        assert out_scope["allowed"] is False and "permission_changed" in out_scope["reasons"]

        # 同意撤回後に過去結果から再露出しない。
        with homecare_store.transaction(db):
            consent.revoke_tx(db, patient, revoked_on=DAY, expected_version=1, actor=actor)
        after_revoke = ts.filter_for_cloud_or_share(
            db, rec, {"guidance": "確認済みの業務要約。"},
            destination="manual_confirmed_record_reselect", actor_context=actor_ctx, allowed={11}, reselect=reselect_ok,
        )
        assert after_revoke["allowed"] is False and "consent_revoked" in after_revoke["reasons"]

        # 復元保留時も再露出しない。
        audio.hold_mark(db)
        after_hold = ts.filter_for_cloud_or_share(
            db, rec, {"guidance": "確認済みの業務要約。"},
            destination="manual_confirmed_record_reselect", actor_context=actor_ctx, allowed={11}, reselect=reselect_ok,
        )
        assert after_hold["allowed"] is False and "restored_hold" in after_hold["reasons"]
    finally:
        db.close()


def test_manual_confirmed_record_reselect_conditional_allow_and_artifact_rejection(tmp_path):
    db = kit.connect(tmp_path / "homecare.db")
    try:
        actor, patient, visit, cid = _setup_visit(db)
        raw_utterance = "今朝はめまいがして立ち上がれませんでした。"
        _seed_audio_segment(db, actor, patient, visit, cid, raw_utterance)
        rec = _confirm_record(db, actor, patient, visit, {"guidance": "起立時の注意点を説明した。"})
        actor_ctx = {"staff_id": actor, "auth_method": "session"}
        reselect_ok = {
            "confirmed_record": True, "human_selected": True, "recipient_reverified": True,
            "purpose_reverified": True, "procedure_reverified": True,
        }

        # 再検証フラグ不足は拒否。
        missing_check = ts.filter_for_cloud_or_share(
            db, rec, {"guidance": "起立時の注意点を説明した。"},
            destination="manual_confirmed_record_reselect", actor_context=actor_ctx,
            reselect={"confirmed_record": True, "human_selected": True},
        )
        assert missing_check["allowed"] is False and "reselect_verification_required" in missing_check["reasons"]

        # 会話原文・話者名・内部印・音声混入はすべて拒否。
        dirty = ts.filter_for_cloud_or_share(
            db, rec,
            {
                "guidance": raw_utterance,
                "consultation": "S1: 相談内容です",
                "points": "参照 seg:0:c:0 を確認",
                "pcm": b"\x00\x01",
            },
            destination="manual_confirmed_record_reselect", actor_context=actor_ctx, reselect=reselect_ok,
        )
        assert dirty["allowed"] is False
        assert dirty["excluded_count"] == 4
        assert set(dirty["reasons"]) == {
            "raw_transcript_excerpt_forbidden",
            "speaker_label_forbidden",
            "internal_marker_forbidden",
            "forbidden_artifact_field",
        }

        # 確定記録から人が確認して選び直した清潔な業務記録のみ条件付き許可される。
        clean = ts.filter_for_cloud_or_share(
            db, rec, {"guidance": "起立時の注意点を説明した。"},
            destination="manual_confirmed_record_reselect", actor_context=actor_ctx, reselect=reselect_ok,
        )
        assert clean["allowed"] is True
        assert clean["excluded_count"] == 0
        assert clean["fields"] == {"guidance": "起立時の注意点を説明した。"}
        for text in ("確認済み。話者A：合成の連絡", "Ｓ１：合成の連絡", "ＳＥＧ：０：Ｃ：０",
                     "確認済み。仮話者１：合成の連絡", "話者不明：確認済み", "重複発話：確認済み", "Ｓ１錠の数量確認"):
            permitted = text.endswith("数量確認")
            fact = {"field": "guidance", "quote": text, "source_kind": "record", "visit_id": visit}
            assert ts.report_excerpt_allowed(db, fact, 0, len(text)) is permitted
            for destination in DENY_DESTINATIONS:
                result = ts.filter_for_cloud_or_share(db, rec, {"guidance": text}, destination=destination)
                assert result["allowed"] is permitted
    finally:
        db.close()


def test_a_part_of_an_utterance_stays_inside_when_staff_words_are_added(tmp_path):
    db = kit.connect(tmp_path / "homecare.db")
    try:
        actor, patient, visit, consent_id = _setup_visit(db)
        _seed_audio_segment(db, actor, patient, visit, consent_id, "今朝はめまいがして立ち上がれませんでした。昼は落ち着きました。")
        record = _confirm_record(db, actor, patient, visit, {"guidance": "起立時の注意点を説明した。"})
        part = "めまいがして立ち上がれませんでした"

        def check(text, **kwargs):
            return ts.filter_for_cloud_or_share(
                db, record, {"guidance": text}, destination="manual_confirmed_record_reselect",
                actor_context={"staff_id": actor, "auth_method": "session"},
                reselect={"confirmed_record": True, "human_selected": True, "recipient_reverified": True,
                          "purpose_reverified": True, "procedure_reverified": True}, **kwargs)

        for text in (part, part + "　職員の加筆です。", "職員の加筆です。　" + part):
            result = check(text, excerpts=(part,))
            assert result["allowed"] is False and "raw_transcript_excerpt_forbidden" in result["reasons"], text
        short = "めまい"
        result = check(short + "\n職員の加筆です。", excerpts=(short,))
        assert result["allowed"] is False and "raw_transcript_excerpt_forbidden" in result["reasons"]
        # 職員が自分で書いた文だけの欄は、これまでどおり出せる。
        own = "起立時の注意点を説明した。職員の加筆です。"
        assert check(own)["fields"] == {"guidance": own}
        assert check(own, excerpts=("起立時の注意点を説明した。",))["allowed"] is True
    finally:
        db.close()

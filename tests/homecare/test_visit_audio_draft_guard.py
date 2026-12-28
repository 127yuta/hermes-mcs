"""完全合成データで会話下書き 11 欄保護・話者投影分離・鮮度・手入力保護・由来維持を検証する（#1684）。"""
from __future__ import annotations

import pytest

import homecare_audio as audio
import homecare_audio_consent as consent
import homecare_store
import homecare_testkit as kit
import homecare_visits
import pharmacy_conversation as conversation
import pharmacy_prescriptions as prescriptions
import pharmacy_records_reports as records
import pharmacy_transcript_sources as ts
from rx_testkit import line as rx_line

DAY = "2026-12-10"


def _turns(*texts, audio_id=10, version=1, has_gap=False):
    return [
        {
            "n": idx,
            "offset": 0,
            "length": len(text),
            "text": text,
            "audio_id": audio_id,
            "version": version,
            "segment": idx,
            "start_sample": idx * 16000,
            "end_sample": (idx + 1) * 16000,
            "has_gap": has_gap,
        }
        for idx, text in enumerate(texts)
    ]


def _item(field, row, text=None):
    return {
        "field": field,
        "text": row["text"] if text is None else text,
        "refs": [
            {
                "turn": row["n"],
                "start": 0,
                "end": len(row["text"]),
                "quote": row["text"],
                "audio_id": row["audio_id"],
                "version": row["version"],
                "segment": row["segment"],
            }
        ],
    }


@pytest.mark.parametrize("field,text", [
    ("adherence", "朝に合成薬AAを飲みました。"),
    ("storage", "薬は棚に置いています。"),
    ("leftover", "合成薬AAが2錠。"),
    ("concurrent", "1月2日から合成薬AAも飲んでいます。"),
    ("condition_change", "眠気があります。"),
    ("support", "今日は2包を袋にまとめました。"),
    ("guidance", "袋の印の見方を説明しました。"),
    ("consultation", "相談したいのは合成薬AAの保管場所です。"),
    ("points", "1月2日に合成薬AAの残りを数える予定です。"),
    ("contact_physician", "主治医に眠気の経過を報告します。"),
    ("contact_team", "訪問看護師に体調の変化を連絡します。"),
])
def test_eleven_fields_validated_and_contact_fields_distinct(field, text):
    rows = _turns(text)
    result = ts.validate_draft_payload([_item(field, rows[0])], turns=rows, drugs=["合成薬AA"])
    assert result["ok"] is True
    assert len(result["accepted"]) == 1
    accepted = result["accepted"][0]
    assert accepted["field"] == field
    assert accepted["refs"][0]["audio_id"] == 10
    assert accepted["refs"][0]["segment"] == 0
    assert accepted["refs"][0]["start"] == 0
    assert accepted["refs"][0]["end"] == len(text)


def test_contact_physician_and_contact_team_cannot_cross_contaminate():
    nurse_rows = _turns("訪問看護師に体調の変化を連絡します。")
    doc_rows = _turns("主治医に眠気の経過を報告します。")
    bad_doc = ts.validate_draft_payload([_item("contact_physician", nurse_rows[0])], turns=nurse_rows)
    bad_team = ts.validate_draft_payload([_item("contact_team", doc_rows[0])], turns=doc_rows)
    assert not bad_doc["ok"] and not bad_doc["accepted"]
    assert bad_doc["rejected"][0]["reason"] == "contact_target_mismatch"
    assert not bad_team["ok"] and not bad_team["accepted"]
    assert bad_team["rejected"][0]["reason"] == "contact_target_mismatch"


@pytest.mark.parametrize("excluded_field", [
    "patient_specific",
    "interactions",
    "leftover_none",
    "adverse_event",
    "leftover_adjustment",
])
def test_excluded_fields_rejected(excluded_field):
    rows = _turns("朝に合成薬AAを飲みました。")
    result = ts.validate_draft_payload([_item(excluded_field, rows[0])], turns=rows, drugs=["合成薬AA"])
    assert not result["ok"]
    assert not result["accepted"]
    assert result["rejected"][0]["reason"] == "excluded_field"


def test_rejects_auto_drug_correction_and_clinical_speculation():
    rows = _turns("朝に合成薬AAを2錠飲みました。", "合成病の疑いがあります。", "合成薬AAの増量を勧める。")
    # 薬の自動補正（AA -> BB）と数値改変（2錠 -> 3錠）を拒否する。
    drug_cor = ts.validate_draft_payload(
        [_item("adherence", rows[0], text="朝に合成薬BBを2錠飲みました。")],
        turns=rows,
        drugs=["合成薬AA", "合成薬BB"],
    )
    assert not drug_cor["accepted"]
    assert drug_cor["rejected"][0]["reason"] == "drug_auto_correction"

    dose_cor = ts.validate_draft_payload(
        [_item("adherence", rows[0], text="朝に合成薬AAを3錠飲みました。")],
        turns=rows,
        drugs=["合成薬AA"],
    )
    assert not dose_cor["accepted"]
    assert dose_cor["rejected"][0]["reason"] == "fact_mismatch"

    # 病気・治療の推測や推奨を拒否する。
    spec = ts.validate_draft_payload(
        [_item("condition_change", rows[1]), _item("consultation", rows[2])],
        turns=rows,
        drugs=["合成薬AA"],
    )
    assert not spec["accepted"]
    assert [r["reason"] for r in spec["rejected"]] == ["clinical_speculation", "clinical_speculation"]


def test_prescriber_exception_quote_only_and_paraphrase_fallback():
    rows = _turns(
        "合成薬AAの減量を処方医に相談します。",
        "朝に合成薬AAを飲みました。",
        "昨日は朝に合成薬AAを飲みました。",
    )
    # 処方医相談例外は引用に限る（言い換えを試みても引用原文へ戻す）。
    prescriber = ts.validate_draft_payload(
        [_item("contact_physician", rows[0], text="合成薬AAの減量を処方医に相談する")],
        turns=rows,
        drugs=["合成薬AA"],
    )
    assert prescriber["ok"]
    entry = prescriber["accepted"][0]
    assert entry["verbatim"] is True
    assert entry["text"] == rows[0]["text"]
    assert entry["fallback_to_quote"] is True

    # 許可した言い換えはそのまま採用、不許可の言い換え（語句脱落）は引用へフォールバックする。
    para_ok = ts.validate_draft_payload(
        [_item("adherence", rows[1], text="朝に合成薬AAを飲んだ")],
        turns=rows,
        drugs=["合成薬AA"],
    )
    assert para_ok["accepted"][0]["text"] == "朝に合成薬AAを飲んだ"
    assert para_ok["accepted"][0]["fallback_to_quote"] is False

    para_fb = ts.validate_draft_payload(
        [_item("adherence", rows[2], text="朝に合成薬AAを飲んだ")],
        turns=rows,
        drugs=["合成薬AA"],
    )
    assert para_fb["accepted"][0]["text"] == rows[2]["text"]
    assert para_fb["accepted"][0]["verbatim"] is True
    assert para_fb["accepted"][0]["fallback_to_quote"] is True


def test_speaker_projection_stripped_from_input_and_evidence_hash():
    base_turns = _turns("朝に合成薬AAを飲みました。")
    projected_turns = [
        dict(
            base_turns[0],
            speaker_label="S1",
            speaker="patient",
            speaker_name="S1",
            speaker_role="本人",
            diarization_id=77,
            diarization_version=2,
            candidates=["S1", "S2"],
            confidence=0.91,
        )
    ]
    cleaned = ts.strip_speaker_projection_from_draft_input(projected_turns)
    assert cleaned == base_turns
    assert ts.draft_evidence_digest(base_turns, drugs=["合成薬AA"]) == ts.draft_evidence_digest(
        projected_turns, drugs=["合成薬AA"]
    )
    # 下書き項目へ話者投影キーや匿名話者番号を混ぜたら拒否する。
    bad_item = dict(_item("adherence", base_turns[0]), speaker_label="S1")
    res = ts.validate_draft_payload([bad_item], turns=base_turns, drugs=["合成薬AA"])
    assert not res["accepted"]
    assert res["rejected"][0]["reason"] == "speaker_projection_forbidden"


def test_partial_recording_exposes_has_gap_and_protects_manual_input():
    rows = _turns("朝に合成薬AAを飲みました。", "薬は棚に置いています。", has_gap=True)
    current = {"adherence": "手入力の服薬状況。", "storage": ""}
    guarded = ts.guard_draft_insertion(
        current,
        [_item("adherence", rows[0]), _item("storage", rows[1])],
        manual_fields={"adherence"},
        turns=rows,
        drugs=["合成薬AA"],
    )
    assert guarded["has_gap"] is True
    assert guarded["incomplete"] is True
    assert guarded["values"]["adherence"] == "手入力の服薬状況。"
    assert guarded["values"]["storage"] == "薬は棚に置いています。"
    assert guarded["inserted"] is True
    assert guarded["inserted_fields"] == ["storage"]
    assert guarded["skipped_manual"] == [{"field": "adherence", "reason": "manual_input_preserved"}]
    assert len(guarded["provenance_entries"]) == 1
    assert guarded["provenance_entries"][0]["audio_id"] == 10
    assert guarded["provenance_entries"][0]["segment_n"] == 1


def test_draft_freshness_rejects_patient_rx_prev_record_consent_and_restore(tmp_path):
    db = kit.connect(tmp_path / "homecare.db")
    try:
        actor, patient = kit.staff_and_patient(db)
        other = kit.patient(db, actor)["patient_id"]
        with homecare_store.transaction(db):
            c_row, _ = consent.record_tx(
                db,
                patient,
                {"explained_on": DAY, "recipient": "self", "recording": "agreed"},
                expected_version=0,
                actor=actor,
            )
        prev_visit = homecare_visits.create(
            db, kit.REGISTRY,
            {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit",
             "visit_date": "2026-12-03", "start_time": "09:00", "status": "done"},
            actor=actor,
        )["visit_id"]
        with homecare_store.transaction(db):
            prev_rec = records.create_tx(
                db,
                {"visit_id": prev_visit, "patient_id": patient, "points": "前回申し送り", "patient_specific": "確認済み"},
                actor=actor,
            )["record_id"]
            records.confirm_tx(db, kit.REGISTRY, prev_rec, expected_version=1, actor=actor)
        visit = homecare_visits.create(
            db, kit.REGISTRY,
            {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit",
             "visit_date": DAY, "start_time": "10:00", "status": "planned"},
            actor=actor,
        )["visit_id"]
        # オーディオフォルダのマークを台帳と同期させて復元保留を解除する。
        audio.open_root(db, create=True)
        audio._write_mark(audio.open_root(db), str(audio.ledger_mark(db)))

        snap = {
            "patient_id": patient,
            "visit_id": visit,
            "visit_version": 1,
            "consent_id": c_row["consent_id"],
            "rx_versions": [],
            "previous_record": [prev_rec, 2, 1],
        }
        assert ts.is_draft_fresh(db, patient_id=patient, visit_id=visit, snapshot=snap) == {"fresh": True, "reasons": []}

        # 別患者
        wrong = ts.is_draft_fresh(db, patient_id=other, visit_id=visit, snapshot=snap)
        assert not wrong["fresh"] and "patient_mismatch" in wrong["reasons"]

        # 処方変更
        prescriptions.create(
            db,
            {"patient_id": patient, "issued_on": "2026-12-01", "institution": "合成医院",
             "lines": [rx_line("合成薬AA", days=14, started_on="2026-12-01")]},
            actor=actor,
        )
        rx_stale = ts.is_draft_fresh(db, patient_id=patient, visit_id=visit, snapshot=snap)
        assert not rx_stale["fresh"] and "prescription_changed" in rx_stale["reasons"]

        # 前回記録改訂
        with homecare_store.transaction(db):
            records.correct_tx(
                db, prev_rec, {"points": "改訂後の申し送り", "patient_specific": "確認済み"},
                reason="合成の訂正", expected_version=2, actor=actor,
            )
        prev_stale = ts.is_draft_fresh(db, patient_id=patient, visit_id=visit, snapshot=snap)
        assert not prev_stale["fresh"] and "previous_record_changed" in prev_stale["reasons"]

        # 同意撤回
        with homecare_store.transaction(db):
            consent.revoke_tx(db, patient, revoked_on=DAY, expected_version=1, actor=actor)
        revoked = ts.is_draft_fresh(db, patient_id=patient, visit_id=visit, snapshot=snap)
        assert not revoked["fresh"] and "consent_revoked" in revoked["reasons"]

        # 復元保留
        audio.hold_mark(db)
        held = ts.is_draft_fresh(db, patient_id=patient, visit_id=visit, snapshot=snap)
        assert not held["fresh"] and "restored_hold" in held["reasons"]
    finally:
        db.close()


def test_carry_draft_insertion_provenance_across_autosave_correct_and_confirm(tmp_path):
    db = kit.connect(tmp_path / "homecare.db")
    try:
        actor, patient = kit.staff_and_patient(db)
        visit = homecare_visits.create(
            db, kit.REGISTRY,
            {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": DAY},
            actor=actor,
        )["visit_id"]
        with homecare_store.transaction(db):
            homecare_store.audit(db, actor, "inference.request", visit, None, {"purpose": conversation.CODE})
            req_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
            rec = records.create_tx(
                db, {"visit_id": visit, "patient_id": patient, "storage": "薬は棚に置いています。"}, actor=actor,
            )["record_id"]
            first = ts.carry_draft_insertion_provenance_tx(
                db,
                patient_id=patient,
                visit_id=visit,
                record_id=rec,
                target_version=1,
                actor=actor,
                inference_request_id=req_id,
                inserted=True,
                inserted_entries=[
                    {
                        "field": "storage",
                        "origin_kind": "conversation_draft",
                        "audio_id": 10,
                        "transcript_version": 1,
                        "segment_n": 0,
                        "correction_version": 0,
                        "span_start": 0,
                        "span_end": 11,
                        "excerpt": "薬は棚に置いています。",
                    }
                ],
                event_kind="create",
            )
            assert first["inserted"] is True
            assert first["inference_request_ids"] == [req_id]

            # 次の自動保存・訂正・確定で inserted=False かつ依頼番号省略でも、由来と依頼番号が落ちない。
            auto = ts.carry_draft_insertion_provenance_tx(
                db, patient_id=patient, visit_id=visit, record_id=rec, target_version=2, actor=actor,
                prior_state=first, inserted=False, event_kind="autosave",
            )
            assert auto["inserted"] is True and auto["inference_request_ids"] == [req_id]

            corr = ts.carry_draft_insertion_provenance_tx(
                db, patient_id=patient, visit_id=visit, record_id=rec, target_version=3, actor=actor,
                inserted=False, event_kind="correct",
            )
            assert corr["inserted"] is True and corr["inference_request_ids"] == [req_id]

            conf = ts.carry_draft_insertion_provenance_tx(
                db, patient_id=patient, visit_id=visit, record_id=rec, target_version=4, actor=actor,
                inserted=False, event_kind="confirm",
            )
            assert conf["inserted"] is True and conf["inference_request_ids"] == [req_id]

        rows = db.execute(
            "SELECT target_version,origin_kind,inference_request_id FROM pharmacy_transcript_provenance "
            "WHERE target_kind='record' AND target_id=? ORDER BY provenance_id",
            (rec,),
        ).fetchall()
        assert [(r["target_version"], r["origin_kind"], r["inference_request_id"]) for r in rows] == [
            (1, "conversation_draft", req_id),
            (2, "conversation_draft", req_id),
            (3, "manual_edit_of_transcript", req_id),
            (4, "conversation_draft", req_id),
        ]
    finally:
        db.close()

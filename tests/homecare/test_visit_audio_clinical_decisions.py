"""完全合成データで VA40-VA43（使い道分離・申告並列比較・残薬処方照合・夜間頓用時系列）を検証する。"""
from __future__ import annotations

import hashlib
import secrets
import sqlite3
import time
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest

import homecare_api
import homecare_audio as audio
import homecare_audio_consent as consent
import homecare_schema_contract as schema_contract
import homecare_store
import homecare_testkit as kit
import homecare_visits
import local_chat_homecare
import pharmacy_prescriptions as prescriptions
import pharmacy_residuals as residuals
import pharmacy_tables
import pharmacy_transcript_clinical as tc
import pharmacy_transcript_sources as ts
from rx_testkit import line as rx_line

DAY = "2026-12-10"
NEXT_DAY = "2026-12-15"


def _seed_transcript(db, actor, patient, visit, body, *, segment_n=0, has_gap=0, transcript_version=1):
    now = time.time()
    c_row = consent.recording_consent(db, patient)
    if c_row is None:
        with homecare_store.transaction(db):
            c_row, _ = consent.record_tx(
                db,
                patient,
                {"explained_on": DAY, "recipient": "self", "recording": "agreed"},
                expected_version=0,
                actor=actor,
            )
    with homecare_store.transaction(db):
        aid = db.execute(
            "INSERT INTO visit_audio(visit_id,patient_id,consent_id,actor,visit_date,session_tag,state,"
            "storage_key,samples,has_gap,created_at,updated_at,delete_after) "
            "VALUES(?,?,?,?,?,?,'sealed',?,16000,?,?,?,?)",
            (visit, patient, c_row["consent_id"], actor, DAY, "a" * 32, secrets.token_hex(16), has_gap, now, now, now + 86400),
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


def _save_fact(
    db,
    *,
    actor,
    actor_ctx,
    patient,
    visit,
    visit_version,
    audio_id,
    body,
    start=0,
    end=None,
    speaker="patient",
    speaker_name="",
    subject="patient",
    subject_name="",
    kind="statement",
    certainty="direct",
    observed_on="",
    starts_on="",
    ends_on="",
    purposes=None,
):
    end = len(body) if end is None else end
    digest = ts.transcript_source_digest(audio_id, 1, 0, 0, body)
    with homecare_store.transaction(db):
        res = tc.save_transcript_facts_batch_tx(
            db,
            patient_id=patient,
            visit_id=visit,
            expected_visit_version=visit_version,
            selections=[{
                "audio_id": audio_id,
                "transcript_version": 1,
                "segment_n": 0,
                "correction_version": 0,
                "source_digest": digest,
                "start": start,
                "end": end,
                "speaker": speaker,
                "speaker_name": speaker_name,
                "subject": subject,
                "subject_name": subject_name,
                "kind": kind,
                "certainty": certainty,
                "observed_on": observed_on,
                "starts_on": starts_on,
                "ends_on": ends_on,
                "purposes": list(purposes or []),
            }],
            actor=actor,
            actor_context=actor_ctx,
            allowed=None,
            registry=kit.REGISTRY,
        )
    return res["fact_ids"][0]


def _create_rx(db, actor, patient, issued_on, lines, *, prep_groups=None, mixes=None):
    return prescriptions.create(
        db,
        {
            "patient_id": patient,
            "issued_on": issued_on,
            "institution": "合成在宅クリニック",
            "prescription_kind": "regular",
            "lines": lines,
            "prep_groups": prep_groups or [],
            "mixes": mixes or [],
        },
        actor=actor,
    )


def _line(drug_name, *, code="690000001", usage="1日1回朝食後", days=14, line_kind="regular",
          one_pack=None, mixing=None, rp_no=1, times=None):
    extra = {"drug_code": code}
    if line_kind == "prn":
        extra["times"] = times or 10
        form = "2"
    else:
        extra["days"] = days
        form = "1"
    if one_pack is not None:
        extra["one_pack"] = one_pack
    if mixing is not None:
        extra["mixing"] = mixing
    return rx_line(drug_name, rp_no=rp_no, form=form, usage=usage, **extra)


def test_migration_0083_append_only_and_schema_contract(tmp_path):
    db = kit.connect(tmp_path / "homecare.db")
    try:
        assert schema_contract.lint_migration_files(kit.REGISTRY.modules) == []

        for table in ("pharmacy_transcript_claim_resolutions", "pharmacy_transcript_night_links"):
            assert pharmacy_tables.TABLES[table] == schema_contract.Table(schema_contract.APPEND_ONLY)
        assert schema_contract.lint_tables(db, kit.REGISTRY.modules) == []

        actor, patient = kit.staff_and_patient(db)
        visit = homecare_visits.create(
            db, kit.REGISTRY,
            {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": DAY},
            actor=actor,
        )
        actor_ctx = {"staff_id": actor, "auth_method": "session"}
        body = "本人は飲んだと言い、家族は残っていると言いました。"
        aid = _seed_transcript(db, actor, patient, visit["visit_id"], body)
        f1 = _save_fact(db, actor=actor, actor_ctx=actor_ctx, patient=patient, visit=visit["visit_id"],
                        visit_version=visit["version"], audio_id=aid, body=body, start=0, end=10, speaker="patient")
        f2 = _save_fact(db, actor=actor, actor_ctx=actor_ctx, patient=patient, visit=visit["visit_id"],
                        visit_version=visit["version"], audio_id=aid, body=body, start=10, end=len(body), speaker="family")

        with homecare_store.transaction(db):
            res = tc.record_claim_resolution_tx(
                db, patient_id=patient, visit_id=visit["visit_id"], fact_ids=[f1, f2],
                decision="different_claim", operation_id="op-va41-append-1",
                actor=actor, actor_context=actor_ctx, allowed=None,
            )
            link = tc.record_night_link_tx(
                db, patient_id=patient, visit_id=visit["visit_id"], fact_id=f1,
                category="usage_report", link_state="linked", expected_link_id=None, operation_id="op-va43-append-1",
                actor=actor, actor_context=actor_ctx, allowed=None,
            )

        with pytest.raises(sqlite3.IntegrityError, match="append_only"):
            db.execute("UPDATE pharmacy_transcript_claim_resolutions SET decision='deferred' WHERE resolution_id=?",
                       (res["resolution_id"],))
        with pytest.raises(sqlite3.IntegrityError, match="append_only"):
            db.execute("DELETE FROM pharmacy_transcript_claim_resolutions WHERE resolution_id=?",
                       (res["resolution_id"],))
        with pytest.raises(sqlite3.IntegrityError, match="append_only"):
            db.execute("UPDATE pharmacy_transcript_night_links SET link_state='repost' WHERE link_id=?",
                       (link["link_id"],))
        with pytest.raises(sqlite3.IntegrityError, match="append_only"):
            db.execute("DELETE FROM pharmacy_transcript_night_links WHERE link_id=?",
                       (link["link_id"],))
    finally:
        db.close()


def test_va40_usage_context_and_idempotent_batch_save(tmp_path):
    db = kit.connect(tmp_path / "homecare.db")
    try:
        actor, patient = kit.staff_and_patient(db)
        visit = homecare_visits.create(
            db, kit.REGISTRY,
            {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": DAY},
            actor=actor,
        )
        actor_ctx = {"staff_id": actor, "auth_method": "session"}
        body = "自分で飲みたい。娘から来月は朝の手伝いが難しいと報告あり。"
        aid = _seed_transcript(db, actor, patient, visit["visit_id"], body)
        split = body.index("。") + 1

        ctx = tc.prepare_transcript_usage_context(
            db,
            patient_id=patient,
            visit_id=visit["visit_id"],
            audio_id=aid,
            transcript_version=1,
            segment_n=0,
            selections=[
                {"start": 0, "end": split, "usage_category": "wish", "speaker": "patient", "subject": "patient"},
                {"start": split, "end": len(body), "usage_category": "family_report", "speaker": "family",
                 "speaker_name": "娘", "subject": "patient", "kind": "plan", "starts_on": "2027-01-01"},
            ],
            actor_context=actor_ctx,
            allowed=None,
        )
        assert ctx["recording_time_reused"] is False
        assert ctx["auto_apply_blocked"] is True
        assert len(ctx["items"]) == 2
        # 未確認の発生日は空欄のまま保持し、録音時刻を流用しない。
        assert ctx["items"][0]["observed_on"] == ""
        assert ctx["items"][0]["certainty"] == "unknown"
        assert ctx["items"][0]["recording_time_reused"] is False
        assert ctx["items"][1]["starts_on"] == "2027-01-01"
        assert ctx["items"][1]["ends_on"] == ""

        # 匿名話者ラベルは拒否される。
        with pytest.raises(ValueError, match="invalid_fields"):
            tc.prepare_transcript_usage_context(
                db, patient_id=patient, visit_id=visit["visit_id"], audio_id=aid, transcript_version=1, segment_n=0,
                selections=[{"start": 0, "end": split, "speaker": "other", "speaker_name": "S1"}],
                actor_context=actor_ctx, allowed=None,
            )

        digest = ctx["source_digest"]
        batch = [
            {
                "audio_id": aid, "transcript_version": 1, "segment_n": 0, "correction_version": 0,
                "source_digest": digest, "start": 0, "end": split,
                "speaker": "patient", "speaker_name": "", "subject": "patient", "subject_name": "",
                "kind": "statement", "certainty": "direct", "observed_on": "", "starts_on": "", "ends_on": "",
                "purposes": ["record", "profile"],
            },
            {
                "audio_id": aid, "transcript_version": 1, "segment_n": 0, "correction_version": 0,
                "source_digest": digest, "start": split, "end": len(body),
                "speaker": "family", "speaker_name": "娘", "subject": "patient", "subject_name": "",
                "kind": "plan", "certainty": "reported", "observed_on": "", "starts_on": "2027-01-01", "ends_on": "",
                "purposes": ["carryover", "schedule"],
            },
        ]
        with homecare_store.transaction(db):
            first = tc.save_transcript_facts_batch_tx(
                db, patient_id=patient, visit_id=visit["visit_id"], expected_visit_version=visit["version"],
                selections=batch, operation_id="op-va40-batch-001",
                actor=actor, actor_context=actor_ctx, allowed=None, registry=kit.REGISTRY,
            )
        assert first["count"] == 2
        assert len(first["created_fact_ids"]) == 2
        assert first["reused_fact_ids"] == []

        # 同一範囲・同一用途の再送は冪等に既存 2 件（各 1 件）のまま維持する。
        with homecare_store.transaction(db):
            second = tc.save_transcript_facts_batch_tx(
                db, patient_id=patient, visit_id=visit["visit_id"], expected_visit_version=visit["version"],
                selections=batch, operation_id="op-va40-batch-002",
                actor=actor, actor_context=actor_ctx, allowed=None, registry=kit.REGISTRY,
            )
        assert second["fact_ids"] == first["fact_ids"]
        assert second["created_fact_ids"] == []
        assert second["reused_fact_ids"] == first["fact_ids"]
        total_facts = db.execute("SELECT count(*) FROM pharmacy_hearing_facts WHERE patient_id=?", (patient,)).fetchone()[0]
        assert total_facts == 2

        # 監査に会話本文が複製されていないことを確認する。
        audits = db.execute("SELECT after_json FROM audit_events WHERE kind='pharmacy.hearing.save'").fetchall()
        for row in audits:
            assert "自分で飲みたい" not in (row["after_json"] or "")
            assert "朝の手伝い" not in (row["after_json"] or "")

        # 既存重複が prepare_transcript_usage_context に返る。
        ctx2 = tc.prepare_transcript_usage_context(
            db, patient_id=patient, visit_id=visit["visit_id"], audio_id=aid, transcript_version=1, segment_n=0,
            selections=[{"start": 0, "end": split, "speaker": "patient", "subject": "patient",
                         "kind": "statement", "certainty": "direct", "purposes": ["record", "profile"]}],
            actor_context=actor_ctx, allowed=None,
        )
        assert ctx2["items"][0]["has_existing_overlap"] is True
        assert ctx2["items"][0]["existing_overlaps"][0]["exact_duplicate"] is True

        # 本人希望・予定変更保存で担当者や生活ルール・訪問状態が自動更新されていない。
        visit_after = db.execute("SELECT staff_id,status,version FROM visits WHERE visit_id=?", (visit["visit_id"],)).fetchone()
        assert visit_after["staff_id"] == actor and visit_after["status"] == "planned" and visit_after["version"] == visit["version"]
    finally:
        db.close()


def test_hearing_shows_current_text_but_reports_exclude_reverted_quotes(tmp_path, monkeypatch):
    import homecare_transcript_curation as curation
    import pharmacy_hearings as hearings

    db = kit.connect(tmp_path / "homecare.db")
    try:
        actor, patient = kit.staff_and_patient(db)
        visit = homecare_visits.create(
            db, kit.REGISTRY, {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit",
                               "visit_date": DAY}, actor=actor,
        )["visit_id"]
        ctx = {"staff_id": actor, "auth_method": "session"}
        original = "合成薬AAが残っています。"
        corrected = "朝の薬AAが残っています。"
        audio_id = _seed_transcript(db, actor, patient, visit, original)

        def change(version, action, *, start=0, end=2, **values):
            with homecare_store.transaction(db):
                return curation.add_correction_tx(
                    db, actor_context=ctx, actor=actor, patient_id=patient, visit_id=visit, audio_id=audio_id,
                    transcript_version=1, segment_n=0, char_start=start, char_end=end, expected_version=version,
                    operation_id=f"synthetic-correction-{version}", action=action, **values,
                )

        def sources(context):
            return [row["body"] for row in hearings._sources(
                db, patient, [visit], {"transcript"}, ctx=SimpleNamespace(actor_context=context, allowed=None),
            )]

        saved = change(0, "correct", corrected_text="朝の")
        assert sources(ctx) == [corrected]
        assert not sources(None)

        def allowed(text):
            fact = {"visit_id": visit, "source_kind": "transcript", "quote": text}
            return ts.report_excerpt_allowed(db, fact, 0, len(text))

        unrelated = "次回は書類をお持ちください。"
        assert allowed(unrelated)
        assert not allowed(original) and not allowed(corrected)
        change(1, "revert", reverts_correction_id=saved["correction_id"])
        assert sources(ctx) == [original]
        assert not sources(None)
        assert allowed(unrelated)
        assert not allowed(original) and not allowed(corrected)
        copied = {"visit_id": visit, "source_kind": "record", "field": "guidance", "quote": corrected}
        assert not ts.report_excerpt_allowed(db, copied, 0, 4, inserted=corrected[:4] + " は確認済み")

        # 2箇所の訂正と片方だけ取り消した中間の版も対象。成立しなかった組合せは除外しない。
        evening = change(2, "correct", corrected_text="夕の")
        other = change(3, "correct", start=3, end=5, corrected_text="BB")
        change(4, "revert", reverts_correction_id=evening["correction_id"])
        change(5, "needs_check", start=4, end=5)
        assert sources(ctx) == ["合成薬BBが残っています。"]
        change(6, "revert", start=3, end=5, reverts_correction_id=other["correction_id"])
        assert sources(ctx) == [original]
        before = db.total_changes
        for text in (original, corrected, "夕の薬AAが残っています。", "夕の薬BBが残っています。", "合成薬BBが残っています。"):
            assert not allowed(text)
        assert allowed("朝の薬BBが残っています。") and allowed(unrelated)
        monkeypatch.setattr(curation, "original_span_digest", lambda *_: "0" * 64)
        assert not allowed(unrelated)
        assert db.total_changes == before
    finally:
        db.close()


def test_reports_recheck_automatic_copies_when_a_transcript_becomes_available(db, monkeypatch):
    import json

    import pharmacy_cloud_sources
    import pharmacy_hearing_evidence as evidence
    import pharmacy_records_reports as reports
    import pharmacy_report_shorten as shorten
    from homecare_document_context import ContextError
    from test_pharmacy_visit_report import World, copying, report_review

    monkeypatch.setattr(copying, "generic_resolver", lambda: None)
    monkeypatch.setattr(report_review.pharmacy_drug_search, "config", lambda: {})
    world = World(db)
    world.setting("core.office.name", "合成 薬局")
    world.coverage()
    visit = world.visit()
    quote = "合成の日程が変わり朝は不在です。"
    clean = "次回は書類を確認します。"
    key = world.record(visit, guidance=quote, consultation=clean + quote, points=clean)["record_id"]

    def old_form():
        world.setting("pharmacy.report.document_form", False)
        with homecare_store.transaction(db):
            result = reports.draft_report_tx(db, kit.REGISTRY, key, "physician", recipient="合成医院",
                                             patient_id=world.pid, actor=world.pharmacist)
        return result["report_id"]

    def snapshot(report):
        return db.execute("SELECT snapshot_json FROM pharmacy_reports WHERE report_id=?", (report,)).fetchone()[0]

    old = old_form()
    frozen = snapshot(old)
    world.setting("pharmacy.report.document_form", True)
    first = world.generate(world.open(visit))
    assert json.loads(frozen)["guidance"] == first["values"]["guidance"] == quote
    body = "別の発言です。" + quote
    audio_id = _seed_transcript(db, world.pharmacist, world.pid, visit["visit_id"], body)
    before = db.total_changes
    expected = {"guidance": "", "consultation": "", "points": clean}
    assert shorten.collect(db, {"id": key})[0] == expected
    assert pharmacy_cloud_sources.report(db, world.pid, key) == expected
    assert not evidence.shareable(db, key, world.pid, "physician", {"guidance_excerpt": quote})
    assert not evidence.shareable(db, key, world.pid, "caremanager", {"key_message": quote})
    assert evidence.shareable(db, key, world.pid, "physician", {"guidance": clean})
    assert "evidence_missing" in world.get(first)["problems"]
    with pytest.raises(homecare_store.Conflict, match="evidence_missing"):
        reports.render_report_html(db, old, patient_id=world.pid)
    assert db.total_changes == before
    with pytest.raises(ContextError, match="evidence_missing"):
        world.confirm(first)
    _save_fact(db, actor=world.pharmacist, actor_ctx={"staff_id": world.pharmacist, "auth_method": "session"},
               patient=world.pid, visit=visit["visit_id"], visit_version=visit["version"], audio_id=audio_id, body=body,
               start=body.index(quote))
    assert shorten.collect(db, {"id": key})[0] == expected
    second = world.generate(world.open(visit, "caremanager"))
    assert {field: second["values"].get(field, "") for field in expected} == expected
    newer = json.loads(snapshot(old_form()))
    assert {field: newer[field] for field in expected} == expected
    assert snapshot(old) == frozen
    other = world.visit("2026-12-11")
    other_key = world.record(other, guidance=quote)["record_id"]
    assert shorten.collect(db, {"id": other_key})[0]["guidance"] == quote


def test_automatic_copy_checks_the_untrimmed_field_but_not_unrelated_sentence_endings(db):
    import pharmacy_hearing_evidence as evidence
    from test_pharmacy_hearings import post, select, sources
    from test_pharmacy_visit_report import World

    world = World(db)
    visit = world.visit()
    actor, patient, key = world.pharmacist, world.pid, visit["visit_id"]
    clean, quote, caution = "書類を確認します。", "朝は不在です。", "玄関の段差で転倒しそうです。"
    record = world.record(visit, guidance=clean + quote, points=clean, consultation=caution)
    field = next(s for s in sources(db, patient, key)["sources"]
                 if s["source_kind"] == "record" and s["field"] == "guidance")
    post(db, actor, patient, key, version=visit["version"], facts=[select(field, len(clean), len(clean + quote))])
    values = {"patient_id": patient, "guidance": clean + quote, "points": clean, "consultation": caution}
    assert evidence.report_fields(db, record["record_id"], values)["guidance"] == clean
    _seed_transcript(db, actor, patient, key, "はい。そうです。" + quote)
    assert evidence.report_fields(db, record["record_id"], values) == {**values, "guidance": ""}
    assert evidence.shareable(db, record["record_id"], patient, "physician", {"consultation": caution})
    assert not evidence.shareable(db, record["record_id"], patient, "physician", {"consultation": "そうです。"})


@pytest.mark.parametrize("body,statement,flag,blocked", [
    ("はい。", "はい。", 1, True),
    ("「痛い。」", "痛い。", 1, True),
    ("返答は｢痛い。｣でした。", "痛い。", 1, True),
    ("", "残薬なし", 1, False),
    ("残薬なし", "残薬なし", 0, True),
])
def test_generated_leftover_label_is_not_a_recorded_statement(db, monkeypatch, body, statement, flag, blocked):
    import pharmacy_records_reports as reports
    from test_pharmacy_visit_report import RECORD, World, copying, report_review

    monkeypatch.setattr(copying, "generic_resolver", lambda: None)
    monkeypatch.setattr(report_review.pharmacy_drug_search, "config", lambda: {})
    world = World(db)
    world.setting("core.office.name", "合成 薬局")
    world.setting("pharmacy.report.document_form", True)
    world.coverage()
    visit = world.visit()
    record = world.record(visit, leftover=body, leftover_none=flag)
    document = world.generate(world.open(visit))
    expected = "残薬なし　" + body if flag and body else "残薬なし"
    assert document["values"]["leftover"] == expected
    aid = _seed_transcript(db, world.pharmacist, world.pid, visit["visit_id"], statement)
    if not body:
        _save_fact(db, actor=world.pharmacist, actor_ctx={"staff_id": world.pharmacist, "auth_method": "session"},
                   patient=world.pid, visit=visit["visit_id"], visit_version=visit["version"], audio_id=aid, body=statement)
    assert ("evidence_missing" in world.get(document)["problems"]) is blocked
    # The saved document is still based on the original version, even when its checkbox has since changed.
    with homecare_store.transaction(db):
        reports.correct_tx(db, record["record_id"], {**RECORD, "leftover": "別の確認内容", "leftover_none": 1 - flag},
                           reason="合成の訂正", expected_version=record["version"], actor=world.pharmacist)
    assert ("evidence_missing" in world.get(document)["problems"]) is blocked


def test_reverted_correction_blocks_existing_report_quote_until_replaced(db, monkeypatch):
    import homecare_documents
    import homecare_transcript_curation as curation
    from homecare_document_context import ContextError
    from test_pharmacy_reuse import BODY, choice, reports, save

    world, args, docs = reports(db, monkeypatch)
    actor, patient, visit, _ = args
    original = "合成の予定"
    audio_id = _seed_transcript(db, actor, patient, visit, original)
    end = BODY.index("、")
    use = save(db, choice(db, args, "doctor", end=end))
    draft = world.get(docs[0])
    assert not draft["problems"] and draft["values"]["key_message"] == BODY[:end]

    def change(version, action, **values):
        with homecare_store.transaction(db):
            return curation.add_correction_tx(
                db, actor_context={"staff_id": actor, "auth_method": "session"}, actor=actor, patient_id=patient,
                visit_id=visit, audio_id=audio_id, transcript_version=1, segment_n=0, char_start=0, char_end=len(original),
                expected_version=version, operation_id=f"synthetic-report-{version}", action=action, **values,
            )

    corrected = change(0, "correct", corrected_text=BODY[:end])
    assert "evidence_missing" in world.get(draft)["problems"]
    change(1, "revert", reverts_correction_id=corrected["correction_id"])
    stale = world.get(draft)
    assert "evidence_missing" in stale["problems"] and stale["status"] == "draft"
    with pytest.raises(ContextError, match="evidence_missing"):
        world.confirm(stale)
    with homecare_store.transaction(db):
        homecare_documents.save_draft_tx(db, kit.REGISTRY, draft["document_id"], {"key_message": ""}, actor=actor,
                                         expected_version=stale["version"], removed_hearing_uses=[use["use_id"]])
    save(db, choice(db, args, "doctor", start=BODY.index("来月")))
    assert world.confirm(world.get(draft))["status"] == "confirmed"


def test_a_confirmed_speaker_is_offered_for_the_chosen_words(tmp_path):
    import homecare_transcript_curation as curation

    db = kit.connect(tmp_path / "homecare.db")
    try:
        actor, patient = kit.staff_and_patient(db)
        visit = homecare_visits.create(
            db, kit.REGISTRY,
            {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": DAY},
            actor=actor,
        )
        actor_ctx = {"staff_id": actor, "auth_method": "session"}
        aid = _seed_transcript(db, actor, patient, visit["visit_id"], "朝は飲む。夜は忘れる。確認中。")
        scope = {
            "patient_id": patient, "visit_id": visit["visit_id"], "audio_id": aid, "transcript_version": 1,
            "segment_n": 0, "actor_context": actor_ctx,
        }
        with homecare_store.transaction(db):
            for version, (start, end, role) in enumerate(((0, 5, "patient"), (5, 11, "family"))):
                curation.set_segment_speaker_tx(
                    db, **scope, char_start=start, char_end=end, role=role, expected_version=version,
                    operation_id=f"op-hint-speaker-{version}", actor=actor,
                )

        def offered(*ranges):
            shown = tc.prepare_transcript_usage_context(
                db, **scope, selections=[{"start": start, "end": end} for start, end in ranges], allowed=None,
            )
            return [item["speaker_hint"]["speaker"] for item in shown["items"]]

        # 2人の発言、または話者を確認していない部分に掛かるときは不明のままにする。
        assert offered((0, 5), (5, 11), (3, 8), (8, 15)) == ["patient", "family", "unknown", "unknown"]

        # 訂正で文字数が変わっても、訂正後の位置から元の発言の話者を選ぶ。
        with homecare_store.transaction(db):
            curation.add_correction_tx(
                db, **scope, char_start=0, char_end=1, action="correct", corrected_text="毎日の朝食後",
                expected_version=0, operation_id="op-hint-correct-01", actor=actor,
            )
        assert offered((5, 10), (10, 16)) == ["patient", "family"]
    finally:
        db.close()


def test_va41_conflicting_claims_parallel_and_withdrawal_hold(tmp_path):
    db = kit.connect(tmp_path / "homecare.db")
    try:
        actor, patient = kit.staff_and_patient(db)
        visit = homecare_visits.create(
            db, kit.REGISTRY,
            {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": DAY},
            actor=actor,
        )
        actor_ctx = {"staff_id": actor, "auth_method": "session"}
        body = "本人は昨夜飲んだと話した。家族は棚にそのまま残っていたと話した。"
        aid = _seed_transcript(db, actor, patient, visit["visit_id"], body)
        split = body.index("。") + 1
        f_patient = _save_fact(
            db, actor=actor, actor_ctx=actor_ctx, patient=patient, visit=visit["visit_id"],
            visit_version=visit["version"], audio_id=aid, body=body, start=0, end=split,
            speaker="patient", certainty="direct",
        )
        f_family = _save_fact(
            db, actor=actor, actor_ctx=actor_ctx, patient=patient, visit=visit["visit_id"],
            visit_version=visit["version"], audio_id=aid, body=body, start=split, end=len(body),
            speaker="family", speaker_name="長女", certainty="reported",
        )

        cmp_ok = tc.compare_conflicting_claims(
            db, patient_id=patient, visit_id=visit["visit_id"], fact_ids=[f_patient, f_family],
            actor_context=actor_ctx, allowed=None,
        )
        assert cmp_ok["comparison_state"] == "ready"
        assert cmp_ok["visible"] is True
        assert len(cmp_ok["claims"]) == 2
        assert cmp_ok["auto_winner"] is None
        assert cmp_ok["recommended_truth"] is None
        assert cmp_ok["differences"]["speakers_differ"] is True
        assert cmp_ok["handoff_refs"]["carryover_ref"]["fact_ids"] == sorted([f_patient, f_family])
        assert cmp_ok["handoff_refs"]["inquiry_ref"]["auto_generated_proposal"] is False

        # 人の判断を追記・冪等再送・改訂できる。
        with homecare_store.transaction(db):
            r1 = tc.record_claim_resolution_tx(
                db, patient_id=patient, visit_id=visit["visit_id"], fact_ids=[f_patient, f_family],
                decision="different_claim", drug_name="合成薬AA", event_date=DAY,
                confirm_target="次回訪問時に本人・家族同席で確認", operation_id="op-va41-res-001",
                actor=actor, actor_context=actor_ctx, allowed=None,
            )
            r1_dup = tc.record_claim_resolution_tx(
                db, patient_id=patient, visit_id=visit["visit_id"], fact_ids=[f_patient, f_family],
                decision="different_claim", drug_name="合成薬AA", event_date=DAY,
                confirm_target="次回訪問時に本人・家族同席で確認", operation_id="op-va41-res-001",
                actor=actor, actor_context=actor_ctx, allowed=None,
            )
        # 別の画面で、最初の判断を見ないまま送った判断は受け付けない。
        with pytest.raises(homecare_store.Conflict, match="version_conflict"):
            with homecare_store.transaction(db):
                tc.record_claim_resolution_tx(
                    db, patient_id=patient, visit_id=visit["visit_id"], fact_ids=[f_patient, f_family],
                    decision="same_event", operation_id="op-va41-res-stale",
                    actor=actor, actor_context=actor_ctx, allowed=None,
                )
        assert [r["resolution_id"] for r in tc.compare_conflicting_claims(
            db, patient_id=patient, visit_id=visit["visit_id"], fact_ids=[f_patient, f_family],
            actor_context=actor_ctx, allowed=None,
        )["resolutions"]] == [r1["resolution_id"]]
        with homecare_store.transaction(db):
            r2 = tc.record_claim_resolution_tx(
                db, patient_id=patient, visit_id=visit["visit_id"], fact_ids=[f_patient, f_family],
                decision="separate_event", drug_name="合成薬AA", event_date=DAY,
                operation_id="op-va41-res-002", supersedes=r1["resolution_id"], expected_version=1,
                actor=actor, actor_context=actor_ctx, allowed=None,
            )
        assert r1_dup["idempotent"] is True and r1_dup["resolution_id"] == r1["resolution_id"]
        assert r2["version"] == 2 and r2["supersedes"] == r1["resolution_id"]

        # 監査に会話本文や薬剤自由文が複製されない。
        audit_row = db.execute(
            "SELECT after_json FROM audit_events WHERE kind='pharmacy.transcript.claim_resolution' AND entity_id=?",
            (r1["resolution_id"],),
        ).fetchone()
        assert "合成薬AA" not in audit_row["after_json"]
        assert "昨夜飲んだ" not in audit_row["after_json"]

        # 片方を撤回すると、残った片方だけを事実表示せず非表示・保留とする。
        orig = dict(db.execute("SELECT * FROM pharmacy_hearing_facts WHERE fact_id=?", (f_family,)).fetchone())
        w_key = hashlib.sha256(f"withdraw-{f_family}".encode()).hexdigest()
        with homecare_store.transaction(db):
            db.execute(
                "INSERT INTO pharmacy_hearing_facts("
                "patient_id,visit_id,visit_date,visit_version,source_kind,source_id,source_version,field,"
                "start,end,source_digest,speaker,speaker_name,subject,subject_name,kind,certainty,"
                "observed_on,starts_on,ends_on,purposes,actor,created_at,supersedes,supplements,"
                "version,withdrawn,reason,identity_key"
                ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    orig["patient_id"], orig["visit_id"], orig["visit_date"], orig["visit_version"],
                    orig["source_kind"], orig["source_id"], orig["source_version"], orig["field"],
                    orig["start"], orig["end"], orig["source_digest"], orig["speaker"], orig["speaker_name"],
                    orig["subject"], orig["subject_name"], orig["kind"], orig["certainty"],
                    orig["observed_on"], orig["starts_on"], orig["ends_on"], orig["purposes"],
                    actor, time.time(), f_family, None, 2, 1, "誤引用のため撤回", w_key,
                ),
            )

        cmp_held = tc.compare_conflicting_claims(
            db, patient_id=patient, visit_id=visit["visit_id"], fact_ids=[f_patient, f_family],
            actor_context=actor_ctx, allowed=None,
        )
        assert cmp_held["comparison_state"] == "held"
        assert cmp_held["visible"] is False
        assert cmp_held["claims"] == []
        assert cmp_held["handoff_refs"]["inquiry_ref"] is None

        # 保留状態で same_event 等の確定判断は拒否される。
        with pytest.raises(homecare_store.Conflict, match="version_conflict"):
            with homecare_store.transaction(db):
                tc.record_claim_resolution_tx(
                    db, patient_id=patient, visit_id=visit["visit_id"], fact_ids=[f_patient, f_family],
                    decision="same_event", operation_id="op-va41-res-held-fail",
                    supersedes=r2["resolution_id"], expected_version=2,
                    actor=actor, actor_context=actor_ctx, allowed=None,
                )

        # 保留の記録も、最新の判断を引き継ぐ送信だけを受け付ける。
        assert cmp_held["latest_resolution"]["resolution_id"] == r2["resolution_id"]
        with pytest.raises(homecare_store.Conflict, match="version_conflict"):
            with homecare_store.transaction(db):
                tc.record_claim_resolution_tx(
                    db, patient_id=patient, visit_id=visit["visit_id"], fact_ids=[f_patient, f_family],
                    decision="deferred", operation_id="op-va41-res-hold-stale",
                    actor=actor, actor_context=actor_ctx, allowed=None,
                )
        with homecare_store.transaction(db):
            r3 = tc.record_claim_resolution_tx(
                db, patient_id=patient, visit_id=visit["visit_id"], fact_ids=[f_patient, f_family],
                decision="deferred", operation_id="op-va41-res-hold", supersedes=r2["resolution_id"],
                expected_version=2, actor=actor, actor_context=actor_ctx, allowed=None,
            )
        assert (r3["version"], r3["decision"]) == (3, "deferred")
    finally:
        db.close()


def test_va42_leftover_claim_prescription_separation_and_ambiguity(tmp_path):
    db = kit.connect(tmp_path / "homecare.db")
    try:
        actor, patient = kit.staff_and_patient(db)
        visit = homecare_visits.create(
            db, kit.REGISTRY,
            {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": DAY},
            actor=actor,
        )
        actor_ctx = {"staff_id": actor, "auth_method": "session"}

        # 訪問日時点の処方（同薬別規格 + 一包化）と、訪問日「後」の処方を作成する。
        rx_at_visit = _create_rx(
            db, actor, patient, "2026-12-01",
            [
                _line("合成薬AA 5mg", code="690000001", one_pack=True, rp_no=1),
                _line("合成薬AA 10mg", code="690000002", rp_no=2),
            ],
        )
        rx_future = _create_rx(
            db, actor, patient, NEXT_DAY,
            [_line("合成薬AA 5mg", code="690000001", rp_no=1)],
        )
        # 職員の現認残薬を1件保存（申告とは完全に分離されることを確認）。
        with homecare_store.transaction(db):
            residuals.write_tx(
                db, "residual.save",
                {"values": {"patient_id": patient, "visit_id": visit["visit_id"], "drug_name": "合成薬AA 5mg",
                            "code_system": "mhlw_medicine", "drug_code": "690000001", "quantity": 3, "unit": "錠", "storage": "居間ボックス"}},
                actor=actor,
            )

        body = "合成薬AAが古い袋に5包くらい余っています。家族が保管している分もあるかも。"
        aid = _seed_transcript(db, actor, patient, visit["visit_id"], body)
        fid = _save_fact(
            db, actor=actor, actor_ctx=actor_ctx, patient=patient, visit=visit["visit_id"],
            visit_version=visit["version"], audio_id=aid, body=body, speaker="family", speaker_name="長男",
        )

        link = tc.link_leftover_claim_to_prescription(
            db, patient_id=patient, visit_id=visit["visit_id"], fact_id=fid,
            storage_location="", actor_context=actor_ctx, allowed=None,
        )
        # 当時処方のみが含まれ、訪問日後の処方は含まれない。
        rx_ids_returned = [r["prescription_id"] for r in link["prescriptions_at_visit"]]
        assert rx_at_visit["prescription_id"] in rx_ids_returned
        assert rx_future["prescription_id"] not in rx_ids_returned

        assert link["target_status"] == "undetermined"
        for expected_reason in (
            "same_drug_different_strength",
            "one_pack",
            "pack_unit_unconvertible",
            "old_bag_or_reserve",
            "family_managed",
            "storage_unconfirmed",
        ):
            assert expected_reason in link["ambiguity_reasons"]

        # 包数からの逆算なし・残数/処方の自動変更なし・申告と職員現認の分離。
        assert link["pack_conversion_performed"] is False
        assert link["derived_tablets"] is None
        assert link["derived_days"] is None
        assert link["residual_modified"] is False
        assert link["prescription_modified"] is False
        assert link["speaker_claim"]["is_staff_verified"] is False
        assert link["staff_verified"]["derived_from_claim"] is False
        assert link["staff_verified"]["residual_items"][0]["quantity"] == 3
        assert link["carryover_ref"] is not None and link["carryover_ref"]["unconfirmed_storage"] is True

        # 残薬明細が申告によって書き換わっていないこと。
        qty_now = db.execute(
            "SELECT quantity FROM pharmacy_residual_items WHERE patient_id=? AND visit_id=?",
            (patient, visit["visit_id"]),
        ).fetchone()["quantity"]
        assert qty_now == 3

        # HTTPで許す引数名を使い、照合先を指定したときに全件検索へ戻らないことを確かめる。
        def lookup(**filters):
            return homecare_api.read(
                db, "pharmacy/transcript-leftover",
                {"patient": patient, "visit": visit["visit_id"], "fact": fid, **filters},
                registry=kit.REGISTRY, actor_context=actor_ctx,
            )

        another = _create_rx(db, actor, patient, "2026-12-03", [_line("合成薬AA 5mg")])
        selected = another["prescription_id"]
        before = db.total_changes
        assert {r["prescription_id"] for r in lookup()["prescriptions_at_visit"]} == {selected, rx_at_visit["prescription_id"]}
        for params in ({"prescription_id": str(selected)}, {"prescription": selected}):
            assert [r["prescription_id"] for r in lookup(**params)["prescriptions_at_visit"]] == [selected]
        with pytest.raises(ValueError, match="bad_request"):
            lookup(prescription_id="invalid")
        with pytest.raises(ValueError, match="invalid_fields"):
            lookup(prescription_id=selected, prescription=rx_at_visit["prescription_id"])
        with pytest.raises(ValueError, match="invalid_fields"):
            lookup(prescription_id=rx_future["prescription_id"])
        assert db.total_changes == before

        # 訪問日より後の処方を明示指定すると拒否される。
        with pytest.raises(ValueError, match="invalid_fields"):
            tc.link_leftover_claim_to_prescription(
                db, patient_id=patient, visit_id=visit["visit_id"], fact_id=fid,
                prescription_id=rx_future["prescription_id"], actor_context=actor_ctx, allowed=None,
            )
    finally:
        db.close()


def test_va42_selected_claim_requires_same_visit_and_matching_drug(tmp_path):
    db = kit.connect(tmp_path / "homecare.db")
    try:
        actor, patient = kit.staff_and_patient(db)
        ctx = {"staff_id": actor, "auth_method": "session"}
        morning, evening = [
            homecare_visits.create(
                db, kit.REGISTRY, {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit",
                                   "visit_date": DAY, "start_time": start}, actor=actor,
            ) for start in ("09:00", "16:00")
        ]
        first = _create_rx(db, actor, patient, "2026-12-01", [_line("合成薬AA 5mg")])
        other = _create_rx(db, actor, patient, "2026-12-02", [_line("合成薬ZZ 5mg", code="690000007")])
        body = "合成薬AA 5mg が残っています。"
        visit = morning["visit_id"]
        aid = _seed_transcript(db, actor, patient, visit, body)
        fid = _save_fact(db, actor=actor, actor_ctx=ctx, patient=patient, visit=visit, visit_version=morning["version"],
                         audio_id=aid, body=body)
        route = "pharmacy/transcript-leftover"

        def read(**params):
            query = urlencode({"patient": patient, "visit": visit, "fact": fid, **params})
            return homecare_api.read(db, route, local_chat_homecare._read_params(route, query),
                                     registry=kit.REGISTRY, actor_context=ctx)

        before = db.total_changes
        result = read(prescription_id=other["prescription_id"])
        assert result["target_status"] == "undetermined"
        assert "no_matching_prescription" in result["ambiguity_reasons"]
        assert not result["matched_lines"] and not result["prescriptions_at_visit"][0]["matched_lines"]
        selected = read(prescription_id=first["prescription_id"], fact_ids=fid)
        assert [line["prescription_id"] for line in selected["matched_lines"]] == [first["prescription_id"]]
        with pytest.raises(ValueError, match="not_found"):
            read(visit=evening["visit_id"])
        with pytest.raises(ValueError, match="invalid_fields"):
            read(fact_ids=f"{fid},{fid + 1}")
        for extra in ("prescription", "storage_location"):
            with pytest.raises(ValueError, match="bad_arguments"):
                read(**{extra: "1"})
        assert db.total_changes == before
    finally:
        db.close()


@pytest.mark.parametrize("kind", ["one_pack", "separate", "crush"])
def test_only_a_one_pack_group_marks_a_leftover_drug_as_one_pack(tmp_path, kind):
    db = kit.connect(tmp_path / "homecare.db")
    try:
        actor, patient = kit.staff_and_patient(db)
        visit = homecare_visits.create(
            db, kit.REGISTRY,
            {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": DAY},
            actor=actor,
        )
        actor_ctx = {"staff_id": actor, "auth_method": "session"}
        _create_rx(
            db, actor, patient, "2026-12-01", [_line("合成薬AA 5mg")],
            prep_groups=[{"group_no": 1, "kind": kind, "positions": [1]}],
        )
        body = "合成薬AAが3錠余っています。"
        aid = _seed_transcript(db, actor, patient, visit["visit_id"], body)
        fid = _save_fact(
            db, actor=actor, actor_ctx=actor_ctx, patient=patient, visit=visit["visit_id"],
            visit_version=visit["version"], audio_id=aid, body=body, speaker="patient", speaker_name="",
        )
        link = tc.link_leftover_claim_to_prescription(
            db, patient_id=patient, visit_id=visit["visit_id"], fact_id=fid,
            storage_location="", actor_context=actor_ctx, allowed=None,
        )
        (line,) = link["prescriptions_at_visit"][0]["matched_lines"]
        assert line["one_pack"] is (kind == "one_pack")
        assert ("one_pack" in link["ambiguity_reasons"]) is (kind == "one_pack")
    finally:
        db.close()


@pytest.mark.parametrize("text,minutes", [
    ("夜間10時", 22 * 60), ("夜の10時半頃", 22 * 60 + 30), ("夜10時半錠", 22 * 60), ("深夜11時20分", 23 * 60 + 20), ("午後8時", 20 * 60),
    ("夜間22:30", 22 * 60 + 30), ("夜間12時", 0), ("夜間2時", 2 * 60), ("朝7時", 7 * 60), ("10時", 10 * 60),
    ("夜間7時", 9999), ("夜6時", 9999),
])
def test_a_night_prefix_decides_the_place_in_the_timeline(text, minutes):
    assert tc._parse_event_clock_minutes(text, "approximate") == minutes


def _clock_order(*events):
    """``時刻`` か ``(日付, 時刻)`` を、時系列と同じキーで並べる。"""
    rows = [event if isinstance(event, tuple) else (DAY, event) for event in events]
    keys = tc._night_order([(day, tc._parse_event_clock_minutes(text, "approximate")) for day, text in rows])
    return [event for _key, _n, event in sorted(zip(keys, range(len(events)), events))]


def test_the_small_hours_follow_the_evening_of_the_same_night():
    assert _clock_order("午前2時", "23時", "0時", "5時半", "22:30", "夜間12時") == [
        "22:30", "23時", "0時", "夜間12時", "午前2時", "5時半"]
    # 朝・昼・夕の順と、時刻が決められない出来事の位置は変わらない。
    assert _clock_order("いつか", "午前2時", "23時", "14時", "朝7時", "6時", "26時") == [
        "6時", "朝7時", "14時", "23時", "午前2時", "26時", "いつか"]
    # 晩の出来事が無い日は、使った後に朝・昼と確かめた順のまま。
    assert _clock_order("昼12時", "朝7時", "午前2時", "午後5時") == ["午前2時", "朝7時", "昼12時", "午後5時"]
    # 翌日の日付で記録した未明は、前の晩の直後に並ぶ。翌日の晩の後ろへは動かさない。
    evening, small, morning, next_evening = (
        ("2026-12-01", "23時"), ("2026-12-02", "2時"), ("2026-12-02", "朝7時"), ("2026-12-02", "22時"))
    assert _clock_order(next_evening, morning, small, evening) == [evening, small, morning, next_evening]


def test_va43_night_usage_only_counts_the_visit_that_supplied_each_fact(tmp_path):
    db = kit.connect(tmp_path / "homecare.db")
    try:
        actor, patient = kit.staff_and_patient(db)
        ctx = {"staff_id": actor, "auth_method": "session"}
        facts = []
        for start in ("09:00", "16:00"):
            visit = homecare_visits.create(
                db, kit.REGISTRY, {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit",
                                   "visit_date": DAY, "start_time": start}, actor=actor,
            )
            body = "夜中に合成薬BBを使いました。"
            aid = _seed_transcript(db, actor, patient, visit["visit_id"], body)
            fid = _save_fact(db, actor=actor, actor_ctx=ctx, patient=patient, visit=visit["visit_id"],
                             visit_version=visit["version"], audio_id=aid, body=body)
            facts.append((visit["visit_id"], fid))
        (morning, first), (evening, second) = facts

        def read():
            route = "pharmacy/transcript-night-prn"
            query = urlencode({"patient": patient, "visit": morning, "fact_ids": f"{second},{first}"})
            return homecare_api.read(db, route, local_chat_homecare._read_params(route, query),
                                     registry=kit.REGISTRY, actor_context=ctx)

        def save(fact, op, event_key="event"):
            data = {"actor": actor, "patient": patient, "visit": morning, "fact_id": fact, "operation_id": op,
                    "category": "usage_report", "link_state": "linked", "event_key": event_key, "expected_link_id": None}
            return homecare_api.write(db, "pharmacy/transcript-night-link.save", data, registry=kit.REGISTRY,
                                      allowed=None, actor_context={"resident": True, **ctx})["record"]

        before = db.total_changes
        with pytest.raises(ValueError, match="not_found"):
            save(second, "op-wrong-visit-001")
        assert db.total_changes == before
        saved = save(first, "op-same-visit-001")
        assert save(first, "op-same-visit-001") == {**saved, "idempotent": True}
        # 修正前の関連付けが残っていても、表示・集計・再送から除く。履歴は削除しない。
        with homecare_store.transaction(db):
            db.execute(
                "INSERT INTO pharmacy_transcript_night_links("
                "patient_id,visit_id,fact_id,category,link_state,event_key,operation_id,actor,created_at) "
                "VALUES(?,?,?,'usage_report','linked','another','op-old-visit-001',?,?)",
                (patient, morning, second, actor, time.time()),
            )
        before = db.total_changes
        with pytest.raises(ValueError, match="not_found"):
            save(second, "op-old-visit-001", "another")
        result = read()
        assert [row["fact_id"] for row in result["timeline"]] == [first]
        assert result["unavailable"] == [{"fact_id": second, "reason": "not_found"}]
        assert result["usage_summary"]["reported_usage_count"] == 1
        assert db.total_changes == before
        claims = tc.compare_conflicting_claims(
            db, patient_id=patient, visit_id=morning, fact_ids=[first, second], actor_context=ctx, allowed=None
        )
        assert [row["visit_id"] for row in claims["claims"]] == [morning, evening]
    finally:
        db.close()


def test_va43_night_prn_timeline_repost_exclusion_and_no_auto_judgment(tmp_path):
    db = kit.connect(tmp_path / "homecare.db")
    try:
        actor, patient = kit.staff_and_patient(db)
        visit = homecare_visits.create(
            db, kit.REGISTRY,
            {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": DAY},
            actor=actor,
        )
        actor_ctx = {"staff_id": actor, "auth_method": "session"}
        _create_rx(
            db, actor, patient, "2026-12-01",
            [_line("合成頓用BB 5mg", code="690000010", usage="不眠時1回1錠", line_kind="prn", times=10, rp_no=1)],
        )

        body = (
            "枕元に頓用を準備しておいた。"
            "午前2時頃に不眠で合成頓用BBを1錠飲んだ。"
            "家族からも午前2時に飲んだと同じ話があった。"
            "明け方にも飲んだかもしれないが同じ回か不明。"
            "1回目の後は30分で入眠した。"
            "別の夜は効きが弱く朝まで眠れなかった。"
        )
        aid = _seed_transcript(db, actor, patient, visit["visit_id"], body)
        sentences = [s + "。" for s in body.split("。") if s]
        spans = []
        pos = 0
        for s in sentences:
            spans.append((pos, pos + len(s)))
            pos += len(s)

        fids = [
            _save_fact(
                db, actor=actor, actor_ctx=actor_ctx, patient=patient, visit=visit["visit_id"],
                visit_version=visit["version"], audio_id=aid, body=body, start=a, end=b,
                speaker="family" if i == 2 else "patient",
                certainty="reported" if i == 2 else "direct",
            )
            for i, (a, b) in enumerate(spans)
        ]

        with homecare_store.transaction(db):
            tc.record_night_link_tx(
                db, patient_id=patient, visit_id=visit["visit_id"], fact_id=fids[0],
                category="preparation", link_state="linked", event_key="night-1",
                drug_name="合成頓用BB", event_time_text="22:00", time_certainty="exact",
                expected_link_id=None, operation_id="op-va43-prep-001", actor=actor, actor_context=actor_ctx, allowed=None,
            )
            l_use = tc.record_night_link_tx(
                db, patient_id=patient, visit_id=visit["visit_id"], fact_id=fids[1],
                category="usage_report", link_state="linked", event_key="night-1",
                drug_name="合成頓用BB", event_time_text="02:00頃", time_certainty="approximate",
                expected_link_id=None, operation_id="op-va43-use-001", actor=actor, actor_context=actor_ctx, allowed=None,
            )
            # 同一 operation_id の再送は冪等。
            l_use_dup = tc.record_night_link_tx(
                db, patient_id=patient, visit_id=visit["visit_id"], fact_id=fids[1],
                category="usage_report", link_state="linked", event_key="night-1",
                drug_name="合成頓用BB", event_time_text="02:00頃", time_certainty="approximate",
                expected_link_id=None, operation_id="op-va43-use-001", actor=actor, actor_context=actor_ctx, allowed=None,
            )
            # 家族の再掲は link_state='repost' -> 実使用回数へ加算しない。
            tc.record_night_link_tx(
                db, patient_id=patient, visit_id=visit["visit_id"], fact_id=fids[2],
                category="usage_report", link_state="repost", event_key="night-1",
                drug_name="合成頓用BB", event_time_text="02:00頃", time_certainty="approximate",
                expected_link_id=None, operation_id="op-va43-repost-001", actor=actor, actor_context=actor_ctx, allowed=None,
            )
            # 同一回か不明な報告は link_state='deferred' -> 実使用回数へ加算しない。
            tc.record_night_link_tx(
                db, patient_id=patient, visit_id=visit["visit_id"], fact_id=fids[3],
                category="usage_report", link_state="deferred", event_key="",
                drug_name="合成頓用BB", event_time_text="", time_certainty="unknown",
                hold_reason="午前2時と同一回か不明のため保留",
                expected_link_id=None, operation_id="op-va43-defer-001", actor=actor, actor_context=actor_ctx, allowed=None,
            )
            # 複数回の評価を個別に記録（1つにまとめない）。
            tc.record_night_link_tx(
                db, patient_id=patient, visit_id=visit["visit_id"], fact_id=fids[4],
                category="evaluation", link_state="linked", event_key="night-1",
                drug_name="合成頓用BB", event_time_text="02:30", time_certainty="approximate",
                expected_link_id=None, operation_id="op-va43-eval-001", actor=actor, actor_context=actor_ctx, allowed=None,
            )
            tc.record_night_link_tx(
                db, patient_id=patient, visit_id=visit["visit_id"], fact_id=fids[5],
                category="evaluation", link_state="linked", event_key="night-2",
                drug_name="合成頓用BB", event_time_text="06:00", time_certainty="approximate",
                expected_link_id=None, operation_id="op-va43-eval-002", actor=actor, actor_context=actor_ctx, allowed=None,
            )

        assert l_use_dup["idempotent"] is True and l_use_dup["link_id"] == l_use["link_id"]

        # 2つの画面が同じ版から保存したとき、後の送信は先の記録を上書きしない。
        def relink(fact_id, expected_link_id, operation_id, **values):
            body = {"actor": actor, "patient": patient, "visit": visit["visit_id"], "fact_id": fact_id,
                    "category": "usage_report", "link_state": "deferred", "operation_id": operation_id, **values}
            if expected_link_id != "missing":
                body["expected_link_id"] = expected_link_id
            return homecare_api.write(db, "pharmacy/transcript-night-link.save", body, registry=kit.REGISTRY,
                                      allowed=None, actor_context={"resident": True, **actor_ctx})["record"]

        def link_count():
            return db.execute("SELECT count(*) FROM pharmacy_transcript_night_links").fetchone()[0]

        count = link_count()
        for stale in (None, l_use["link_id"] + 1):
            with pytest.raises(homecare_store.Conflict, match="version_conflict"):
                relink(fids[1], stale, "op-va43-stale-001")
        for bad in ("missing", 0, True, "1"):
            with pytest.raises(ValueError):
                relink(fids[1], bad, "op-va43-stale-001")
        assert link_count() == count
        restored = dict(category="usage_report", link_state="linked", event_key="night-1", drug_name="合成頓用BB",
                        event_time_text="02:00頃", time_certainty="approximate")
        newer = relink(fids[1], l_use["link_id"], "op-va43-newer-001", **restored)
        assert newer["link_id"] > l_use["link_id"] and link_count() == count + 1

        tl = tc.reconcile_night_prn_timeline(
            db, patient_id=patient, visit_id=visit["visit_id"], fact_ids=fids,
            actor_context=actor_ctx, allowed=None,
        )
        # 22時の準備の後ろに2時台の使用と評価が並ぶ。6時以降の位置と、表示する時刻は変わらない。
        assert [item["event_time_text"] for item in tl["timeline"]] == ["06:00", "22:00", "02:00頃", "02:00頃", "02:30", ""]
        # 再掲・保留は実使用回数に加算されず 1 回のみ。
        assert tl["usage_summary"]["reported_usage_count"] == 1
        assert tl["usage_summary"]["repost_count"] == 1
        assert tl["usage_summary"]["deferred_count"] == 1
        assert tl["usage_summary"]["repost_excluded_from_count"] is True
        assert tl["usage_summary"]["deferred_excluded_from_count"] is True

        # 複数回の反応は個別に 2 件保持され、1つにまとめない。
        assert tl["evaluations_merged"] is False
        assert len(tl["evaluations"]) == 2
        assert {ev["event_key"] for ev in tl["evaluations"]} == {"night-1", "night-2"}

        # 実施・因果・投与可否・次回量・緊急性の自動判定と緊急連絡利用は禁止。
        assert all(v is None for v in tl["auto_judgments"].values())
        assert tl["emergency_contact_triggered"] is False
        assert tl["post_recording_emergency_use_allowed"] is False

        # 監査に会話本文・薬剤自由文が含まれない。
        for row in db.execute("SELECT after_json FROM audit_events WHERE kind='pharmacy.transcript.night_link'"):
            assert "合成頓用BB" not in row["after_json"]
            assert "入眠" not in row["after_json"]
    finally:
        db.close()


def test_auth_and_scope_fail_closed(tmp_path):
    db = kit.connect(tmp_path / "homecare.db")
    try:
        actor, patient = kit.staff_and_patient(db)
        visit = homecare_visits.create(
            db, kit.REGISTRY,
            {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": DAY},
            actor=actor,
        )
        body = "合成の発言です。"
        aid = _seed_transcript(db, actor, patient, visit["visit_id"], body)

        with pytest.raises(ValueError, match="auth_required"):
            tc.prepare_transcript_usage_context(
                db, patient_id=patient, visit_id=visit["visit_id"], audio_id=aid, transcript_version=1,
                segment_n=0, selections=[{"start": 0, "end": 4}], actor_context={}, allowed=None,
            )

        with pytest.raises(ValueError, match="project_not_allowed"):
            tc.prepare_transcript_usage_context(
                db, patient_id=patient, visit_id=visit["visit_id"], audio_id=aid, transcript_version=1,
                segment_n=0, selections=[{"start": 0, "end": 4}],
                actor_context={"staff_id": actor, "auth_method": "session"}, allowed=set(),
            )
    finally:
        db.close()

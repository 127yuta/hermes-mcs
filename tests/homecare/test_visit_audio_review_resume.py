"""VA33 (#1692): 「今日」・訪問予定からの確認再開集約と確認状態保存の検証。

完全合成データのみを使用し、一括バッチSQL（N+1禁止）・閲覧許可範囲外除外・初期自分担当絞り込み・
同日再訪/複数区間/日跨ぎ/確定済み訪問の区別・楽観ロック・確定済み記録非変更・本文/氏名非漏洩を検証する。
"""
from __future__ import annotations

import base64
from datetime import datetime
import json
import time

import pytest

import homecare_api
import homecare_audio as audio
import homecare_audio_retention as retention
import homecare_catalog
import homecare_links as links
import homecare_records as records
import homecare_transcript_projections as projections
import homecare_transcription
import homecare_visits as visits
from homecare_store import Conflict, transaction

REGISTRY = homecare_catalog.registry(["pharmacy"])
TAG = "f" * 32


@pytest.fixture(autouse=True)
def transcription_ready(monkeypatch):
    monkeypatch.setattr(homecare_transcription, "ready", lambda db, **kwargs: True)


def _session(actor):
    return {"staff_id": actor, "resident": True, "auth_method": "session", "session_tag": TAG}


def _set_flag(db, key, value, actor):
    raw = "true" if value else "false"
    if db.execute("SELECT 1 FROM homecare_settings WHERE key=?", (key,)).fetchone():
        db.execute(
            "UPDATE homecare_settings SET value_json=?,version=version+1,updated_by=?,updated_at=? WHERE key=?",
            (raw, actor, time.time(), key),
        )
    else:
        db.execute(
            "INSERT INTO homecare_settings(key,module,value_json,updated_by,updated_at,created_at) "
            "VALUES(?,'core',?,?,1,1)",
            (key, raw, actor),
        )


def _new_visit(db, actor, patient, *, staff_id=None, start_time="09:00", status="planned", visit_date=None):
    return visits.create(
        db,
        REGISTRY,
        {
            "patient_id": patient,
            "staff_id": actor if staff_id is None else staff_id,
            "kind": "pharmacy.home_visit",
            "visit_date": visit_date or visits.site_today(),
            "start_time": start_time,
            "status": status,
        },
        actor=actor,
    )["visit_id"]


def _add_recording(
    db,
    actor,
    visit_id,
    *,
    transcript_state="ready",
    statements=((0, 16000, "合成の秘密本文テキスト"),),
    stop=True,
    gap=False,
    now=None,
):
    now = time.time() if now is None else now
    ctx = _session(actor)
    shown = audio.status(db, visit_id, actor_context=ctx, now=now)
    with transaction(db):
        seg = audio.start_tx(
            db, visit_id, actor=actor, actor_context=ctx,
            expected_version=shown["visit_version"], consent_id=shown["consent_id"], now=now,
        )
        audio.piece_tx(
            db, visit_id, seg["audio_id"], 0, base64.b64encode(b"\x04" * 32000).decode(),
            actor=actor, actor_context=ctx, now=now + 1,
        )
        if stop:
            audio.stop_tx(
                db, visit_id, seg["audio_id"], 0, actor=actor, actor_context=ctx,
                reason="interrupted" if gap else "stopped", now=now + 2,
            )
    audio_id = seg["audio_id"]
    if transcript_state is not None:
        seg_count = len(statements) if transcript_state == "ready" else 0
        db.execute(
            "INSERT INTO visit_transcripts(audio_id,audio_version,model_digest,state,segment_count,created_at,updated_at) "
            "VALUES(?,1,?,?,?,?,?)",
            (audio_id, "0" * 64, transcript_state, seg_count, now + 3, now + 3),
        )
        if transcript_state == "ready" and statements:
            db.executemany(
                "INSERT INTO visit_transcript_segments(audio_id,n,start_sample,end_sample,text) VALUES(?,?,?,?,?)",
                [(audio_id, n, start, end, text) for n, (start, end, text) in enumerate(statements)],
            )
    return audio_id


@pytest.fixture
def world(db):
    staff_a = records.create(
        db, "staff", {"name": "合成 担当A", "qualifications": ["pharmacy.pharmacist"]},
        actor=None, registry=REGISTRY,
    )["staff_id"]
    staff_b = records.create(
        db, "staff", {"name": "合成 担当B", "qualifications": ["pharmacy.pharmacist"]},
        actor=staff_a, registry=REGISTRY,
    )["staff_id"]
    pat_in = records.create(
        db, "patient", {"name": "合成 範囲内花子", "phone": "0"}, actor=staff_a, registry=REGISTRY,
    )["patient_id"]
    pat_out = records.create(
        db, "patient", {"name": "合成 範囲外太郎", "phone": "0"}, actor=staff_a, registry=REGISTRY,
    )["patient_id"]
    links.link(db, pat_in, 31, actor=staff_a)
    links.link(db, pat_out, 32, actor=staff_a)
    _set_flag(db, audio.ENABLED_KEY, True, staff_a)
    for pid in (pat_in, pat_out):
        homecare_api.write(
            db,
            "audio-consent.record",
            {
                "actor": staff_a,
                "patient": pid,
                "expected_version": 0,
                "values": {"explained_on": visits.site_today(), "recipient": "self", "recording": "agreed"},
            },
            registry=REGISTRY,
            allowed=None,
        )
    return db, staff_a, staff_b, pat_in, pat_out


def test_review_summary_scope_staff_filter_distinctions_and_no_leak(world):
    db, staff_a, staff_b, pat_in, pat_out = world
    today = visits.site_today()
    base_ts = datetime.fromisoformat(f"{today}T10:00:00+09:00").timestamp()

    # 同日再訪（pat_in の1回目・2回目）+ 複数区間 + 欠けあり
    v1 = _new_visit(db, staff_a, pat_in, staff_id=staff_a, start_time="09:00")
    v2 = _new_visit(db, staff_a, pat_in, staff_id=staff_a, start_time="15:00")
    # 別担当の訪問（include_all_staff=False では除外、True で表示）
    v_other_staff = _new_visit(db, staff_a, pat_in, staff_id=staff_b, start_time="11:00")
    # 範囲外患者の訪問（件数にも含めない）
    v_out = _new_visit(db, staff_a, pat_out, staff_id=staff_a, start_time="13:00")

    # v1: 2区間（1区間目は ready_unreviewed + 印あり、2区間目は failed + gap）+ 記録確定済み
    a1_1 = _add_recording(db, staff_a, v1, transcript_state="ready", now=base_ts)
    with transaction(db):
        mark1 = projections.add_mark_tx(
            db, visit_id=v1, patient_id=pat_in, audio_id=a1_1,
            sample_offset=8000, operation_id="mark-rev-0001", label="確認印",
            actor=staff_a, actor_context=_session(staff_a), now=base_ts + 5,
        )
    _add_recording(db, staff_a, v1, transcript_state="failed", gap=True, now=base_ts + 10)
    with transaction(db):
        retention.mark_confirmed_tx(db, v1, base_ts + 20)

    # v2: 日跨ぎ（23:59 -> 翌日 00:01）+ 処理中
    midnight_ts = datetime.fromisoformat(f"{today}T23:59:59+09:00").timestamp()
    _add_recording(db, staff_a, v2, transcript_state="queued", now=midnight_ts)

    # v_other_staff: staff_b が録音して ready
    _add_recording(db, staff_b, v_other_staff, transcript_state="ready", now=base_ts + 30)

    # v_out: 範囲外患者の録音（件数に入ってはならない）
    _add_recording(db, staff_a, v_out, transcript_state="ready", now=base_ts + 40)

    # デフォルトは自分担当のみ & 範囲内のみ（allowed={31}）
    summary_mine = projections.review_summary_for_visits(
        db, [v1, v2, v_other_staff, v_out], staff_id=staff_a, allowed={31}, now=base_ts + 50,
    )
    assert set(summary_mine["by_visit"].keys()) == {v1, v2}
    assert v_out not in summary_mine["by_visit"]
    assert v_other_staff not in summary_mine["by_visit"]
    assert summary_mine["counts"]["visits"] == 2
    assert summary_mine["counts"]["ready_unreviewed"] == 1
    assert summary_mine["counts"]["processing"] == 1
    assert summary_mine["counts"]["record_confirmed"] == 1

    s1 = summary_mine["by_visit"][v1]
    assert s1["recording_count"] == 2
    assert s1["multiple_recordings"] is True
    assert s1["same_day_revisit"] is True
    assert s1["ready_unreviewed"] is True
    assert s1["failed"] is True
    assert s1["has_gap"] is True
    assert s1["record_confirmed"] is True
    assert s1["mark_count"] == 1
    assert s1["resume_target"] == {
        "audio_id": a1_1, "transcript_version": 1, "last_segment_n": None, "last_mark_id": None,
        "review_version": 0,
    }

    s2 = summary_mine["by_visit"][v2]
    assert s2["crosses_midnight"] is True
    assert s2["processing"] is True
    assert s2["same_day_revisit"] is True
    assert s2["record_confirmed"] is False

    # include_all_staff=True では他担当分も含むが、範囲外患者 v_out は依然除外。
    summary_all = projections.review_summary_for_visits(
        db, [v1, v2, v_other_staff, v_out], staff_id=staff_a, allowed={31}, include_all_staff=True, now=base_ts + 50,
    )
    assert set(summary_all["by_visit"].keys()) == {v1, v2, v_other_staff}
    assert summary_all["by_visit"][v_other_staff]["assigned_to_self"] is False
    assert summary_all["counts"]["visits"] == 3

    # 本文・患者氏名・storage_key が応答に一切含まれない。
    serialized = json.dumps(summary_all, ensure_ascii=False)
    assert "合成の秘密本文テキスト" not in serialized
    assert "合成 範囲内花子" not in serialized
    assert "合成 範囲外太郎" not in serialized
    assert "storage_key" not in serialized

    # mark1 を指定して確認再開位置を保存すると resume_target へ反映される。
    with transaction(db):
        projections.set_review_state_tx(
            db,
            staff_id=staff_a,
            patient_id=pat_in,
            visit_id=v1,
            audio_id=a1_1,
            transcript_version=1,
            state="deferred",
            last_segment_n=0,
            last_mark_id=mark1["mark_id"],
            expected_version=None,
            actor_context=_session(staff_a),
            allowed={31},
            now=base_ts + 60,
        )
    after_defer = projections.review_summary_for_visits(
        db, [v1], staff_id=staff_a, allowed={31}, now=base_ts + 70,
    )
    assert after_defer["by_visit"][v1]["deferred"] is True
    assert after_defer["by_visit"][v1]["ready_unreviewed"] is False
    assert after_defer["by_visit"][v1]["resume_target"] == {
        "audio_id": a1_1, "transcript_version": 1, "last_segment_n": 0, "last_mark_id": mark1["mark_id"],
        "review_version": 1,
    }


def test_review_summary_batch_sql_constant_query_count(world):
    db, staff_a, _staff_b, pat_in, _pat_out = world
    now = time.time()
    visit_ids = []
    for idx in range(15):
        vid = _new_visit(db, staff_a, pat_in, start_time=f"{8 + idx // 2:02d}:{(idx % 2) * 30:02d}")
        _add_recording(db, staff_a, vid, transcript_state="ready", now=now + idx)
        visit_ids.append(vid)

    def count_queries(ids):
        seen = []
        db.set_trace_callback(seen.append)
        try:
            res = projections.review_summary_for_visits(
                db, ids, staff_id=staff_a, allowed={31}, now=now + 100,
            )
        finally:
            db.set_trace_callback(None)
        return res, len(seen)

    res_1, q_1 = count_queries(visit_ids[:1])
    res_15, q_15 = count_queries(visit_ids)
    assert len(res_1["items"]) == 1
    assert len(res_15["items"]) == 15
    assert q_15 == q_1


def test_set_review_state_optimistic_lock_isolation_and_confirmed_visit_unchanged(world):
    db, staff_a, staff_b, pat_in, pat_out = world
    now = time.time()
    visit_id = _new_visit(db, staff_a, pat_in)
    audio_id = _add_recording(
        db, staff_a, visit_id, transcript_state="ready",
        statements=((0, 16000, "合成の会話1"), (16000, 32000, "合成の会話2")),
        now=now,
    )
    with transaction(db):
        retention.mark_confirmed_tx(db, visit_id, now + 10)

    visit_before = dict(db.execute("SELECT * FROM visits WHERE visit_id=?", (visit_id,)).fetchone())
    audio_before = dict(db.execute("SELECT * FROM visit_audio WHERE audio_id=?", (audio_id,)).fetchone())

    # 初回作成 (version=1)
    with transaction(db):
        rev1 = projections.set_review_state_tx(
            db,
            staff_id=staff_a,
            patient_id=pat_in,
            visit_id=visit_id,
            audio_id=audio_id,
            transcript_version=1,
            state="deferred",
            last_segment_n=1,
            expected_version=0,
            actor_context=_session(staff_a),
            allowed={31},
            now=now + 20,
        )
    assert rev1["version"] == 1
    assert rev1["state"] == "deferred"
    assert rev1["last_segment_n"] == 1

    # 楽観ロック不一致は拒否
    with pytest.raises(Conflict, match="version_conflict"):
        with transaction(db):
            projections.set_review_state_tx(
                db,
                staff_id=staff_a,
                patient_id=pat_in,
                visit_id=visit_id,
                audio_id=audio_id,
                transcript_version=1,
                state="reviewed",
                expected_version=None,
                actor_context=_session(staff_a),
                allowed={31},
                now=now + 25,
            )

    # 正しい版で reviewed へ更新 (version=2)
    with transaction(db):
        rev2 = projections.set_review_state_tx(
            db,
            staff_id=staff_a,
            patient_id=pat_in,
            visit_id=visit_id,
            audio_id=audio_id,
            transcript_version=1,
            state="reviewed",
            last_segment_n=1,
            expected_version=1,
            actor_context=_session(staff_a),
            allowed={31},
            now=now + 30,
        )
    assert rev2["version"] == 2
    assert rev2["state"] == "reviewed"

    # 別職員 staff_b の状態は独立（未確認のまま）かつ unused へ設定可能。
    summary_b = projections.review_summary_for_visits(
        db, [visit_id], staff_id=staff_b, allowed={31}, include_all_staff=True, now=now + 35,
    )
    assert summary_b["by_visit"][visit_id]["ready_unreviewed"] is True
    with transaction(db):
        rev_b = projections.set_review_state_tx(
            db,
            staff_id=staff_b,
            patient_id=pat_in,
            visit_id=visit_id,
            audio_id=audio_id,
            transcript_version=1,
            state="unused",
            expected_version=None,
            actor_context=_session(staff_b),
            allowed={31},
            now=now + 40,
        )
    assert rev_b["state"] == "unused"
    summary_b_after = projections.review_summary_for_visits(
        db, [visit_id], staff_id=staff_b, allowed={31}, include_all_staff=True, now=now + 45,
    )
    assert summary_b_after["by_visit"][visit_id]["unused"] is True
    assert summary_b_after["by_visit"][visit_id]["resume_target"] is None

    # 範囲外・別職員セッション・文字版不一致・存在しない segment_n は拒否。
    with pytest.raises(ValueError, match="project_not_allowed"):
        with transaction(db):
            projections.set_review_state_tx(
                db, staff_id=staff_a, patient_id=pat_in, visit_id=visit_id, audio_id=audio_id,
                transcript_version=1, state="reviewed", expected_version=2,
                actor_context=_session(staff_a), allowed={32}, now=now + 50,
            )
    with pytest.raises(ValueError, match="auth_required"):
        with transaction(db):
            projections.set_review_state_tx(
                db, staff_id=staff_a, patient_id=pat_in, visit_id=visit_id, audio_id=audio_id,
                transcript_version=1, state="reviewed", expected_version=2,
                actor_context=_session(staff_b), allowed={31}, now=now + 50,
            )
    with pytest.raises(ValueError, match="not_found"):
        with transaction(db):
            projections.set_review_state_tx(
                db, staff_id=staff_a, patient_id=pat_in, visit_id=visit_id, audio_id=audio_id,
                transcript_version=9, state="reviewed", expected_version=None,
                actor_context=_session(staff_a), allowed={31}, now=now + 50,
            )
    with pytest.raises(records.InvalidFields):
        with transaction(db):
            projections.set_review_state_tx(
                db, staff_id=staff_a, patient_id=pat_in, visit_id=visit_id, audio_id=audio_id,
                transcript_version=1, state="reviewed", last_segment_n=99, expected_version=2,
                actor_context=_session(staff_a), allowed={31}, now=now + 50,
            )

    # 確定済み訪問記録や録音本体の状態は一切変更されていない。
    visit_after = dict(db.execute("SELECT * FROM visits WHERE visit_id=?", (visit_id,)).fetchone())
    audio_after = dict(db.execute("SELECT * FROM visit_audio WHERE audio_id=?", (audio_id,)).fetchone())
    assert visit_after == visit_before
    assert audio_after == audio_before


def test_review_summary_hides_marks_of_a_cancelled_visit(world):
    db, staff_a, _staff_b, pat_in, _pat_out = world
    base_ts = time.time() - 100
    visit = _new_visit(db, staff_a, pat_in, staff_id=staff_a, start_time="09:00")
    audio_id = _add_recording(db, staff_a, visit, transcript_state="ready", now=base_ts)
    with transaction(db):
        projections.add_mark_tx(
            db, visit_id=visit, patient_id=pat_in, audio_id=audio_id, sample_offset=8000,
            operation_id="mark-cancel-01", label="確認印", actor=staff_a, actor_context=_session(staff_a),
            now=base_ts + 5,
        )
    db.execute("UPDATE visits SET status='cancelled' WHERE visit_id=?", (visit,))
    summary = projections.review_summary_for_visits(db, [visit], staff_id=staff_a, allowed={31}, now=base_ts + 10)
    assert summary["by_visit"][visit]["mark_count"] == 0


@pytest.mark.parametrize("extra", [{"staff": "999999"}, {"visit_ids": "1"}, {"include_all_staff": "1"}])
def test_review_summary_route_refuses_arguments_it_would_ignore(world, extra):
    db, staff_a, _staff_b, pat_in, _pat_out = world
    visit = _new_visit(db, staff_a, pat_in, staff_id=staff_a, start_time="09:00")
    query = {"visits": str(visit)}

    def read(params):
        return homecare_api.read(db, "transcript-review-summary", params, registry=REGISTRY, allowed={31},
                                 actor_context=_session(staff_a))

    assert read({**query, "staff": str(staff_a)})["staff_id"] == staff_a
    with pytest.raises(ValueError):
        read({**query, **extra})


@pytest.mark.parametrize("gone", ["cancelled", "purged"])
def test_review_summary_drops_the_last_mark_of_a_recording_that_is_gone(world, gone):
    db, staff_a, _staff_b, pat_in, _pat_out = world
    base_ts = time.time() - 100
    visit = _new_visit(db, staff_a, pat_in, staff_id=staff_a, start_time="09:00")
    audio_id = _add_recording(db, staff_a, visit, transcript_state="ready", now=base_ts)
    with transaction(db):
        mark = projections.add_mark_tx(
            db, visit_id=visit, patient_id=pat_in, audio_id=audio_id, sample_offset=8000,
            operation_id="mark-gone-001", label="確認印", actor=staff_a, actor_context=_session(staff_a),
            now=base_ts + 5,
        )
    with transaction(db):
        projections.set_review_state_tx(
            db, staff_id=staff_a, patient_id=pat_in, visit_id=visit, audio_id=audio_id, transcript_version=1,
            state="deferred", last_segment_n=0, last_mark_id=mark["mark_id"], expected_version=None,
            actor_context=_session(staff_a), allowed={31}, now=base_ts + 6,
        )

    def summary():
        return projections.review_summary_for_visits(
            db, [visit], staff_id=staff_a, allowed={31}, now=base_ts + 10)["by_visit"][visit]

    assert (summary()["mark_count"], summary()["resume_target"]["last_mark_id"]) == (1, mark["mark_id"])
    if gone == "cancelled":
        db.execute("UPDATE visits SET status='cancelled' WHERE visit_id=?", (visit,))
    else:
        db.execute("UPDATE visit_audio SET state='deleted',deleted_at=?,deleted_reason='expired',purged_at=? "
                   "WHERE audio_id=?", (base_ts + 7, base_ts + 8, audio_id))
    after = summary()
    assert after["mark_count"] == 0
    assert (after["resume_target"] or {}).get("last_mark_id") is None

"""訪問および会議の録音を横断して一覧・詳細照会する管理クエリサービス（職種中立・読取り専用）。

録音管理画面向けに、訪問（``visits``）と会議（``patient_meetings``）の録音を1つの一覧と詳細へ統合する。
起動スコープ（``allowed``）による患者境界の隔離、未サインイン時の文字本文非露出、復元保留（``restored``）時の
再生・話者表示・新規要約停止、および ``offsite_excluded`` の明示をすべてサーバー側で強制する。
このモジュールは読取り専用であり、監査ログへ会話本文や患者氏名を書き込むことは一切ない。
"""
from __future__ import annotations

import json
import time

import homecare_audio as audio
import homecare_audio_consent as consent
import homecare_audio_diarization_store as diarization
import homecare_inference_contract as inference_contract
import homecare_inference_runs as runs
import homecare_links as links
import homecare_settings as settings
import homecare_transcript_curation as curation
import homecare_transcript_projections as projections
import homecare_transcription as transcription
from homecare_records import InvalidFields
from homecare_store import in_values
from mcs_util import load_config_checked, positive

VALID_CONTEXTS = ("all", "visit", "meeting")
VALID_STATES = ("all", "active", "ready", "failed", "deleted")
MAX_LIST_LIMIT = 200
MAX_DETAIL_LIMIT = 100
_TRANSCRIPT_READY_STATES = frozenset({"ready", "silent", "offsite_excluded"})
_ACTIVE_JOB_STAGES = frozenset({"queued", "diarize", "asr", "align", "merge", "saving", "deferred"})
_SUMMARY_PREVIEW_LIMIT = 100


def _has_table(db, name: str) -> bool:
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,),
    ).fetchone() is not None


def _has_meeting_column(db) -> bool:
    return any(col["name"] == "meeting_id" for col in db.execute("PRAGMA table_info(visit_audio)"))


def _is_int(value) -> bool:
    return type(value) is int


def _effective_audio_state(row, now: float) -> tuple[str, bool, float | None, str | None]:
    """保存期限超過と無通信放置を反映した実効状態・欠け・削除日時・削除理由を返す。"""
    state = row["state"]
    has_gap = bool(row["has_gap"])
    deleted_at = row["deleted_at"]
    deleted_reason = row["deleted_reason"]
    if state != "deleted" and row["delete_after"] <= now:
        return "deleted", has_gap, row["delete_after"], "expired"
    if state == "recording" and not audio._live(row, now):
        return "interrupted", True, deleted_at, deleted_reason
    return state, has_gap, deleted_at, deleted_reason


def _effective_transcript_state(audio_state: str, transcript_state: str | None) -> str:
    if audio_state == "recording":
        return "recording"
    if transcript_state:
        return transcript_state
    return "unprocessed"


def _bucket_flags(audio_state: str, transcript_state: str, job_stage: str | None) -> dict[str, bool]:
    is_deleted = audio_state == "deleted"
    is_ready = transcript_state in _TRANSCRIPT_READY_STATES
    is_failed = (not is_deleted) and (transcript_state == "failed" or job_stage == "failed")
    is_active = (
        not is_deleted
        and not is_ready
        and not is_failed
        and (
            audio_state in ("recording", "sealed", "interrupted")
            or transcript_state in ("queued", "running", "unprocessed")
            or job_stage in _ACTIVE_JOB_STAGES
        )
    )
    return {
        "active": is_active,
        "ready": is_ready,
        "failed": is_failed,
        "deleted": is_deleted,
    }


def _discover_summary_purpose(db, registry, context_kind: str, target_id: int | None, patient_id: int):
    """registry.inferences から職種名をハードコードせずに該当するローカル要約用途を探索する。"""
    if registry is None or not positive(target_id):
        return None, None
    inferences = getattr(registry, "inferences", None) or {}
    if context_kind == "meeting":
        preferred = inferences.get("core.meeting_summary")
        if preferred is not None and getattr(preferred, "cloud_read", None) is None:
            try:
                if preferred.subject(db, {"id": target_id}) == patient_id:
                    return "core.meeting_summary", preferred
            except ValueError:
                pass
        for code, purpose in inferences.items():
            if code.endswith(".meeting_summary") and getattr(purpose, "cloud_read", None) is None:
                try:
                    if purpose.subject(db, {"id": target_id}) == patient_id:
                        return code, purpose
                except ValueError:
                    continue
        return None, None
    for code, purpose in inferences.items():
        if code == "core.meeting_summary" or code.endswith(".meeting_summary"):
            continue
        if getattr(purpose, "cloud_read", None) is not None:
            continue
        fields = getattr(purpose, "fields", None) or {}
        if "turns" not in fields:
            continue
        try:
            if purpose.subject(db, {"id": target_id}) == patient_id:
                return code, purpose
        except ValueError:
            continue
    return None, None


def _summary_preview_from_value(value) -> str:
    if not isinstance(value, dict):
        return ""
    fields = value.get("fields")
    if not isinstance(fields, list) or not fields:
        return ""
    parts = []
    for item in fields:
        if isinstance(item, dict) and isinstance(item.get("text"), str) and item["text"].strip():
            parts.append(item["text"].strip())
            if len(" / ".join(parts)) >= _SUMMARY_PREVIEW_LIMIT:
                break
    joined = " / ".join(parts)
    if len(joined) > _SUMMARY_PREVIEW_LIMIT:
        return joined[:_SUMMARY_PREVIEW_LIMIT - 1] + "…"
    return joined


def _collect_live_runs(inference_runs, *, caller_staff_id: int | None, signed_in: bool):
    """メモリ上の実行中・完了直後ランを (patient_id, target_id, code) で索引化する。"""
    if inference_runs is None:
        return {}
    now_mono = time.monotonic()
    found = {}
    lock = getattr(inference_runs, "lock", None)
    jobs = getattr(inference_runs, "jobs", None)
    if not isinstance(jobs, dict):
        return {}
    if lock is not None:
        lock.acquire()
    try:
        for token, job in jobs.items():
            if job.state == "gone":
                continue
            if job.expires and job.expires <= now_mono:
                continue
            key = (job.patient, job.target, job.code)
            prev = found.get(key)
            if prev is not None and prev["started"] >= job.started:
                continue
            owner_ok = signed_in and caller_staff_id is not None and job.actor == caller_staff_id
            found[key] = {
                "token": token,
                "state": job.state,
                "started": job.started,
                "request": job.request,
                "completed": getattr(job, "completed", 0),
                "total": getattr(job, "total", 0),
                "revision": job.revision,
                "value": job.value if owner_ok else None,
                "owner_ok": owner_ok,
            }
    finally:
        if lock is not None:
            lock.release()
    return found


def _load_inference_audit_index(db, target_ids: set[int]) -> dict[tuple[int, str], dict]:
    """対象 visit_id / meeting_id 群の最新 inference.request と inference.result を一括取得する。"""
    if not target_ids:
        return {}
    marks, params = in_values(sorted(target_ids))
    req_rows = db.execute(
        "SELECT event_id,entity_id,at,after_json FROM audit_events "
        f"WHERE kind='inference.request' AND entity_id IN ({marks}) ORDER BY event_id DESC",
        params,
    ).fetchall()
    latest_req: dict[tuple[int, str], dict] = {}
    req_ids: list[int] = []
    req_to_key: dict[int, tuple[int, str]] = {}
    for row in req_rows:
        try:
            payload = json.loads(row["after_json"]) if row["after_json"] else {}
        except (ValueError, TypeError):
            continue
        purpose_code = payload.get("purpose")
        if not isinstance(purpose_code, str) or not purpose_code:
            continue
        key = (row["entity_id"], purpose_code)
        if key in latest_req:
            continue
        latest_req[key] = {
            "request_id": row["event_id"],
            "requested_at": row["at"],
            "result_state": None,
            "result_at": None,
        }
        req_ids.append(row["event_id"])
        req_to_key[row["event_id"]] = key
    if not req_ids:
        return latest_req
    res_rows = db.execute(
        "SELECT entity_id,at,after_json FROM audit_events "
        f"WHERE kind='inference.result' AND entity_id IN ({marks}) ORDER BY event_id DESC",
        params,
    ).fetchall()
    for row in res_rows:
        try:
            payload = json.loads(row["after_json"]) if row["after_json"] else {}
        except (ValueError, TypeError):
            continue
        req_id = payload.get("request")
        key = req_to_key.get(req_id)
        if key is None or latest_req[key]["result_state"] is not None:
            continue
        latest_req[key]["result_state"] = payload.get("state")
        latest_req[key]["result_at"] = row["at"]
    return latest_req


def _live_is_current(db, purpose, live: dict, *, patient_id: int, target_id: int, allowed) -> bool:
    """完了した要約の資料が、作成したときから変わっていないか（Runs.result と同じ照合）。"""
    try:
        _, revision = runs._material(db, purpose, patient_id, target_id, allowed)
    except ValueError:
        return False
    return revision == live["revision"]


def _resolve_summary_meta(
    db,
    *,
    patient_id: int,
    target_id: int | None,
    purpose_code: str | None,
    purpose_obj,
    live_runs: dict,
    audit_index: dict,
    signed_in: bool,
    allowed,
    stored: dict | None = None,
) -> dict:
    latest = live_runs.get((patient_id, target_id, purpose_code)) if purpose_code else None
    if stored is not None:
        # 台帳に保存した要約は、作成した本人以外にも、再起動の後にも、作り直しの途中にも同じ内容を返す。
        value = stored["value"] if signed_in else None
        active = latest is not None and latest["state"] in ("running", "queued")
        return {
            "status": latest["state"] if active else "ready",
            "purpose": purpose_code,
            "run_id": latest["token"] if active else None,
            "updated_at": stored["updated_at"],
            "preview": _summary_preview_from_value(value),
            "value": value,
            "stale": stored["stale"],
            "progress": ({"completed": latest["completed"], "total": latest["total"]}
                         if active and latest["total"] else None),
            # 作り直しが終わらなかったときは、前の要約を見せたまま失敗を伝える。
            "retry_failed": latest is not None and latest["state"] not in ("running", "queued", "done"),
        }
    if not purpose_code or not positive(target_id):
        return {
            "status": "none",
            "purpose": purpose_code,
            "run_id": None,
            "updated_at": None,
            "preview": "",
            "value": None,
        }
    live = live_runs.get((patient_id, target_id, purpose_code))
    if live is not None:
        state_map = {
            "running": "running",
            "queued": "queued",
            "done": "ready",
        }
        status = state_map.get(live["state"], "failed")
        if status == "ready" and not _live_is_current(
            db, purpose_obj, live, patient_id=patient_id, target_id=target_id, allowed=allowed,
        ):
            status = "failed"
        preview = _summary_preview_from_value(live["value"]) if (signed_in and status == "ready") else ""
        return {
            "status": status,
            "purpose": purpose_code,
            "run_id": live["token"],
            "updated_at": None,
            "preview": preview,
            "value": live["value"] if (signed_in and status == "ready") else None,
            "progress": ({"completed": live["completed"], "total": live["total"]}
                         if status == "running" and live["total"] else None),
        }
    audited = audit_index.get((target_id, purpose_code))
    if audited is None:
        return {
            "status": "none",
            "purpose": purpose_code,
            "run_id": None,
            "updated_at": None,
            "preview": "",
            "value": None,
        }
    res_state = audited["result_state"]
    if res_state is None:
        # live_runs に実体がない未完了監査はサーバー再起動等で中断された状態とみなし、再試行可能にする。
        return {
            "status": "interrupted",
            "purpose": purpose_code,
            "run_id": None,
            "updated_at": audited["requested_at"],
            "preview": "",
            "value": None,
        }
    elif res_state == "done":
        status = "ready"
        updated_at = audited["result_at"] or audited["requested_at"]
    elif res_state == "cancelled":
        status = "none"
        updated_at = audited["result_at"] or audited["requested_at"]
    else:
        status = "failed"
        updated_at = audited["result_at"] or audited["requested_at"]
    return {
        "status": status,
        "purpose": purpose_code,
        "run_id": None,
        "updated_at": updated_at,
        "preview": "",
        "value": None,
    }


def _batch_lookups(db, rows, *, caller_staff_id: int | None):
    audio_ids = [row["audio_id"] for row in rows]
    visit_ids = sorted({row["visit_id"] for row in rows if row["visit_id"] is not None})
    meeting_ids = sorted({row["meeting_id"] for row in rows if row["meeting_id"] is not None})

    jobs = {}
    if audio_ids and _has_table(db, "visit_transcript_jobs"):
        marks, params = in_values(audio_ids)
        for jrow in db.execute(
            "SELECT audio_id,stage,deferred_reason,defer_count,failure_count,diarization_state,"
            "next_attempt_at,attempt,updated_at "
            f"FROM visit_transcript_jobs WHERE audio_id IN ({marks})",
            params,
        ):
            jobs[jrow["audio_id"]] = dict(jrow)

    diarizations = {}
    if audio_ids and _has_table(db, "visit_transcript_diarizations"):
        marks, params = in_values(audio_ids)
        for drow in db.execute(
            "SELECT audio_id,transcript_version,diarization_version,state,deleted_at,deleted_reason "
            f"FROM visit_transcript_diarizations WHERE audio_id IN ({marks}) "
            "ORDER BY audio_id,transcript_version DESC,diarization_version DESC",
            params,
        ):
            diarizations.setdefault(drow["audio_id"], dict(drow))

    reviews = {}
    if audio_ids and _has_table(db, "visit_transcript_reviews"):
        marks, params = in_values(audio_ids)
        if positive(caller_staff_id):
            for rrow in db.execute(
                "SELECT audio_id,transcript_version,state,last_segment_n,last_mark_id,version,updated_at "
                f"FROM visit_transcript_reviews WHERE staff_id=? AND audio_id IN ({marks}) "
                "ORDER BY audio_id,transcript_version DESC,updated_at DESC",
                (caller_staff_id, *params),
            ):
                reviews.setdefault(rrow["audio_id"], dict(rrow))
        else:
            for rrow in db.execute(
                "SELECT audio_id,transcript_version,state,last_segment_n,last_mark_id,version,updated_at "
                f"FROM visit_transcript_reviews WHERE audio_id IN ({marks}) "
                "ORDER BY audio_id,transcript_version DESC,updated_at DESC",
                params,
            ):
                reviews.setdefault(rrow["audio_id"], dict(rrow))

    mark_counts = {}
    if audio_ids and _has_table(db, "visit_audio_marks"):
        marks, params = in_values(audio_ids)
        for mrow in db.execute(
            f"SELECT audio_id,count(*) AS cnt FROM visit_audio_marks WHERE audio_id IN ({marks}) GROUP BY audio_id",
            params,
        ):
            mark_counts[mrow["audio_id"]] = mrow["cnt"]

    meeting_staff = {}
    if meeting_ids and _has_table(db, "patient_meeting_staff"):
        marks, params = in_values(meeting_ids)
        for srow in db.execute(
            f"SELECT meeting_id,staff_id FROM patient_meeting_staff WHERE meeting_id IN ({marks}) "
            "ORDER BY meeting_id,staff_id",
            params,
        ):
            meeting_staff.setdefault(srow["meeting_id"], []).append(srow["staff_id"])

    visit_companions = {}
    if visit_ids and _has_table(db, "visit_staff"):
        marks, params = in_values(visit_ids)
        for srow in db.execute(
            f"SELECT visit_id,staff_id FROM visit_staff WHERE visit_id IN ({marks}) ORDER BY visit_id,staff_id",
            params,
        ):
            visit_companions.setdefault(srow["visit_id"], []).append(srow["staff_id"])

    staff_ids = set()
    for row in rows:
        if row["actor"] is not None:
            staff_ids.add(row["actor"])
        if row["visit_staff_id"] is not None:
            staff_ids.add(row["visit_staff_id"])
    for ids in meeting_staff.values():
        staff_ids.update(ids)
    for ids in visit_companions.values():
        staff_ids.update(ids)

    staff_names = {}
    if staff_ids:
        marks, params = in_values(sorted(staff_ids))
        for srow in db.execute(f"SELECT staff_id,name FROM staff WHERE staff_id IN ({marks})", params):
            staff_names[srow["staff_id"]] = srow["name"]

    return {
        "jobs": jobs,
        "diarizations": diarizations,
        "reviews": reviews,
        "mark_counts": mark_counts,
        "meeting_staff": meeting_staff,
        "visit_companions": visit_companions,
        "staff_names": staff_names,
    }


def _same_day_orders(rows) -> dict[int, int]:
    """同一患者・同種別・同日の録音へ時刻順の1始まり連番を振る。"""
    groups: dict[tuple[int, str, str], list] = {}
    for row in rows:
        kind = "meeting" if row["meeting_id"] is not None else "visit"
        day = row["meeting_date"] if kind == "meeting" else (row["v_visit_date"] or row["visit_date"])
        groups.setdefault((row["patient_id"], kind, day), []).append(row)
    orders: dict[int, int] = {}
    for entries in groups.values():
        ordered = sorted(
            entries,
            key=lambda r: (
                not (r["meeting_start_time"] if r["meeting_id"] is not None else (r["v_start_time"] or "")),
                r["meeting_start_time"] if r["meeting_id"] is not None else (r["v_start_time"] or ""),
                r["created_at"],
                r["audio_id"],
            ),
        )
        for index, entry in enumerate(ordered, 1):
            orders[entry["audio_id"]] = index
    return orders


def _context_label(registry, context_kind: str, raw_kind: str | None) -> str:
    if context_kind == "meeting":
        kinds = getattr(registry, "meeting_kinds", None) or {}
        return kinds.get(raw_kind or "", "会議")
    if registry is not None and hasattr(registry, "visit_kind_label") and raw_kind:
        return registry.visit_kind_label(raw_kind)
    kinds = getattr(registry, "visit_kinds", None) or {}
    return kinds.get(raw_kind or "", "訪問")


def _build_item(
    db,
    row,
    *,
    registry,
    lookups: dict,
    same_day_order: int,
    live_runs: dict,
    audit_index: dict,
    signed_in: bool,
    is_restored: bool,
    allowed,
    now: float,
) -> tuple[dict, dict[str, bool], tuple[str | None, object | None], dict]:
    audio_id = row["audio_id"]
    context_kind = "meeting" if row["meeting_id"] is not None else "visit"
    target_id = row["meeting_id"] if context_kind == "meeting" else row["visit_id"]
    recorded_date = row["meeting_date"] if context_kind == "meeting" else (row["v_visit_date"] or row["visit_date"])
    start_time = (row["meeting_start_time"] if context_kind == "meeting" else row["v_start_time"]) or ""
    end_time = (row["meeting_end_time"] if context_kind == "meeting" else row["v_end_time"]) or ""
    raw_kind = row["meeting_kind"] if context_kind == "meeting" else row["visit_kind"]
    context_label = _context_label(registry, context_kind, raw_kind)

    if context_kind == "meeting":
        attendee_ids = list(lookups["meeting_staff"].get(row["meeting_id"], ()))
        staff_id = row["actor"]
    else:
        staff_id = row["visit_staff_id"] if row["visit_staff_id"] is not None else row["actor"]
        companions = lookups["visit_companions"].get(row["visit_id"], ())
        attendee_ids = []
        if row["visit_staff_id"] is not None:
            attendee_ids.append(row["visit_staff_id"])
        for cid in companions:
            if cid not in attendee_ids:
                attendee_ids.append(cid)
    staff_name = lookups["staff_names"].get(staff_id, "")

    audio_state, has_gap, _deleted_at, _deleted_reason = _effective_audio_state(row, now)
    t_state = _effective_transcript_state(audio_state, row["transcript_state"])
    t_version = row["transcript_version"]
    seg_count = row["segment_count"] if (row["segment_count"] is not None and t_state in _TRANSCRIPT_READY_STATES) else 0

    job = lookups["jobs"].get(audio_id)
    job_stage = job["stage"] if job is not None else None
    job_reason = job["deferred_reason"] if job is not None else None
    defer_count = job["defer_count"] if job is not None else 0
    failure_count = job["failure_count"] if job is not None else 0

    diar = lookups["diarizations"].get(audio_id)
    if t_state == "offsite_excluded":
        diar_state = "offsite_excluded"
    elif diar is not None:
        diar_state = "hidden" if (is_restored and diar["state"] == "ready") else diar["state"]
    elif job is not None and job.get("diarization_state"):
        diar_state = job["diarization_state"]
    else:
        diar_state = "none"

    review = lookups["reviews"].get(audio_id)
    review_state = review["state"] if review is not None else "unreviewed"
    mark_count = lookups["mark_counts"].get(audio_id, 0) if (audio_state != "deleted" and not is_restored) else 0

    purpose_code, purpose_obj = _discover_summary_purpose(db, registry, context_kind, target_id, row["patient_id"])
    stored_reader = getattr(purpose_obj, "stored", None)
    summary_meta = _resolve_summary_meta(
        db,
        patient_id=row["patient_id"],
        target_id=target_id,
        purpose_code=purpose_code,
        purpose_obj=purpose_obj,
        live_runs=live_runs,
        audit_index=audit_index,
        signed_in=signed_in,
        allowed=allowed,
        stored=stored_reader(db, target_id, row["patient_id"]) if stored_reader and not is_restored else None,
    )
    if is_restored:
        # 台帳を戻した直後は、作成した本人にも要約の本文を返さない。
        summary_meta = {**summary_meta, "value": None, "preview": ""}

    is_playable = False if is_restored else audio.playable(db, row, now=now)
    flags = _bucket_flags(audio_state, t_state, job_stage)

    item = {
        "audio_id": audio_id,
        "context_kind": context_kind,
        "visit_id": row["visit_id"],
        "meeting_id": row["meeting_id"],
        "patient_id": row["patient_id"],
        "patient_name": row["patient_name"],
        "patient_kana": row["patient_kana"] or "",
        "recorded_date": recorded_date,
        "start_time": start_time,
        "end_time": end_time,
        "same_day_order": same_day_order,
        "context_label": context_label,
        "staff_id": staff_id,
        "staff_name": staff_name,
        "attendee_ids": attendee_ids,
        "audio_state": audio_state,
        "seconds": row["samples"] // audio.SAMPLE_RATE,
        "samples": row["samples"],
        "has_gap": has_gap,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "delete_after": row["delete_after"],
        "playable": is_playable,
        "purged_at": row["purged_at"],
        "transcript_state": t_state,
        "transcript_version": t_version,
        "segment_count": seg_count,
        "job_stage": job_stage,
        "job_reason": job_reason,
        "defer_count": defer_count,
        "failure_count": failure_count,
        "diarization_state": diar_state,
        "review_state": review_state,
        "mark_count": mark_count,
        "summary_status": summary_meta["status"],
        "summary_purpose": summary_meta["purpose"],
        "summary_run_id": summary_meta["run_id"],
        "summary_updated_at": summary_meta["updated_at"],
        "summary_preview": summary_meta["preview"],
    }
    return item, flags, (purpose_code, purpose_obj), summary_meta


def _base_select_sql(has_meeting: bool) -> str:
    if has_meeting:
        return (
            "SELECT a.*,"
            "p.name AS patient_name,p.kana AS patient_kana,"
            "v.visit_date AS v_visit_date,"
            "coalesce(nullif(v.actual_start_time,''),v.start_time,'') AS v_start_time,"
            "coalesce(v.actual_end_time,'') AS v_end_time,"
            "v.kind AS visit_kind,v.staff_id AS visit_staff_id,v.status AS visit_status,"
            "m.meeting_date AS meeting_date,m.start_time AS meeting_start_time,m.end_time AS meeting_end_time,"
            "m.kind AS meeting_kind,"
            "t.version AS transcript_version,t.state AS transcript_state,t.segment_count AS segment_count "
            "FROM visit_audio a "
            "JOIN patients p ON p.patient_id=a.patient_id "
            "LEFT JOIN visits v ON v.visit_id=a.visit_id "
            "LEFT JOIN patient_meetings m ON m.meeting_id=a.meeting_id "
            "LEFT JOIN visit_transcripts t ON t.audio_id=a.audio_id "
        )
    return (
        "SELECT a.*,NULL AS meeting_id,"
        "p.name AS patient_name,p.kana AS patient_kana,"
        "v.visit_date AS v_visit_date,"
        "coalesce(nullif(v.actual_start_time,''),v.start_time,'') AS v_start_time,"
        "coalesce(v.actual_end_time,'') AS v_end_time,"
        "v.kind AS visit_kind,v.staff_id AS visit_staff_id,v.status AS visit_status,"
        "NULL AS meeting_date,NULL AS meeting_start_time,NULL AS meeting_end_time,"
        "NULL AS meeting_kind,"
        "t.version AS transcript_version,t.state AS transcript_state,t.segment_count AS segment_count "
        "FROM visit_audio a "
        "JOIN patients p ON p.patient_id=a.patient_id "
        "LEFT JOIN visits v ON v.visit_id=a.visit_id "
        "LEFT JOIN visit_transcripts t ON t.audio_id=a.audio_id "
    )


def _matches_query(item: dict, query: str) -> bool:
    needle = query.strip().casefold()
    if not needle:
        return True
    haystacks = (
        str(item["patient_id"]),
        item["patient_name"],
        item["patient_kana"],
        item["context_label"],
        item["staff_name"],
        item["recorded_date"],
    )
    return any(needle in text.casefold() for text in haystacks if text)


def list_recordings(
    db,
    *,
    registry,
    allowed=None,
    actor=None,
    actor_context=None,
    context="all",
    state="all",
    patient_id=None,
    query="",
    limit=50,
    offset=0,
    now=None,
    inference_runs=None,
):
    """訪問・会議の録音を起動スコープ内で横断一覧し、集計・進捗・文字・要約状態を一括で返す。"""
    if context not in VALID_CONTEXTS:
        raise InvalidFields(["context"])
    if state not in VALID_STATES:
        raise InvalidFields(["state"])
    if not _is_int(limit) or not (1 <= limit <= MAX_LIST_LIMIT):
        raise InvalidFields(["limit"])
    if not _is_int(offset) or offset < 0:
        raise InvalidFields(["offset"])
    if not isinstance(query, str):
        raise InvalidFields(["query"])
    if patient_id is not None:
        if not positive(patient_id):
            raise InvalidFields(["patient_id"])
        links.require_patient_scope(db, patient_id, allowed)

    now_ts = time.time() if now is None else float(now)
    is_restored = audio.restored(db)
    empty_counts = {"total": 0, "visit": 0, "meeting": 0, "active": 0, "ready": 0, "failed": 0, "deleted": 0}

    inside = links.in_scope_patient_ids(db, allowed)
    if inside is not None and not inside:
        return {
            "items": [],
            "counts": empty_counts,
            "matched": 0,
            "limit": limit,
            "offset": offset,
            "more": False,
            "restored": is_restored,
        }

    scope_sql, scope_args = links.patients_clause(inside, "a.patient_id")
    has_meeting = _has_meeting_column(db)
    rows = db.execute(
        _base_select_sql(has_meeting)
        + f"WHERE 1=1 {scope_sql} "
        "ORDER BY a.created_at DESC, a.audio_id DESC",
        scope_args,
    ).fetchall()

    signed_in = audio.caller_blocker(db, actor_context) is None
    caller_staff_id = (actor_context or {}).get("staff_id") if signed_in else None
    if caller_staff_id is None and signed_in and positive(actor):
        caller_staff_id = actor

    lookups = _batch_lookups(db, rows, caller_staff_id=caller_staff_id)
    orders = _same_day_orders(rows)
    target_ids = {
        row["meeting_id"] if row["meeting_id"] is not None else row["visit_id"]
        for row in rows
        if (row["meeting_id"] if row["meeting_id"] is not None else row["visit_id"]) is not None
    }
    audit_index = _load_inference_audit_index(db, target_ids)
    live_runs = _collect_live_runs(inference_runs, caller_staff_id=caller_staff_id, signed_in=signed_in)

    counts = dict(empty_counts)
    filtered = []
    for row in rows:
        item, flags, _, _ = _build_item(
            db,
            row,
            registry=registry,
            lookups=lookups,
            same_day_order=orders[row["audio_id"]],
            live_runs=live_runs,
            audit_index=audit_index,
            signed_in=signed_in,
            is_restored=is_restored,
            allowed=allowed,
            now=now_ts,
        )
        counts["total"] += 1
        counts[item["context_kind"]] += 1
        for key in ("active", "ready", "failed", "deleted"):
            if flags[key]:
                counts[key] += 1

        if context != "all" and item["context_kind"] != context:
            continue
        if state != "all" and not flags[state]:
            continue
        if patient_id is not None and item["patient_id"] != patient_id:
            continue
        if query and not _matches_query(item, query):
            continue
        filtered.append(item)

    page = filtered[offset:offset + limit]
    return {
        "items": page,
        "counts": counts,
        "matched": len(filtered),
        "limit": limit,
        "offset": offset,
        "more": offset + limit < len(filtered),
        "restored": is_restored,
    }


def _progress_steps(item: dict, job: dict | None, is_restored: bool) -> list[dict]:
    audio_state = item["audio_state"]
    t_state = item["transcript_state"]
    diar_state = item["diarization_state"]
    sum_status = item["summary_status"]
    job_stage = job["stage"] if job is not None else None

    if audio_state == "recording":
        rec_step = "active"
    elif audio_state == "deleted":
        rec_step = "deleted"
    else:
        rec_step = "done"

    if t_state in ("ready", "silent"):
        tr_step = "done"
    elif t_state == "offsite_excluded":
        tr_step = "offsite_excluded"
    elif t_state == "failed" or job_stage == "failed":
        tr_step = "failed"
    elif t_state in ("queued", "running") or job_stage in _ACTIVE_JOB_STAGES:
        tr_step = "active"
    elif audio_state == "deleted":
        tr_step = "skipped"
    else:
        tr_step = "pending"

    if diar_state == "ready":
        diar_step = "done"
    elif diar_state == "offsite_excluded":
        diar_step = "offsite_excluded"
    elif diar_state == "failed":
        diar_step = "failed"
    elif job_stage == "diarize":
        diar_step = "active"
    elif diar_state in ("none", "withdrawn", "expired", "hidden") or is_restored:
        diar_step = "skipped"
    else:
        diar_step = "pending"

    if sum_status == "ready":
        sum_step = "done"
    elif sum_status in ("running", "queued"):
        sum_step = "active"
    elif sum_status == "failed":
        sum_step = "failed"
    elif is_restored or t_state != "ready":
        sum_step = "skipped"
    else:
        sum_step = "pending"

    return [
        {"key": "record", "label": "録音", "status": rec_step},
        {"key": "transcribe", "label": "文字起こし", "status": tr_step},
        {"key": "diarize", "label": "話者区分", "status": diar_step},
        {"key": "summary", "label": "ローカル要約", "status": sum_step},
    ]


def _page_corrections(db, audio_id: int, transcript_version: int, seg_ns: list[int]) -> dict[int, list]:
    if not seg_ns or not _has_table(db, "visit_transcript_corrections"):
        return {}
    marks, params = in_values(seg_ns)
    by_seg: dict[int, list] = {}
    for row in db.execute(
        "SELECT * FROM visit_transcript_corrections "
        f"WHERE audio_id=? AND transcript_version=? AND segment_n IN ({marks}) "
        "ORDER BY segment_n ASC, version ASC",
        (audio_id, transcript_version, *params),
    ):
        by_seg.setdefault(row["segment_n"], []).append(row)
    return by_seg


def _detail_marks(
    db, row, *, item: dict, audio_state: str, signed_in: bool, is_restored: bool, now: float, allowed=None,
) -> list[dict]:
    if not signed_in or is_restored or audio_state == "deleted" or not _has_table(db, "visit_audio_marks"):
        return []
    if row["visit_id"] is not None and (row["visit_status"] == "cancelled" or audio.refused(db, row["visit_id"])):
        return []
    if row["meeting_id"] is not None and audio.meeting_refused(db, row["meeting_id"]):
        return []
    holder = consent.recording_consent(db, row["patient_id"])
    if holder is None or holder["consent_id"] != row["consent_id"]:
        return []
    resolved = {}
    if row["visit_id"] is not None and item["transcript_state"] in ("ready", "silent") and positive(item["transcript_version"]):
        # 画面が印から発言へ移れるよう、文字起こしの確認画面と同じ対応付けを添える。
        found = projections.resolve_marks_for_transcript(
            db, row["visit_id"], row["patient_id"], row["audio_id"], item["transcript_version"],
            allowed=allowed, now=now,
        )
        resolved = {mark["mark_id"]: mark for mark in found["marks"]}
    return [
        {**dict(mrow), **resolved.get(mrow["mark_id"], {})}
        for mrow in db.execute(
            "SELECT mark_id,audio_id,visit_id,patient_id,sample_offset,received_samples,"
            "client_seq,operation_id,label,actor,created_at "
            "FROM visit_audio_marks WHERE audio_id=? ORDER BY sample_offset ASC, mark_id ASC",
            (row["audio_id"],),
        )
    ]


def _detail_transcript(
    db,
    row,
    *,
    item: dict,
    signed_in: bool,
    caller_reason: str | None,
    is_restored: bool,
    cursor: int,
    limit: int,
    now: float,
    actor_context=None,
    allowed=None,
) -> dict:
    t_state = item["transcript_state"]
    t_version = item["transcript_version"]
    seg_count = item["segment_count"]
    if not signed_in:
        return {
            "state": t_state,
            "version": t_version,
            "segment_count": seg_count,
            "auth_required": True,
            "auth_reason": caller_reason,
            "offsite_excluded": t_state == "offsite_excluded",
            "diarization_visible": False,
            "diarization_state": item["diarization_state"],
            "diarization_reason": caller_reason,
            "items": [],
            "next_cursor": None,
        }
    if t_state == "offsite_excluded":
        return {
            "state": "offsite_excluded",
            "version": t_version,
            "segment_count": 0,
            "auth_required": False,
            "auth_reason": None,
            "offsite_excluded": True,
            "diarization_visible": False,
            "diarization_state": "offsite_excluded",
            "diarization_reason": "offsite_excluded",
            "items": [],
            "next_cursor": None,
        }
    if t_state not in ("ready", "silent") or not positive(t_version):
        return {
            "state": t_state,
            "version": t_version,
            "segment_count": 0,
            "auth_required": False,
            "auth_reason": None,
            "offsite_excluded": False,
            "diarization_visible": False,
            "diarization_state": item["diarization_state"],
            "diarization_reason": "unprocessed" if t_state != "failed" else "failed",
            "items": [],
            "next_cursor": None,
        }

    later = transcription.segments(
        db,
        row["visit_id"],
        row["audio_id"],
        t_version,
        after=cursor,
        limit=limit + 1,
        meeting_id=row["meeting_id"],
    )
    page = later[:limit]
    next_cursor = page[-1]["n"] if len(later) > limit else None
    seg_ns = [seg["n"] for seg in page]

    corrections_by_seg = _page_corrections(db, row["audio_id"], t_version, seg_ns)
    diar_visible = False
    diar_state = item["diarization_state"]
    diar_reason = None
    spans_by_seg: dict[int, list[dict]] = {}
    effective_by_seg: dict[int, dict] = {}

    if row["visit_id"] is not None:
        vis = diarization.visible_spans(db, row["audio_id"], t_version, segment_ns=seg_ns, now=now)
        diar_visible = vis["visible"]
        diar_state = vis["state"]
        diar_reason = vis["reason"]
        if diar_visible:
            for span in vis["spans"]:
                spans_by_seg.setdefault(span["segment_n"], []).append(span)
        if seg_ns and actor_context is not None:
            try:
                eff_res = curation.effective_speakers_for_segments(
                    db,
                    patient_id=row["patient_id"],
                    visit_id=row["visit_id"],
                    audio_id=row["audio_id"],
                    transcript_version=t_version,
                    segment_ns=seg_ns,
                    actor_context=actor_context,
                    allowed=allowed,
                    now=now,
                )
            except (ValueError, LookupError):
                eff_res = None
            if eff_res is not None:
                diar_visible = bool(eff_res["diarization_visible"])
                diar_state = eff_res["diarization_state"]
                effective_by_seg = {entry["segment_n"]: entry for entry in eff_res["segments"]}
    else:
        if is_restored:
            diar_state = "hidden"
            diar_reason = "restored_hold"
        else:
            diar_reason = "unprocessed" if diar_state in ("none", "not_run") else None

    enriched = []
    for seg in page:
        seg_n = seg["n"]
        raw_text = seg["text"]
        corr_rows = corrections_by_seg.get(seg_n, ())
        if corr_rows:
            active_correct, active_inaudible, active_needs_check, _ = curation._replay_corrections(corr_rows)
            confirmed_text, _ = curation._build_confirmed_text(raw_text, active_correct)
        else:
            active_correct, active_inaudible, active_needs_check = [], [], []
            confirmed_text = raw_text

        eff_entry = effective_by_seg.get(seg_n)
        eff_spans = list(eff_entry["spans"]) if eff_entry is not None else []
        seg_spans = list(eff_entry["machine_spans"]) if eff_entry is not None else spans_by_seg.get(seg_n, [])
        effective_speaker = None
        if eff_spans:
            if len(eff_spans) == 1 and eff_spans[0].get("source") in ("segment_override", "speaker_role", "machine"):
                sp0 = eff_spans[0]
                effective_speaker = {
                    "speaker_label": sp0["speaker_label"],
                    "role": sp0["role"],
                    "display_name": sp0["display_name"],
                    "subject_role": sp0["subject_role"],
                    "certainty": sp0["certainty"],
                    "source": sp0["source"],
                    "char_start": sp0["char_start"],
                    "char_end": sp0["char_end"],
                }
        elif diar_visible and seg_spans:
            first_label = seg_spans[0]["speaker_label"]
            effective_speaker = {
                "speaker_label": first_label,
                "role": "unknown",
                "display_name": "",
                "source": "diarization",
            }

        enriched.append({
            "n": seg_n,
            "start_sample": seg["start_sample"],
            "end_sample": seg["end_sample"],
            "raw_text": raw_text,
            "confirmed_text": confirmed_text,
            "text": confirmed_text,
            "is_corrected": bool(active_correct),
            "has_human_edits": bool(active_correct or active_inaudible or active_needs_check),
            "inaudible_spans": active_inaudible,
            "needs_check_spans": active_needs_check,
            "speaker_spans": seg_spans,
            "effective_speakers": eff_spans,
            "effective_speaker": effective_speaker,
        })

    return {
        "state": t_state,
        "version": t_version,
        "segment_count": seg_count,
        "auth_required": False,
        "auth_reason": None,
        "offsite_excluded": False,
        "diarization_visible": diar_visible,
        "diarization_state": diar_state,
        "diarization_reason": diar_reason,
        "items": enriched,
        "next_cursor": next_cursor,
    }


_SUMMARY_REASONS = {
    "no_purpose": "この録音では要約を作成できません。",
    "auth_required": "サインインすると要約を作成できます。",
    "restored": "台帳を戻した直後のため、録音の利用を再開するまで要約を作成できません。",
    "offsite_excluded": "この台帳には文字起こしの本文がないため、要約を作成できません。",
    "transcript_not_ready": "文字起こしが終わると要約を作成できます。",
    "setting_disabled": "要約は事業所の設定で無効になっています。",
    "audio_not_allowed": "録音の同意がないため、要約を作成できません。",
    "not_evaluated": "このMacのローカルAIは、要約の評価がまだ承認されていません。",
    "evaluation_outdated": "要約の評価をやり直すと使えます。",
    "unavailable": "今はローカルAIを使えません。",
}
_READINESS_REASONS = {"off": "setting_disabled", "no_report": "not_evaluated", "below_level": "not_evaluated",
                      "unavailable": "unavailable"}


def _meeting_has_transcript(db, meeting_id) -> bool:
    """会議の要約は会議単位。録音が複数あるときは、どれか1つの文字起こしが済んでいれば作成できる。"""
    return db.execute(
        "SELECT 1 FROM visit_audio a JOIN visit_transcripts t USING(audio_id) "
        "WHERE a.meeting_id=? AND t.state='ready' LIMIT 1", (meeting_id,)).fetchone() is not None


def _summary_readiness(db, registry, purpose_code, inference_runs) -> str:
    """要約の用途がこの Mac で動く状態か。評価の承認記録を読むだけで、評価は始めない。"""
    root = getattr(inference_runs, "root", None)
    if not purpose_code or root is None:
        return "unavailable"
    cfg = load_config_checked(wait=False)
    if cfg is None:
        return "unavailable"
    return inference_contract.readiness(db, registry, purpose_code, cfg, root=root)


def _detail_summary(
    db,
    row,
    *,
    registry,
    item: dict,
    purpose_code: str | None,
    purpose_obj,
    summary_meta: dict,
    signed_in: bool,
    caller_reason: str | None,
    is_restored: bool,
    inference_runs=None,
) -> dict:
    target_id = row["meeting_id"] if item["context_kind"] == "meeting" else row["visit_id"]
    setting_enabled = False
    if purpose_obj is not None and registry is not None:
        setting_enabled = settings.value(db, registry, purpose_obj.setting) is True

    blocked_reason = None
    if purpose_obj is None:
        blocked_reason = "no_purpose"
    elif not signed_in:
        blocked_reason = caller_reason or "auth_required"
    elif is_restored:
        blocked_reason = "restored"
    elif item["transcript_state"] == "offsite_excluded":
        blocked_reason = "offsite_excluded"
    elif item["transcript_state"] != "ready" and not (
            item["context_kind"] == "meeting" and _meeting_has_transcript(db, row["meeting_id"])):
        blocked_reason = "transcript_not_ready"
    elif not setting_enabled:
        blocked_reason = "setting_disabled"
    else:
        holder = consent.recording_consent(db, row["patient_id"])
        refused_here = (
            audio.meeting_refused(db, row["meeting_id"])
            if item["context_kind"] == "meeting"
            else audio.refused(db, row["visit_id"])
        )
        if holder is None or holder["consent_id"] != row["consent_id"] or refused_here:
            blocked_reason = "audio_not_allowed"
        else:
            # ボタンを出すのは、押せば実際に始められるときだけにする。
            readiness = _summary_readiness(db, registry, purpose_code, inference_runs)
            if readiness != "ready":
                blocked_reason = _READINESS_REASONS.get(readiness, "evaluation_outdated")

    value = summary_meta["value"] if signed_in else None
    fields = []
    issues = []
    incomplete = False
    parts = None
    more = False
    if isinstance(value, dict):
        parts = value.get("parts") if isinstance(value.get("parts"), dict) else None
        more = bool(value.get("more", False))
        raw_fields = value.get("fields")
        if isinstance(raw_fields, list):
            fields = raw_fields
        raw_issues = value.get("issues")
        if isinstance(raw_issues, list):
            issues = raw_issues
        incomplete = bool(value.get("incomplete", False))

    return {
        "status": summary_meta["status"],
        "purpose": purpose_code,
        "purpose_label": getattr(purpose_obj, "label", "") if purpose_obj is not None else "",
        "target_id": target_id,
        "summary_purpose": purpose_code,
        "summary_target_id": target_id,
        "run_id": summary_meta["run_id"],
        "updated_at": summary_meta["updated_at"],
        "can_start": blocked_reason is None,
        "can_start_summary": blocked_reason is None,
        "blocked_reason": blocked_reason,
        "unavailable_reason": _SUMMARY_REASONS.get(blocked_reason, _SUMMARY_REASONS["unavailable"])
        if blocked_reason else None,
        "stale": bool(summary_meta.get("stale")),
        "retry_failed": bool(summary_meta.get("retry_failed")),
        "progress": summary_meta.get("progress"),
        "parts": parts,
        "more": more,
        "setting_enabled": setting_enabled,
        "local_only": True,
        "auth_required": not signed_in,
        "fields": fields,
        "preview": summary_meta["preview"] if signed_in else "",
        "issues": issues,
        "incomplete": incomplete,
    }


def get_recording_detail(
    db,
    audio_id,
    *,
    registry,
    allowed=None,
    actor=None,
    actor_context=None,
    cursor=None,
    limit=80,
    now=None,
    inference_runs=None,
):
    """1件の録音について識別情報・進捗・ページ分割文字起こし・印・確認状態・ローカル要約を返す。"""
    if not positive(audio_id):
        raise InvalidFields(["audio_id"])
    if cursor is None:
        after = -1
    elif _is_int(cursor) and cursor >= -1:
        after = cursor
    else:
        raise InvalidFields(["cursor"])
    if not _is_int(limit) or not (1 <= limit <= MAX_DETAIL_LIMIT):
        raise InvalidFields(["limit"])

    # 制限起動では範囲外の録音と存在しない録音を同じ project_not_allowed で拒否する。
    links.require_row_patient_scope(db, "visit_audio", "audio_id", audio_id, allowed)

    has_meeting = _has_meeting_column(db)
    row = db.execute(
        _base_select_sql(has_meeting) + "WHERE a.audio_id=?",
        (audio_id,),
    ).fetchone()
    if row is None:
        raise ValueError("not_found")

    now_ts = time.time() if now is None else float(now)
    is_restored = audio.restored(db)
    caller_reason = audio.caller_blocker(db, actor_context)
    signed_in = caller_reason is None
    caller_staff_id = (actor_context or {}).get("staff_id") if signed_in else None
    if caller_staff_id is None and signed_in and positive(actor):
        caller_staff_id = actor

    same_day_rows = db.execute(
        _base_select_sql(has_meeting) + "WHERE a.patient_id=?",
        (row["patient_id"],),
    ).fetchall()
    orders = _same_day_orders(same_day_rows)
    lookups = _batch_lookups(db, [row], caller_staff_id=caller_staff_id)
    target_id = row["meeting_id"] if row["meeting_id"] is not None else row["visit_id"]
    audit_index = _load_inference_audit_index(db, {target_id} if target_id is not None else set())
    live_runs = _collect_live_runs(inference_runs, caller_staff_id=caller_staff_id, signed_in=signed_in)

    item, _flags, (purpose_code, purpose_obj), summary_meta = _build_item(
        db,
        row,
        registry=registry,
        lookups=lookups,
        same_day_order=orders.get(audio_id, 1),
        live_runs=live_runs,
        audit_index=audit_index,
        signed_in=signed_in,
        is_restored=is_restored,
        allowed=allowed,
        now=now_ts,
    )
    audio_state, has_gap, deleted_at, deleted_reason = _effective_audio_state(row, now_ts)
    job = lookups["jobs"].get(audio_id)

    refusal = (
        transcription.refusal(db, audio_id)
        if not is_restored and audio_state != "deleted" and item["transcript_state"] in ("failed", "unprocessed")
        else None
    )
    stage = (
        "deleted"
        if audio_state == "deleted"
        else ("offsite_excluded" if item["transcript_state"] == "offsite_excluded"
              else (job["stage"] if (job is not None and job["stage"] not in ("done", "completed", "finished", "cancelled"))
                    else item["transcript_state"]))
    )

    recording = {
        **item,
        "deleted_at": deleted_at,
        "deleted_reason": deleted_reason,
        "record_confirmed_at": row["record_confirmed_at"],
        "attendee_names": [lookups["staff_names"].get(sid, "") for sid in item["attendee_ids"]],
        "restored": is_restored,
    }
    progress = {
        "stage": stage,
        "steps": _progress_steps(item, job, is_restored),
        "defer_count": item["defer_count"],
        "deferred_reason": item["job_reason"],
        "next_attempt_at": job["next_attempt_at"] if job is not None else None,
        "failure_count": item["failure_count"],
        "has_gap": has_gap,
        "delete_after": row["delete_after"],
        "record_confirmed_at": row["record_confirmed_at"],
        "deleted_at": deleted_at,
        "deleted_reason": deleted_reason,
        "purged_at": row["purged_at"],
        "restored": is_restored,
        "retryable": refusal == "",
        "blocked_reason": refusal if refusal in transcription.EXPLAINED_REFUSALS else "",
    }
    transcript = _detail_transcript(
        db,
        row,
        item=item,
        signed_in=signed_in,
        caller_reason=caller_reason,
        is_restored=is_restored,
        cursor=after,
        limit=limit,
        now=now_ts,
        actor_context=actor_context,
        allowed=allowed,
    )
    marks = _detail_marks(
        db, row, item=item, audio_state=audio_state, signed_in=signed_in, is_restored=is_restored, now=now_ts,
        allowed=allowed,
    )
    review = lookups["reviews"].get(audio_id) if signed_in else None
    summary = _detail_summary(
        db,
        row,
        registry=registry,
        item=item,
        purpose_code=purpose_code,
        purpose_obj=purpose_obj,
        summary_meta=summary_meta,
        signed_in=signed_in,
        caller_reason=caller_reason,
        is_restored=is_restored,
        inference_runs=inference_runs,
    )

    return {
        "recording": recording,
        "progress": progress,
        "transcript": transcript,
        "marks": marks,
        "review": review,
        "summary": summary,
    }

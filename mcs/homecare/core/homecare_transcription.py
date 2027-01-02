"""停止した訪問録音を1件ずつ文字にし、確認済みの発言だけを台帳にまとめて保存する。"""
import base64
from contextlib import closing
import fcntl
import math
import os
from pathlib import Path
import sqlite3
import threading
import time

import homecare_audio as audio
import homecare_audio_consent as consent
import homecare_settings as settings
import homecare_store as store
import homecare_transcription_engine as engine
from homecare_records import InvalidFields, require_actor
from mcs_util import HOME, payload_hash, positive

ENABLED = "core.audio.transcription_enabled"
NEEDS_DIARIZATION = "transcription_needs_diarization"
CONFIG_UNUSABLE = "transcription_config_unusable"
EXPLAINED_REFUSALS = (NEEDS_DIARIZATION, CONFIG_UNUSABLE)  # 画面で理由を案内するもの
FAILURE = "文字にできませんでした。訪問メモを入力できます"
CLIP_SAMPLES = 10 * audio.SAMPLE_RATE
_LISTED_STATES = ("ready", "silent", "offsite_excluded")
_UNSET = object()


def _has_meeting_column(db):
    return any(col["name"] == "meeting_id" for col in db.execute("PRAGMA table_info(visit_audio)"))


def _pipeline_v2():
    import homecare_audio_pipeline
    return homecare_audio_pipeline


def _has_jobs_table(db):
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='visit_transcript_jobs'"
    ).fetchone() is not None


def _v2_selected(root):
    """運用する人が v2 の構成を選んでいるか。承認切れや破損で使えなくても、選んだことは変わらない。"""
    import homecare_audio_approval
    return homecare_audio_approval.check_v2_readiness(root).reason != "no_active_approval"


def ready(db, *, root=HOME, meeting=False, patient_id=None):
    """文字にする設定が有効で、承認済みの模型がこの Mac にある。録音はこれが真のときだけ始める。"""
    if settings.stored_value(db, settings.CORE_SCHEMA, ENABLED) is not True:
        return False
    if _pipeline_v2().ready_v2(db, root=root, patient_id=patient_id):
        return True
    # v2 を選んでいる間、訪問の録音は v1 で文字にしない（enqueue と同じ）。
    return (meeting or not _v2_selected(root)) and engine.approved(root) is not None


def retryable(db, audio_id, *, root=HOME):
    """未受付または失敗した録音を、いま受け付けられるか（設定・同意・音声が残っていること・承認済みの模型）。"""
    return refusal(db, audio_id, root=root) == ""


def refusal(db, audio_id, *, root=HOME):
    """未受付または失敗した録音をいま受け付けない理由のコード。受け付けられるときは空文字。"""
    if _pipeline_v2().retryable_v2(db, audio_id, root=root):
        return ""
    if not _is_meeting(db, audio_id):
        # v2 を選んでいる間、訪問は v1 へ回さない（enqueue と同じ）。
        ready_v2 = _pipeline_v2().ready_v2(db, root=root)
        if ready_v2 or _v2_selected(root):
            if _usable_recording(db, audio_id) is None:
                return "audio_not_allowed"
            # 録音も構成も使えるなら、断る理由は話者分離だけが残る。
            return NEEDS_DIARIZATION if ready_v2 else CONFIG_UNUSABLE
    return "" if _eligible(db, audio_id, root) is not None else "audio_not_allowed"


def _is_meeting(db, audio_id):
    return _has_meeting_column(db) and db.execute(
        "SELECT 1 FROM visit_audio WHERE audio_id=? AND meeting_id IS NOT NULL", (audio_id,)).fetchone() is not None


def _usable_recording(db, audio_id):
    """設定・同意・期限を満たす停止済みの録音の行。模型は問わない。"""
    if settings.stored_value(db, settings.CORE_SCHEMA, ENABLED) is not True or not audio.recording_enabled(db):
        return None
    if _has_meeting_column(db):
        row = db.execute(
            "SELECT a.* FROM visit_audio a "
            "JOIN patients p ON p.patient_id=a.patient_id "
            "LEFT JOIN visits v ON v.visit_id=a.visit_id AND v.patient_id=a.patient_id "
            "LEFT JOIN patient_meetings m ON m.meeting_id=a.meeting_id AND m.patient_id=a.patient_id "
            "WHERE a.audio_id=? "
            "AND ((a.visit_id IS NOT NULL AND v.visit_id IS NOT NULL AND v.status!='cancelled') "
            "     OR (a.meeting_id IS NOT NULL AND m.meeting_id IS NOT NULL)) "
            "AND a.state IN ('sealed','interrupted') AND a.samples BETWEEN 1 AND ? AND a.delete_after>?",
            (audio_id, audio.VISIT_MAX_SAMPLES, time.time()),
        ).fetchone()
    else:
        row = db.execute(
            "SELECT a.* FROM visit_audio a JOIN visits v ON v.visit_id=a.visit_id AND v.patient_id=a.patient_id "
            "JOIN patients p ON p.patient_id=a.patient_id WHERE a.audio_id=? AND v.status!='cancelled' "
            "AND a.state IN ('sealed','interrupted') AND a.samples BETWEEN 1 AND ? AND a.delete_after>?",
            (audio_id, audio.VISIT_MAX_SAMPLES, time.time()),
        ).fetchone()
    if not row:
        return None
    if row["visit_id"] is not None:
        if audio.refused(db, row["visit_id"]):
            return None
    elif "meeting_id" in row.keys() and row["meeting_id"] is not None:
        if audio.meeting_refused(db, row["meeting_id"]):
            return None
    else:
        return None
    holder = consent.recording_consent(db, row["patient_id"])
    if not holder or holder["consent_id"] != row["consent_id"]:
        return None
    return row


def _eligible(db, audio_id, root):
    row = _usable_recording(db, audio_id)
    manifest = engine.approved(root) if row is not None else None
    return (row, manifest) if manifest else None


def _audit(db, audio_id, state, count=0):
    from homecare_modules import Registry

    store.system_audit(db, Registry([]), "core.transcription", "transcription.state", audio_id,
                       None, {"state": state, "count": count})


def enqueue(db, audio_id, *, root=HOME, retry=False):
    """再試行は失敗した録音だけ。確定した発言と無音の判定は上書きしない。"""
    ready_v2 = _pipeline_v2().ready_v2(db, root=root)
    if ready_v2 and _pipeline_v2().enqueue_v2(db, audio_id, root=root, retry=retry):
        return True
    # v2 を選んでいる間は、v2 が断っても構成を使えなくても、訪問を v1 へ自動で回さない。
    if not _is_meeting(db, audio_id) and (ready_v2 or _v2_selected(root)):
        return False
    with store.transaction(db):
        eligible = _eligible(db, audio_id, root)
        if not eligible:
            return False
        row, manifest = eligible
        now = time.time()
        changed = db.execute(
            "INSERT INTO visit_transcripts(audio_id,audio_version,model_digest,state,created_at,updated_at) "
            "VALUES(?,?,?,'queued',?,?) ON CONFLICT(audio_id) DO UPDATE SET state='queued',version=version+1,"
            "updated_at=excluded.updated_at,audio_version=excluded.audio_version,model_digest=excluded.model_digest "
            "WHERE state='failed'", (audio_id, row["version"], payload_hash(manifest), now, now)).rowcount
        if changed:
            if _has_jobs_table(db):
                # v2 失敗後に v1 経路で再試行を受け付けた場合は、旧 v2 失敗ジョブ行を外して v1 所有へ移す。
                db.execute("DELETE FROM visit_transcript_jobs WHERE audio_id=? AND stage='failed'", (audio_id,))
            _audit(db, audio_id, "queued")
        return bool(changed)


def _state(db, job, state, count=0):
    if not db.execute("UPDATE visit_transcripts SET state=?,updated_at=?,version=version+1,segment_count=? "
                      "WHERE audio_id=? AND version=? AND state=?",
                      (state, time.time(), count, job["audio_id"], job["version"], job["state"])).rowcount:
        return False
    _audit(db, job["audio_id"], state, count)
    return True


def _current(db, job, root):
    eligible = _eligible(db, job["audio_id"], root)
    if (eligible and eligible[0]["version"] == job["audio_version"]
            and payload_hash(eligible[1]) == job["model_digest"]
            and db.execute("SELECT 1 FROM visit_transcripts WHERE audio_id=? AND state=? AND version=?",
                           (job["audio_id"], job["state"], job["version"])).fetchone()):
        return eligible
    return None


def recover_v1_orphan_tx(db):
    """両世代で共用の台帳ロックを得た呼出元が、実行者を失った v1 のみを回収する。"""
    if _has_jobs_table(db):
        orphan = db.execute(
            "SELECT t.* FROM visit_transcripts t LEFT JOIN visit_transcript_jobs j USING(audio_id) "
            "WHERE t.state='running' AND j.audio_id IS NULL"
        ).fetchone()
    else:
        orphan = db.execute("SELECT * FROM visit_transcripts WHERE state='running'").fetchone()
    return orphan is not None and _state(db, orphan, "failed")


def _claim(db, root):
    has_v2 = _has_jobs_table(db)
    with store.transaction(db):
        recover_v1_orphan_tx(db)
        if has_v2:
            job = db.execute(
                "SELECT t.* FROM visit_transcripts t LEFT JOIN visit_transcript_jobs j USING(audio_id) "
                "WHERE t.state='queued' AND j.audio_id IS NULL ORDER BY t.updated_at,t.audio_id LIMIT 1"
            ).fetchone()
        else:
            job = db.execute("SELECT * FROM visit_transcripts WHERE state='queued' ORDER BY updated_at,audio_id LIMIT 1").fetchone()
        if not job:
            return None
        if not _current(db, job, root):
            _state(db, job, "failed")
            return None
        _state(db, job, "running")
        return db.execute("SELECT * FROM visit_transcripts WHERE audio_id=?", (job["audio_id"],)).fetchone()


def _pcm(db, row):
    return audio.read_samples(db, row, 0, row["samples"])


def _process(db, job, root, stopped):
    def current():
        return not stopped() and _current(db, job, root) is not None

    try:
        checked = _current(db, job, root)
        if not checked or stopped():
            raise ValueError("invalid_fields")
        row, manifest = checked
        pcm = _pcm(db, row)
        argv = engine.command(root, manifest)
        result = engine.transcribe(pcm, argv, time.monotonic() + engine.TIMEOUT, current,
                                   launch_guard=lambda: store.transaction(db))
        if result or any(pcm):
            engine.validate(result, row["samples"])
        with store.transaction(db):
            if not current():
                _state(db, job, "failed")
                return
            if _state(db, job, "ready" if result else "silent", len(result)):
                db.executemany("INSERT INTO visit_transcript_segments(audio_id,n,start_sample,end_sample,text) "
                               "VALUES(?,?,?,?,?)", [(job["audio_id"], r["n"], r["start_sample"], r["end_sample"],
                                                      r["text"]) for r in result])
    except Exception:
        # 例外に原文、実行物のパスや出力が含まれることがある。
        with store.transaction(db):
            _state(db, job, "failed")


def run_one(db, *, root=HOME, stopped=lambda: False):
    """1件を進める。続けて次を引き取ってよいとき（1件が待ち行列を抜けたとき）だけ真。

    資源待ちの保留では偽を返す。続けると、混雑1回で後ろの録音の保留回数まで進む。
    """
    if _pipeline_v2().has_runnable_v2(db):
        result = _pipeline_v2().run_one_v2(db, root=root, stopped=stopped)
        return result is not None and result["status"] in ("ready", "silent", "failed")
    path = audio.root_for(db).parent / _pipeline_v2().V2_LEDGER_LOCK_NAME
    with os.fdopen(os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600), "r+b") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        job = _claim(db, root)
        if job:
            _process(db, job, root, stopped)
        return job is not None


def _has_v1_work(db):
    if _has_jobs_table(db):
        return db.execute(
            "SELECT 1 FROM visit_transcripts t LEFT JOIN visit_transcript_jobs j USING(audio_id) "
            "WHERE j.audio_id IS NULL AND t.state IN ('queued','running') LIMIT 1"
        ).fetchone() is not None
    return db.execute(
        "SELECT 1 FROM visit_transcripts WHERE state IN ('queued','running') LIMIT 1"
    ).fetchone() is not None


class Worker:
    def __init__(self, path, registry):
        self.path = Path(path)
        self.registry = registry
        self.stop = threading.Event()
        self.thread = None
        self._woken = threading.Event()
        self._retry_at = math.inf  # 次の保留の再試行時刻（time.time）

    def wake(self):
        """受付の確定後に呼ぶ。合図を残すだけで認識は待たない。失われても定期巡回が拾う。"""
        self._woken.set()

    def due(self, now=None):
        """定期巡回を待たずに tick するときだけ真。"""
        return self._woken.is_set() or (time.time() if now is None else now) >= self._retry_at

    def tick(self, db):
        if self.thread and self.thread.is_alive():
            return  # 合図は消さず、終わった後の周回で引き取る
        self._woken.clear()
        self._retry_at = math.inf
        if self.path.resolve() != store.default_path(HOME).resolve() or self.stop.is_set():
            return
        if _pipeline_v2().has_runnable_v2(db) or _has_v1_work(db):
            self.thread = threading.Thread(target=self._run, daemon=True)
            self.thread.start()
        else:
            self._schedule_retry(db)

    def _schedule_retry(self, db):
        self._retry_at = _pipeline_v2().next_retry_at_v2(db) or math.inf

    def _run(self):
        try:
            with closing(store.connect(self.path, self.registry.modules, migrate=False)) as db:
                # 1件が終わったら巡回を待たず次へ進む。実行はこのスレッドの1件ずつ。
                while not self.stop.is_set() and run_one(db, stopped=self.stop.is_set):
                    pass
                self._schedule_retry(db)
        except (OSError, sqlite3.Error, ValueError):
            pass

    def close(self):
        self.stop.set()
        if self.thread:
            self.thread.join(timeout=2)


def status(db, visit_id):
    """患者範囲を確認した訪問について、本文を含まない録音ごとの文字版を返す。"""
    return [dict(row, message=FAILURE if row["state"] == "failed" else "") for row in db.execute(
        "SELECT t.audio_id,t.version,t.state,t.segment_count FROM visit_transcripts t "
        "JOIN visit_audio a USING(audio_id) JOIN visits v ON v.visit_id=a.visit_id AND v.patient_id=a.patient_id "
        "WHERE a.visit_id=? ORDER BY t.audio_id", (visit_id,))]


def meeting_status(db, meeting_id):
    """患者範囲を確認した会議について、本文を含まない録音ごとの文字版を返す。"""
    if not _has_meeting_column(db):
        return []
    return [dict(row, message=FAILURE if row["state"] == "failed" else "") for row in db.execute(
        "SELECT t.audio_id,t.version,t.state,t.segment_count FROM visit_transcripts t "
        "JOIN visit_audio a USING(audio_id) "
        "JOIN patient_meetings m ON m.meeting_id=a.meeting_id AND m.patient_id=a.patient_id "
        "WHERE a.meeting_id=? ORDER BY t.audio_id", (meeting_id,))]


def meeting_transcript(db, meeting_id, *, actor=None, actor_context=None, now=None):
    """患者範囲を確認した会議について、録音ごとの文字起こし状態を返す。"""
    if not positive(meeting_id):
        raise InvalidFields(["meeting"])
    meeting = db.execute(
        "SELECT meeting_id,patient_id FROM patient_meetings WHERE meeting_id=?",
        (meeting_id,),
    ).fetchone()
    if meeting is None:
        raise ValueError("not_found")
    patient_id = meeting["patient_id"]
    if not _has_meeting_column(db):
        return {"meeting_id": meeting_id, "patient_id": patient_id, "recordings": []}
    if audio.caller_blocker(db, actor_context) is not None and db.execute(
        "SELECT 1 FROM visit_audio WHERE meeting_id=? LIMIT 1", (meeting_id,)
    ).fetchone() is None:
        return {"meeting_id": meeting_id, "patient_id": patient_id, "recordings": []}
    reason = audio.caller_blocker(db, actor_context)
    if reason is not None:
        raise ValueError(reason)
    if actor is not None and (actor_context or {}).get("staff_id") is not None and actor_context["staff_id"] != actor:
        raise ValueError("actor_required")
    now = time.time() if now is None else now
    texts = {row["audio_id"]: row for row in meeting_status(db, meeting_id)}
    diar_states = {}
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='visit_transcript_diarizations'"
    ).fetchone() is not None:
        for drow in db.execute(
            "SELECT d.audio_id, d.state FROM visit_transcript_diarizations d "
            "JOIN visit_audio a USING(audio_id) WHERE a.meeting_id=?",
            (meeting_id,),
        ):
            diar_states[drow["audio_id"]] = drow["state"]
    recordings = []
    for row in db.execute("SELECT * FROM visit_audio WHERE meeting_id=? ORDER BY audio_id", (meeting_id,)):
        sound_kept = row["state"] != "deleted" and row["delete_after"] > now
        text = texts.get(row["audio_id"])
        if row["state"] == "recording" and sound_kept:
            state = "recording"
        else:
            state = text["state"] if text else "unprocessed"
        if state not in _LISTED_STATES and not sound_kept:
            continue
        recordings.append({
            "audio_id": row["audio_id"],
            "version": text["version"] if text else None,
            "state": state,
            "segment_count": text["segment_count"] if text and state in _LISTED_STATES else 0,
            "created_at": row["created_at"],
            "samples": row["samples"],
            "has_gap": bool(row["has_gap"]),
            "playable": audio.playable(db, row, now=now),
            "message": text["message"] if text else "",
            "diarization_state": diar_states.get(row["audio_id"], "none") if state == "ready" else "none",
            "retryable": state in ("failed", "unprocessed") and retryable(db, row["audio_id"]),
        })
    return {"meeting_id": meeting_id, "patient_id": patient_id, "recordings": recordings}


def enqueue_meeting_tx(db, meeting_id, audio_id, *, actor, actor_context=None, expected_version=_UNSET, root=HOME):
    """会議の未処理または失敗録音を待ち行列へ登録する（サインイン済みの有効な職員のみ）。"""
    if not db.in_transaction:
        raise RuntimeError("transcription write outside transaction")
    require_actor(db, actor)
    reason = audio.caller_blocker(db, actor_context)
    if reason is not None:
        raise ValueError(reason)
    if actor_context.get("staff_id") != actor:
        raise ValueError("auth_required")
    if not positive(meeting_id):
        raise InvalidFields(["meeting"])
    if not positive(audio_id):
        raise InvalidFields(["audio"])
    if not _has_meeting_column(db):
        raise ValueError("not_found")
    row = db.execute(
        "SELECT t.version,t.state FROM visit_audio a LEFT JOIN visit_transcripts t USING(audio_id) "
        "WHERE a.audio_id=? AND a.meeting_id=?",
        (audio_id, meeting_id),
    ).fetchone()
    if row is None:
        raise ValueError("not_found")
    if expected_version is not _UNSET and expected_version != row["version"]:
        raise store.Conflict("version_conflict")
    if row["state"] not in (None, "failed") or not enqueue(
        db, audio_id, root=root, retry=(row["state"] == "failed")
    ):
        raise store.Conflict("audio_not_allowed")
    store.audit(db, actor, "audio.transcribe", audio_id, None, {"meeting_id": meeting_id})
    return {"audio_id": audio_id, "meeting_id": meeting_id, "queued": True}


def segments(db, visit_id, audio_id, version, *, after=-1, limit=None, meeting_id=None):
    """呼出元が患者範囲を確認した訪問または会議の録音と文字版から全発言を返す。limit 指定時は after より後の最大 limit 件。"""
    if meeting_id is not None:
        if not _has_meeting_column(db):
            raise ValueError("not_found")
        row = db.execute(
            "SELECT t.segment_count FROM visit_transcripts t JOIN visit_audio a USING(audio_id) "
            "JOIN patient_meetings m ON m.meeting_id=a.meeting_id AND m.patient_id=a.patient_id "
            "WHERE a.meeting_id=? AND a.audio_id=? AND t.version=? AND t.state IN ('ready','silent')",
            (meeting_id, audio_id, version),
        ).fetchone()
    elif visit_id is not None:
        row = db.execute(
            "SELECT t.segment_count FROM visit_transcripts t JOIN visit_audio a USING(audio_id) "
            "JOIN visits v ON v.visit_id=a.visit_id AND v.patient_id=a.patient_id "
            "WHERE a.visit_id=? AND a.audio_id=? AND t.version=? AND t.state IN ('ready','silent')",
            (visit_id, audio_id, version),
        ).fetchone()
    elif _has_meeting_column(db):
        row = db.execute(
            "SELECT t.segment_count FROM visit_transcripts t JOIN visit_audio a USING(audio_id) "
            "LEFT JOIN visits v ON v.visit_id=a.visit_id AND v.patient_id=a.patient_id "
            "LEFT JOIN patient_meetings m ON m.meeting_id=a.meeting_id AND m.patient_id=a.patient_id "
            "WHERE a.audio_id=? AND t.version=? AND t.state IN ('ready','silent') "
            "AND ((a.visit_id IS NOT NULL AND v.visit_id IS NOT NULL) "
            "     OR (a.meeting_id IS NOT NULL AND m.meeting_id IS NOT NULL))",
            (audio_id, version),
        ).fetchone()
    else:
        row = db.execute(
            "SELECT t.segment_count FROM visit_transcripts t JOIN visit_audio a USING(audio_id) "
            "JOIN visits v ON v.visit_id=a.visit_id AND v.patient_id=a.patient_id "
            "WHERE a.audio_id=? AND t.version=? AND t.state IN ('ready','silent')",
            (audio_id, version),
        ).fetchone()
    if not row:
        raise ValueError("not_found")
    with closing(db.execute("SELECT n,start_sample,end_sample,text FROM visit_transcript_segments "
                            "WHERE audio_id=? ORDER BY n", (audio_id,))) as rows:
        error = None
        if limit is None:
            items = [dict(r) for r in rows]
            count = len(items)
        else:
            # ページ外も読み切る。従来どおり、読取り失敗、総数不一致、最初の番号比較失敗の順に返す。
            items, count = [], 0
            for count, r in enumerate(rows, 1):
                if error is not None:
                    continue
                try:
                    later = r["n"] > after
                except TypeError as exc:
                    error = exc.with_traceback(None)
                    continue
                if later and len(items) < limit:
                    items.append(dict(r))
    if count != row["segment_count"]:
        raise ValueError("invalid_fields")
    if error is not None:
        try:
            raise error
        finally:
            del error  # 再送出で付く traceback とこのフレームの循環を切る。
    return items


def clip(db, audio_id, version, segment, *, visit_id=None, meeting_id=None, offset=0, now=None):
    """訪問または会議の録音から、選んだ発言の音声を最大10秒（CLIP_SAMPLES）だけ返す。"""
    if type(segment) is not int or segment < 0:
        raise InvalidFields(["segment"])
    if type(offset) is not int or offset < 0:
        raise InvalidFields(["offset"])
    if not positive(audio_id) or not positive(version):
        raise ValueError("not_found")
    if meeting_id is not None:
        if not _has_meeting_column(db):
            raise ValueError("not_found")
        row = db.execute(
            "SELECT * FROM visit_audio WHERE audio_id=? AND meeting_id=?",
            (audio_id, meeting_id),
        ).fetchone()
    elif visit_id is not None:
        row = db.execute(
            "SELECT * FROM visit_audio WHERE audio_id=? AND visit_id=?",
            (audio_id, visit_id),
        ).fetchone()
    else:
        row = db.execute("SELECT * FROM visit_audio WHERE audio_id=?", (audio_id,)).fetchone()
    if row is None or not audio.playable(db, row, now=now):
        raise ValueError("not_found")
    statement = db.execute(
        "SELECT s.start_sample,s.end_sample FROM visit_transcript_segments s JOIN visit_transcripts t USING(audio_id) "
        "WHERE s.audio_id=? AND s.n=? AND t.version=? AND t.state='ready'",
        (audio_id, segment, version),
    ).fetchone()
    if statement is None:
        raise ValueError("not_found")
    start = statement["start_sample"] + offset
    end = min(statement["end_sample"], start + CLIP_SAMPLES, row["samples"])
    if start >= end:
        raise ValueError("not_found")
    data = audio.read_samples(db, row, start, end - start)
    return {
        "audio_id": audio_id,
        "version": version,
        "segment": segment,
        "sample_rate": audio.SAMPLE_RATE,
        "start_sample": start,
        "end_sample": end,
        "next_offset": end - statement["start_sample"] if end < min(statement["end_sample"], row["samples"]) else None,
        "pcm": base64.b64encode(data).decode("ascii"),
    }

"""停止した訪問録音を1件ずつ文字にし、確認済みの発言だけを台帳にまとめて保存する。"""
from contextlib import closing
import fcntl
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
from mcs_util import HOME, payload_hash

ENABLED = "core.audio.transcription_enabled"
FAILURE = "文字にできませんでした。訪問メモを入力できます"


def _pipeline_v2():
    import homecare_audio_pipeline
    return homecare_audio_pipeline


def _has_jobs_table(db):
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='visit_transcript_jobs'"
    ).fetchone() is not None


def ready(db, *, root=HOME):
    """文字にする設定が有効で、承認済みの模型がこの Mac にある。録音はこれが真のときだけ始める。"""
    if settings.stored_value(db, settings.CORE_SCHEMA, ENABLED) is not True:
        return False
    return engine.approved(root) is not None or _pipeline_v2().ready_v2(db, root=root)


def retryable(db, audio_id, *, root=HOME):
    """未受付または失敗した録音を、いま受け付けられるか（設定・同意・音声が残っていること・承認済みの模型）。"""
    if _eligible(db, audio_id, root) is not None:
        return True
    return _pipeline_v2().retryable_v2(db, audio_id, root=root)


def _eligible(db, audio_id, root):
    if settings.stored_value(db, settings.CORE_SCHEMA, ENABLED) is not True or not audio.recording_enabled(db):
        return None
    row = db.execute(
        "SELECT a.* FROM visit_audio a JOIN visits v ON v.visit_id=a.visit_id AND v.patient_id=a.patient_id "
        "JOIN patients p ON p.patient_id=a.patient_id WHERE a.audio_id=? AND v.status!='cancelled' "
        "AND a.state IN ('sealed','interrupted') AND a.samples BETWEEN 1 AND ? AND a.delete_after>?",
        (audio_id, audio.VISIT_MAX_SAMPLES, time.time())).fetchone()
    if not row or audio.refused(db, row["visit_id"]):
        return None
    holder = consent.recording_consent(db, row["patient_id"])
    if not holder or holder["consent_id"] != row["consent_id"]:
        return None
    manifest = engine.approved(root)
    return (row, manifest) if manifest else None


def _audit(db, audio_id, state, count=0):
    from homecare_modules import Registry

    store.system_audit(db, Registry([]), "core.transcription", "transcription.state", audio_id,
                       None, {"state": state, "count": count})


def enqueue(db, audio_id, *, root=HOME, retry=False):
    """再試行は失敗した録音だけ。確定した発言と無音の判定は上書きしない。"""
    if _pipeline_v2().ready_v2(db, root=root):
        return _pipeline_v2().enqueue_v2(db, audio_id, root=root, retry=retry)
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


def _claim(db, root):
    # 呼出元が台帳ごとの排他ロックを保持する。前回の running は既に実行者を失っている。
    # v2 が所有するジョブ行（visit_transcript_jobs）は v1 では取得も回収もしない。
    has_v2 = _has_jobs_table(db)
    with store.transaction(db):
        if has_v2:
            orphan = db.execute(
                "SELECT t.* FROM visit_transcripts t LEFT JOIN visit_transcript_jobs j USING(audio_id) "
                "WHERE t.state='running' AND j.audio_id IS NULL"
            ).fetchone()
        else:
            orphan = db.execute("SELECT * FROM visit_transcripts WHERE state='running'").fetchone()
        if orphan:
            _state(db, orphan, "failed")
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
    if _pipeline_v2().has_runnable_v2(db):
        _pipeline_v2().run_one_v2(db, root=root, stopped=stopped)
        return
    path = audio.root_for(db).parent / "homecare_transcription.lock"
    with os.fdopen(os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600), "r+b") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        job = _claim(db, root)
        if job:
            _process(db, job, root, stopped)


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

    def tick(self, db):
        if (self.path.resolve() != store.default_path(HOME).resolve() or self.stop.is_set()
                or (self.thread and self.thread.is_alive())):
            return
        if _pipeline_v2().has_runnable_v2(db) or _has_v1_work(db):
            self.thread = threading.Thread(target=self._run, daemon=True)
            self.thread.start()

    def _run(self):
        try:
            with closing(store.connect(self.path, self.registry.modules, migrate=False)) as db:
                run_one(db, stopped=self.stop.is_set)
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


def segments(db, visit_id, audio_id, version, *, after=-1, limit=None):
    """呼出元が患者範囲を確認した訪問の録音と文字版から全発言を返す。limit 指定時は after より後の最大 limit 件。"""
    row = db.execute(
        "SELECT t.segment_count FROM visit_transcripts t JOIN visit_audio a USING(audio_id) "
        "JOIN visits v ON v.visit_id=a.visit_id AND v.patient_id=a.patient_id "
        "WHERE a.visit_id=? AND a.audio_id=? AND t.version=? AND t.state IN ('ready','silent')",
        (visit_id, audio_id, version)).fetchone()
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
